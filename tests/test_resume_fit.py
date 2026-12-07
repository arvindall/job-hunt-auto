import json
import time
import unittest

from job_record_support import fixtures as job_fixtures
from llm_test_support import ROOT

from tailoring import facts as fx
from tailoring.job_record import JobRecord
from tailoring.profile import parse_profile
from tailoring.resume_fit import (
    DEFAULT_WEIGHTS,
    FitWeights,
    JobContext,
    evaluate_constraints,
    resume_fit,
)

FIXTURES = ROOT / "tests" / "fixtures" / "resume"
RESUME = (FIXTURES / "master_resume.synthetic.md").read_text(encoding="utf-8")
INVENTORY = (FIXTURES / "project_inventory.synthetic.md").read_text(encoding="utf-8")
ALL = fx.build(RESUME, INVENTORY)[0]
INVENTORY_ONLY = fx.parse_project_inventory(INVENTORY)

PROFILE_TEXT = """
[work_authorization]
CA = "work_permit"
US = "needs_sponsorship"
IN = "citizen"

[preferences]
work_modes = ["remote", "hybrid"]
target_seniority = ["senior", "staff"]

[blocked]
companies = ["Example Staffing Agency"]
title_keywords = ["intern", "unpaid"]
"""
PROFILE = parse_profile(PROFILE_TEXT)
CANADA = JobContext(country="CA", company="Northwind Co")


def job(**changes):
    base = {
        "title": "Senior Backend Engineer",
        "seniority": "senior",
        "skills_must": ["Go", "Python"],
        "skills_nice": ["Terraform"],
        "work_mode": "remote",
        "work_authorization": "unstated",
        "low_confidence": False,
    }
    base.update(changes)
    return base


def fit(facts=ALL.facts, context=CANADA, profile=PROFILE, **job_changes):
    return resume_fit(job(**job_changes), facts, profile, context)


def authorization(status, posting, country="CA"):
    profile = parse_profile(PROFILE_TEXT.replace('CA = "work_permit"', f'CA = "{status}"'))
    flags = evaluate_constraints(job(work_authorization=posting), profile, JobContext(country=country))
    return next(f for f in flags if f.name == "work_authorization").status


class CoverageTests(unittest.TestCase):
    def test_a_full_match_scores_100_with_every_skill_evidenced(self):
        result = fit(skills_must=["Go", "Python", "Kubernetes"], skills_nice=["FastAPI", "Terraform"])
        self.assertEqual(result.status, "scored")
        self.assertEqual(result.score, 100.0)
        self.assertEqual((result.must_ratio, result.nice_ratio, result.constraint_ratio), (1.0, 1.0, 1.0))
        self.assertEqual(result.missing_must + result.missing_nice, ())
        self.assertEqual(set(result.evidence), {"Go", "Python", "Kubernetes", "FastAPI", "Terraform"})
        known = {f.id for f in ALL.facts}
        self.assertTrue(all(set(ids) <= known for ids in result.evidence.values()))

    def test_a_partial_match_lists_what_is_missing_and_blends_the_weights(self):
        result = fit(skills_must=["Go", "Kafka", "Rust"], skills_nice=[])
        self.assertEqual(result.matched_must, ("Go", "Kafka"))
        self.assertEqual(result.missing_must, ("Rust",))
        self.assertIsNone(result.nice_ratio)
        w = DEFAULT_WEIGHTS
        expected = round(100 * (w.must * (2 / 3) + w.constraints * 1.0) / (w.must + w.constraints), 2)
        self.assertEqual(result.score, expected)

    def test_an_empty_nice_list_cannot_inflate_the_score(self):
        with_nice = fit(skills_must=["Go", "Rust"], skills_nice=["Terraform"])
        without = fit(skills_must=["Go", "Rust"], skills_nice=[])
        self.assertEqual(with_nice.nice_ratio, 1.0)
        self.assertIsNone(without.nice_ratio)
        self.assertLess(without.score, 100.0)

    def test_substring_and_english_traps_against_real_shaped_facts(self):
        for skill in ("Java", "C#", "React", "Node", "Swift", "Rust"):
            with self.subTest(skill=skill):
                self.assertEqual(fit(skills_must=[skill], skills_nice=[]).missing_must, (skill,))
        # C is genuinely on the resume, in the skills list as "C/C++".
        self.assertEqual(fit(skills_must=["C"], skills_nice=[]).matched_must, ("C",))

    def test_react_to_incidents_in_a_bullet_is_not_react(self):
        result = fit(skills_must=["React"], skills_nice=[])
        self.assertEqual(result.evidence, {})
        self.assertTrue(any("react to incidents" in f.text for f in ALL.facts))

    def test_aliases_phrases_and_slash_alternatives(self):
        result = fit(skills_must=["Golang", "Postgres", "K8s", "Spring Boot", "AWS/GCP", "CI/CD"], skills_nice=[])
        self.assertEqual(result.missing_must, ())
        self.assertEqual(len(result.matched_must), 6)

    def test_google_cloud_matches_gcp_by_alias(self):
        facts = fx.parse_master_resume("## Technical Skills\n**Cloud:** GCP, Terraform\n").facts
        self.assertEqual(fit(facts=facts, skills_must=["Google Cloud"], skills_nice=[]).missing_must, ())

    def test_the_same_requirement_written_twice_counts_once(self):
        result = fit(skills_must=["Go", "Golang", " go "], skills_nice=[])
        self.assertEqual(result.matched_must, ("Go",))
        self.assertEqual(result.must_ratio, 1.0)

    def test_hint_lists_are_never_evidence(self):
        result = fit(facts=INVENTORY_ONLY.facts, skills_must=["Kubernetes", "stream processing"], skills_nice=[])
        self.assertEqual(result.matched_must, ())
        self.assertIn("Kubernetes", INVENTORY_ONLY.entries[0].use_when)

    def test_entry_headings_are_not_skill_evidence(self):
        facts = fx.parse_master_resume("## Work Experience\n### Spark Labs \u2014 Go Developer\nTown | 2020 - 2021\n").facts
        self.assertEqual([f.kind for f in facts], ["employment"])
        self.assertEqual(fit(facts=facts, skills_must=["Spark", "Go"], skills_nice=[]).matched_must, ())

    def test_facts_are_ranked_by_how_many_requirements_they_support(self):
        result = fit(skills_must=["Go", "Python"], skills_nice=["Terraform"])
        by_id = {f.id: f for f in ALL.facts}
        first = by_id[result.ranked_fact_ids[0]]
        self.assertEqual(first.label, "Languages")  # holds both must-haves
        points = {}
        for ids in result.evidence.values():
            for fact_id in ids:
                points[fact_id] = points.get(fact_id, 0) + 1
        self.assertEqual(set(result.ranked_fact_ids), set(points))


class InsufficientDataTests(unittest.TestCase):
    def test_an_empty_must_have_list_gives_no_score(self):
        result = fit(skills_must=[], skills_nice=["Go"])
        self.assertEqual((result.status, result.reason, result.score), ("insufficient_data", "empty_skills_must", None))

    def test_blank_skills_count_as_empty(self):
        self.assertEqual(fit(skills_must=["", "  "]).reason, "empty_skills_must")

    def test_a_low_confidence_record_gives_no_score_even_with_skills(self):
        result = fit(low_confidence=True)
        self.assertEqual((result.status, result.reason, result.score), ("insufficient_data", "low_confidence_job", None))

    def test_constraints_are_still_reported_when_there_is_no_score(self):
        result = fit(low_confidence=True, work_mode="onsite")
        self.assertFalse(result.hard_pass)
        self.assertEqual(result.flag("work_mode").status, "fail")
        self.assertEqual((result.matched_must, result.ranked_fact_ids), ((), ()))


class AuthorizationTests(unittest.TestCase):
    def test_every_status_against_every_posting(self):
        table = {
            "citizen": dict(citizens_or_pr_only="pass", no_sponsorship="pass", sponsorship_offered="pass", unstated="pass"),
            "permanent_resident": dict(citizens_or_pr_only="unknown", no_sponsorship="pass", sponsorship_offered="pass", unstated="pass"),
            "work_permit": dict(citizens_or_pr_only="fail", no_sponsorship="pass", sponsorship_offered="pass", unstated="pass"),
            "needs_sponsorship": dict(citizens_or_pr_only="fail", no_sponsorship="fail", sponsorship_offered="pass", unstated="unknown"),
        }
        for status, postings in table.items():
            for posting, expected in postings.items():
                with self.subTest(status=status, posting=posting):
                    self.assertEqual(authorization(status, posting), expected)

    def test_a_posting_that_says_nothing_is_the_same_as_unstated(self):
        for status, expected in (("work_permit", "pass"), ("needs_sponsorship", "unknown")):
            profile = parse_profile(PROFILE_TEXT.replace('CA = "work_permit"', f'CA = "{status}"'))
            flags = evaluate_constraints(job(work_authorization=None), profile, JobContext(country="CA"))
            self.assertEqual(next(f for f in flags if f.name == "work_authorization").status, expected)

    def test_the_owners_situation_is_per_country(self):
        cases = [
            ("CA", "no_sponsorship", "pass"),  # on a work permit in Canada: already authorized
            ("CA", "citizens_or_pr_only", "fail"),
            ("US", "no_sponsorship", "fail"),  # would need H-1B or a green card sponsored
            ("US", "citizens_or_pr_only", "fail"),
            ("US", "sponsorship_offered", "pass"),
            ("US", "unstated", "unknown"),
            ("IN", "citizens_or_pr_only", "pass"),  # citizen
            ("IN", "no_sponsorship", "pass"),
        ]
        for country, posting, expected in cases:
            with self.subTest(country=country, posting=posting):
                flags = evaluate_constraints(job(work_authorization=posting), PROFILE, JobContext(country=country))
                self.assertEqual(next(f for f in flags if f.name == "work_authorization").status, expected)

    def test_unknown_when_the_country_is_missing_or_not_recorded(self):
        for context in (JobContext(), JobContext(country="DE")):
            flags = evaluate_constraints(job(work_authorization="no_sponsorship"), PROFILE, context)
            self.assertEqual(next(f for f in flags if f.name == "work_authorization").status, "unknown")

    def test_country_codes_are_case_insensitive(self):
        flags = evaluate_constraints(job(work_authorization="no_sponsorship"), PROFILE, JobContext(country="us"))
        self.assertEqual(next(f for f in flags if f.name == "work_authorization").status, "fail")


class OtherConstraintTests(unittest.TestCase):
    def status(self, name, **changes):
        context = changes.pop("context", CANADA)
        return next(f for f in evaluate_constraints(job(**changes), PROFILE, context) if f.name == name).status

    def test_work_mode(self):
        self.assertEqual(self.status("work_mode", work_mode="remote"), "pass")
        self.assertEqual(self.status("work_mode", work_mode="onsite"), "fail")
        self.assertEqual(self.status("work_mode", work_mode=None), "unknown")

    def test_seniority(self):
        self.assertEqual(self.status("seniority", seniority="staff"), "pass")
        self.assertEqual(self.status("seniority", seniority="intern"), "fail")
        self.assertEqual(self.status("seniority", seniority=None), "unknown")

    def test_blocked_title_words_match_whole_words_only(self):
        self.assertEqual(self.status("blocked_title", title="Software Intern"), "fail")
        self.assertEqual(self.status("blocked_title", title="Unpaid Volunteer Developer"), "fail")
        self.assertEqual(self.status("blocked_title", title="Internal Tools Engineer"), "pass")
        self.assertEqual(self.status("blocked_title", title="Senior Backend Engineer"), "pass")

    def test_blocked_company(self):
        self.assertEqual(self.status("blocked_company", context=JobContext("CA", "Example Staffing Agency Ltd")), "fail")
        self.assertEqual(self.status("blocked_company", context=JobContext("CA", "Northwind Co")), "pass")
        self.assertEqual(self.status("blocked_company", context=JobContext("CA", None)), "unknown")

    def test_an_empty_blocklist_passes_even_without_a_company(self):
        profile = parse_profile(PROFILE_TEXT.split("[blocked]")[0])
        flags = evaluate_constraints(job(), profile, JobContext(country="CA"))
        self.assertEqual(next(f for f in flags if f.name == "blocked_company").status, "pass")

    def test_a_hard_fail_is_reported_beside_a_high_score_not_hidden_in_it(self):
        result = fit(work_authorization="citizens_or_pr_only", skills_must=["Go"], skills_nice=[])
        self.assertFalse(result.hard_pass)
        self.assertEqual(result.flag("work_authorization").status, "fail")
        self.assertEqual(result.must_ratio, 1.0)
        self.assertGreater(result.score, 70.0)

    def test_unknown_flags_count_half_in_the_constraint_ratio(self):
        result = fit(work_mode=None, seniority=None)
        self.assertEqual(result.constraint_ratio, 0.8)  # three passes and two unknowns


class WeightsAndDeterminismTests(unittest.TestCase):
    def test_weights_must_be_valid(self):
        for bad in ((0.5, 0.2, 0.2), (0.7, 0.4, -0.1), (1.0, 0.0, 0.1)):
            with self.subTest(weights=bad), self.assertRaises(ValueError):
                FitWeights(*bad)
        self.assertEqual(DEFAULT_WEIGHTS.must + DEFAULT_WEIGHTS.nice + DEFAULT_WEIGHTS.constraints, 1.0)

    def test_custom_weights_change_the_score(self):
        base = fit(skills_must=["Go", "Rust"], skills_nice=[])
        heavy = resume_fit(job(skills_must=["Go", "Rust"], skills_nice=[]), ALL.facts, PROFILE, CANADA, FitWeights(0.9, 0.05, 0.05))
        self.assertLess(heavy.score, base.score)

    def test_the_same_input_always_gives_the_same_output_whatever_the_fact_order(self):
        forward = fit(skills_must=["Go", "Python", "Kafka"], skills_nice=["Terraform", "FastAPI"])
        again = fit(skills_must=["Go", "Python", "Kafka"], skills_nice=["Terraform", "FastAPI"])
        reversed_ = fit(facts=list(reversed(ALL.facts)), skills_must=["Go", "Python", "Kafka"], skills_nice=["Terraform", "FastAPI"])
        self.assertEqual(forward, again)
        self.assertEqual(forward.to_dict(), reversed_.to_dict())

    def test_the_result_is_json_serialisable(self):
        encoded = json.dumps(fit().to_dict(), sort_keys=True)
        self.assertEqual(json.loads(encoded)["status"], "scored")


class IntegrationTests(unittest.TestCase):
    def test_a_job_record_from_step_2_2_is_accepted_directly(self):
        fixture = next(f for f in job_fixtures() if f.name == "01_senior_backend_remote")
        record = JobRecord.from_data(fixture.expected, low_confidence=fixture.low_confidence, source_hash="x")
        result = resume_fit(record, ALL.facts, PROFILE, CANADA)
        self.assertEqual(result.status, "scored")
        # Spring Boot, PostgreSQL and Kafka are on the resume; Java is not.
        self.assertEqual(result.missing_must, ("Java",))
        self.assertEqual(result.must_ratio, 0.75)
        self.assertEqual(result.flag("work_mode").status, "pass")

    def test_a_snippet_job_record_is_not_scored(self):
        fixture = next(f for f in job_fixtures() if f.name == "07_snippet_junior_java")
        record = JobRecord.from_data(fixture.expected, low_confidence=True, source_hash="x")
        self.assertEqual(resume_fit(record, ALL.facts, PROFILE, CANADA).reason, "low_confidence_job")

    def test_a_posting_that_refuses_sponsorship_flags_a_us_job_but_not_a_canadian_one(self):
        fixture = next(f for f in job_fixtures() if f.name == "09_contract_hourly")
        record = JobRecord.from_data(fixture.expected, low_confidence=False, source_hash="x")
        self.assertTrue(resume_fit(record, ALL.facts, PROFILE, JobContext("CA", "Redwood Media")).hard_pass)
        self.assertFalse(resume_fit(record, ALL.facts, PROFILE, JobContext("US", "Redwood Media")).hard_pass)

    def test_scoring_many_facts_is_fast(self):
        many = list(ALL.facts) * 60  # about 2,000 facts
        start = time.perf_counter()
        fit(facts=many, skills_must=["Go", "Python", "Kafka"], skills_nice=["Terraform"])
        self.assertLess(time.perf_counter() - start, 3.0)


if __name__ == "__main__":
    unittest.main()
