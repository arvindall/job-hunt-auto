import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from llm_test_support import FAKE, ROOT, RoutingProvider, make_settings

from job_hunt_llm import LLMToolkit, ModelTier, PriceTable
from tailoring import facts as fx
from tailoring.fact_checker import (
    TAILORED_CONTRACT,
    Inventory,
    check_tailored,
    claimed_numbers,
    make_validator,
)

FIXTURES = ROOT / "tests" / "fixtures" / "resume"
RESUME = (FIXTURES / "master_resume.synthetic.md").read_text(encoding="utf-8")
INVENTORY = (FIXTURES / "project_inventory.synthetic.md").read_text(encoding="utf-8")
RESUME_ONLY = fx.parse_master_resume(RESUME)
EVERYTHING = fx.build(RESUME, INVENTORY)[0]


def fid(result, fragment):
    matches = [f for f in result.facts if fragment in f.text]
    assert len(matches) == 1, (fragment, len(matches))
    return matches[0].id


LATENCY = fid(RESUME_ONLY, "Cut p99 latency")
BATCH = fid(RESUME_ONLY, "Moved 120,000")
MENTOR = fid(RESUME_ONLY, "Mentored 4")
INGEST = fid(RESUME_ONLY, "Built FastAPI")
SAVED = fid(RESUME_ONLY, "Saved $50K")
RUNBOOKS = fid(RESUME_ONLY, "Wrote runbooks")
SUMMARY_FACT = fid(RESUME_ONLY, "Backend engineer with 8+ years")
CORE_FACT = fid(EVERYTHING, "Designed an order-event pipeline")

NORTHWIND = dict(employer="Northwind Systems", role="Senior Backend Engineer", date_range="Jan 2021 - Present")
HARBOR = dict(employer="Harbor Analytics", role="Software Engineer", date_range="Mar 2018 - Dec 2020")
JOB_SKILLS = ["Go", "React", "Kafka"]


def bullet(base, text, *cited):
    return {**base, "bullet_text": text, "cited_fact_ids": list(cited)}


def clean():
    return {
        "summary": "Backend engineer with 8+ years of experience building distributed services in Go, Python and SQL.",
        "experience_bullets": [
            bullet(NORTHWIND, "Cut p99 latency from 480 ms to 190 ms across 18 services by rewriting hot paths in Go.", LATENCY),
            bullet(NORTHWIND, "Moved 120K daily batch jobs to Kubernetes while keeping 99.95% uptime.", BATCH),
            bullet(NORTHWIND, "Mentored 4 engineers and led the on-call rotation.", MENTOR),
            bullet(HARBOR, "Built FastAPI ingestion pipelines handling 4.5 million events per day.", INGEST),
            bullet(HARBOR, "Saved $50,000 per year by retiring unused cloud resources.", SAVED),
            bullet(HARBOR, "Wrote runbooks so teams can react to incidents faster.", RUNBOOKS),
        ],
        "skills_line": "Go, Python, C/C++, SQL, Kubernetes, FastAPI",
    }


def check(output, source=RESUME_ONLY, job_skills=JOB_SKILLS, **kwargs):
    return check_tailored(output, source, job_skills=job_skills, **kwargs)


def codes(violations):
    return sorted({v.code for v in violations})


def with_bullet(index, **changes):
    output = clean()
    output["experience_bullets"][index].update(changes)
    return output


class CleanOutputTests(unittest.TestCase):
    def test_a_clean_output_is_accepted(self):
        self.assertEqual(check(clean()), [])

    def test_ten_k_and_ten_thousand_are_the_same_figure_in_both_directions(self):
        self.assertEqual(check(with_bullet(1, bullet_text="Moved 120,000 daily batch jobs to Kubernetes with 99.95% uptime.")), [])
        self.assertEqual(check(with_bullet(1, bullet_text="Moved 120K daily batch jobs to Kubernetes with 99.95% uptime.")), [])
        self.assertEqual(claimed_numbers("Saved $50K"), claimed_numbers("Saved $50,000"))

    def test_millions_in_every_spelling_are_the_same_figure(self):
        for spelling in ("4.5M", "4.5 million", "4,500,000"):
            with self.subTest(spelling=spelling):
                text = f"Built FastAPI ingestion pipelines handling {spelling} events per day."
                self.assertEqual(check(with_bullet(3, bullet_text=text)), [])

    def test_version_and_label_numbers_are_not_metrics(self):
        text = ("Cut p99 latency from 480 ms to 190 ms across 18 services by rewriting hot paths in Go 1.21 "
                "during Phase 2 over HTTP 200 traffic on Tier 1 hosts.")
        self.assertEqual(check(with_bullet(0, bullet_text=text)), [])

    def test_react_to_incidents_is_not_the_react_framework(self):
        self.assertEqual(check(clean(), job_skills=["React"]), [])

    def test_a_job_skill_the_resume_really_has_is_fine(self):
        text = "Moved 120K daily batch jobs to Kubernetes while keeping 99.95% uptime."
        self.assertEqual(check(with_bullet(1, bullet_text=text), job_skills=["Kubernetes", "Go"]), [])

    def test_the_summary_may_restate_stated_figures_and_known_technologies(self):
        output = clean()
        output["summary"] = "Backend engineer with 8+ years building services in Go and Python on Kubernetes."
        self.assertEqual(check(output), [])

    def test_naming_the_target_company_is_allowed_when_it_is_declared(self):
        text = "Cut p99 latency from 480 ms to 190 ms across 18 services in Go, the kind of work Acme Corp hires for."
        output = with_bullet(0, bullet_text=text)
        self.assertEqual(codes(check(output)), ["unknown_organization"])
        self.assertEqual(check(output, allowed_names=["Acme Corp"]), [])

    def test_ordinary_capitalised_words_after_a_cue_are_not_organisations(self):
        text = "Cut p99 latency from 480 ms to 190 ms across 18 services in Go, working with Product Managers and Design teams."
        self.assertEqual(check(with_bullet(0, bullet_text=text)), [])


class FabricationTests(unittest.TestCase):
    """Every fabrication named in the plan, each rejected for the right reason."""

    def assert_only(self, output, expected, **kwargs):
        violations = check(output, **kwargs)
        self.assertEqual(codes(violations), expected, [v.message for v in violations])
        return violations

    def test_a_metric_swapped_in_from_another_job(self):
        text = "Processed 4.5M events per day in Go."  # 4.5M belongs to the Harbor job
        violations = self.assert_only(with_bullet(0, bullet_text=text), ["number_not_in_cited_facts"])
        self.assertIn("4,500,000", violations[0].message)

    def test_citing_facts_from_two_jobs_in_one_bullet(self):
        output = with_bullet(0, cited_fact_ids=[LATENCY, INGEST])
        self.assert_only(output, ["citations_span_entries"])

    def test_a_fake_employer_in_prose(self):
        text = "Partnered with Beta Systems to cut p99 latency from 480 ms to 190 ms in Go."
        violations = self.assert_only(with_bullet(0, bullet_text=text), ["unknown_organization"])
        self.assertIn("Beta Systems", violations[0].message)

    def test_a_fake_employer_with_a_company_suffix_and_no_cue(self):
        text = "Acme Corp was the client for the work that cut p99 latency from 480 ms to 190 ms in Go."
        self.assert_only(with_bullet(0, bullet_text=text), ["unknown_organization"])

    def test_a_single_word_employer_after_an_employment_cue(self):
        text = "Joined Initech and cut p99 latency from 480 ms to 190 ms in Go."
        self.assert_only(with_bullet(0, bullet_text=text), ["unknown_organization"])

    def test_a_fake_employer_in_the_header(self):
        self.assert_only(with_bullet(0, employer="Invented Corp"), ["employer_mismatch"])

    def test_an_employer_borrowed_from_another_job(self):
        self.assert_only(with_bullet(0, employer="Harbor Analytics"), ["employer_mismatch"])

    def test_a_wrong_role(self):
        self.assert_only(with_bullet(0, role="Principal Staff Architect"), ["role_mismatch"])

    def test_altered_dates(self):
        self.assert_only(with_bullet(0, date_range="Jan 2019 - Present"), ["date_range_mismatch"])
        self.assert_only(with_bullet(0, date_range="Jan 2021 - Dec 2024"), ["date_range_mismatch"])

    def test_an_unreadable_date_range(self):
        self.assert_only(with_bullet(0, date_range="last year"), ["date_range_unreadable"])

    def test_a_year_in_the_text_outside_the_jobs_dates(self):
        text = "Since 2019, cut p99 latency from 480 ms to 190 ms across 18 services in Go."
        self.assert_only(with_bullet(0, bullet_text=text), ["date_not_in_entry"])

    def test_inflated_numbers(self):
        for text in (
            "Cut p99 latency from 480 ms to 90 ms across 18 services in Go.",
            "Moved 120K daily batch jobs to Kubernetes while keeping 99.99% uptime.",
            "Mentored 40 engineers and led the on-call rotation.",
        ):
            with self.subTest(text=text):
                index = 0 if "latency" in text else 1 if "Moved" in text else 2
                self.assert_only(with_bullet(index, bullet_text=text), ["number_not_in_cited_facts"])

    def test_inflating_the_unit_not_the_digits(self):
        for unit in ("4.5B", "4.5K", "4.5 billion", "45M"):
            with self.subTest(unit=unit):
                text = f"Built FastAPI ingestion pipelines handling {unit} events per day."
                self.assert_only(with_bullet(3, bullet_text=text), ["number_not_in_cited_facts"])

    def test_a_job_skill_copied_in_that_the_facts_do_not_have(self):
        text = "Cut p99 latency from 480 ms to 190 ms across 18 services in Go and Rust."
        violations = self.assert_only(with_bullet(0, bullet_text=text), ["technology_not_in_facts"], job_skills=["Go", "Rust"])
        self.assertIn("rust", violations[0].message)

    def test_a_posting_specific_skill_is_caught_only_because_the_posting_names_it(self):
        text = "Provisioned infrastructure with Pulumi."
        self.assert_only(with_bullet(1, bullet_text=text), ["technology_not_in_facts"], job_skills=["Pulumi"])
        # Without the posting the checker has never heard of Pulumi and cannot know it is a tool.
        self.assertEqual(check(with_bullet(1, bullet_text=text), job_skills=[]), [])

    def test_a_technology_the_checker_knows_by_name_is_caught_without_the_posting(self):
        text = "Cut p99 latency from 480 ms to 190 ms across 18 services in Go and Elixir."
        self.assert_only(with_bullet(0, bullet_text=text), ["technology_not_in_facts"], job_skills=[])

    def test_an_unlisted_technology_that_looks_like_one(self):
        text = "Migrated the session store to ScyllaDB."
        self.assert_only(with_bullet(1, bullet_text=text), ["unverified_term"], job_skills=[])

    def test_react_used_as_the_framework_is_caught(self):
        text = "Cut p99 latency from 480 ms to 190 ms across 18 services in Go, with dashboards in React."
        self.assert_only(with_bullet(0, bullet_text=text), ["technology_not_in_facts"], job_skills=["React"])


class CitationTests(unittest.TestCase):
    def test_unknown_fact_ids(self):
        output = with_bullet(0, cited_fact_ids=["mr-exp-deadbeef"])
        self.assertEqual(codes(check(output)), ["unknown_fact_id"])

    def test_a_missing_citation(self):
        self.assertEqual(codes(check(with_bullet(0, cited_fact_ids=[]))), ["no_citation"])

    def test_project_inventory_facts_cannot_back_a_job_bullet(self):
        output = with_bullet(0, cited_fact_ids=[CORE_FACT])
        violations = check(output, source=EVERYTHING)
        self.assertEqual(codes(violations), ["citation_not_experience"])
        self.assertIn("no employer link", violations[0].message)

    def test_the_summary_and_skills_facts_cannot_back_a_job_bullet(self):
        output = with_bullet(0, cited_fact_ids=[SUMMARY_FACT])
        self.assertEqual(codes(check(output)), ["citation_not_experience"])

    def test_the_employment_entry_fact_itself_may_be_cited(self):
        employment = next(f.id for f in RESUME_ONLY.facts if f.kind == "employment" and f.employer == "Northwind Systems")
        output = with_bullet(2, cited_fact_ids=[employment, MENTOR])
        self.assertEqual(check(output), [])

    def test_two_facts_of_the_same_job_may_be_cited_and_their_numbers_combine(self):
        text = "Cut p99 latency from 480 ms to 190 ms and moved 120K jobs to Kubernetes in Go."
        output = with_bullet(0, bullet_text=text, cited_fact_ids=[LATENCY, BATCH])
        self.assertEqual(check(output), [])

    def test_a_number_from_another_fact_of_the_same_job_is_not_allowed_unless_cited(self):
        text = "Cut p99 latency from 480 ms to 190 ms across 18 services in Go, serving 120K jobs."
        self.assertEqual(codes(check(with_bullet(0, bullet_text=text))), ["number_not_in_cited_facts"])


class SummaryAndSkillsTests(unittest.TestCase):
    def test_summary_numbers_must_be_stated_somewhere_in_the_facts(self):
        output = clean()
        output["summary"] = "Backend engineer with 12+ years of experience."
        self.assertEqual(codes(check(output)), ["number_not_in_facts"])

    def test_summary_technologies_must_exist_in_the_facts(self):
        output = clean()
        output["summary"] = "Backend engineer building services in Go and Kafka."
        self.assertEqual(codes(check(output)), ["technology_not_in_facts"])

    def test_summary_cannot_name_an_unknown_employer(self):
        output = clean()
        output["summary"] = "Backend engineer, formerly at Beta Systems."
        self.assertEqual(codes(check(output)), ["unknown_organization"])

    def test_summary_cannot_claim_years_the_facts_do_not_state(self):
        output = clean()
        output["summary"] = "Backend engineer since 2009."
        self.assertEqual(codes(check(output)), ["date_not_in_entry"])

    def test_skills_that_are_not_in_the_facts_are_listed(self):
        output = clean()
        output["skills_line"] = "Languages: Go, Python\nTools: Docker, Terraform, Kubernetes"
        violations = check(output)
        self.assertEqual(codes(violations), [])  # Docker and Terraform are in the synthetic skills lists
        output["skills_line"] = "Go, Python, Elixir, Pulumi"
        violations = check(output)
        self.assertEqual(codes(violations), ["skill_not_in_facts"])
        self.assertIn("Elixir", violations[0].message)
        self.assertIn("Pulumi", violations[0].message)

    def test_a_slash_pair_needs_only_one_side(self):
        output = clean()
        output["skills_line"] = "AWS/GCP, CI/CD"
        self.assertEqual(check(output), [])

    def test_the_react_skill_is_rejected_when_only_react_to_incidents_exists(self):
        output = clean()
        output["skills_line"] = "Go, React"
        self.assertEqual(codes(check(output)), ["skill_not_in_facts"])


class StructureTests(unittest.TestCase):
    def test_the_contract_is_strict_schema_compatible(self):
        self.assertEqual(TAILORED_CONTRACT.strict_problems(), [])

    def test_missing_or_extra_fields_are_malformed(self):
        missing = clean()
        del missing["skills_line"]
        extra = {**clean(), "notes": "hello"}
        wrong_type = {**clean(), "experience_bullets": "none"}
        for name, output in (("missing", missing), ("extra", extra), ("type", wrong_type)):
            with self.subTest(case=name):
                self.assertEqual(codes(check(output)), ["malformed_output"])

    def test_empty_sections_are_reported(self):
        output = clean()
        output.update(summary="  ", experience_bullets=[], skills_line="")
        self.assertEqual(codes(check(output)), ["empty_section"])
        self.assertEqual(len(check(output)), 3)

    def test_an_empty_bullet_is_reported(self):
        self.assertIn("empty_bullet", codes(check(with_bullet(0, bullet_text=" "))))

    def test_every_violation_has_a_stable_code_and_a_located_message(self):
        output = with_bullet(0, bullet_text="Processed 4.5M events at Beta Systems in Go.", role="Boss")
        for violation in check(output):
            self.assertRegex(violation.code, r"^[a-z_]+$")
            self.assertTrue(violation.message.startswith("bullet 1:"), violation.message)


class ToolkitIntegrationTests(unittest.TestCase):
    def test_a_fabrication_is_fed_back_and_the_retry_passes_with_a_content_free_ledger(self):
        bad = clean()
        bad["experience_bullets"][0]["bullet_text"] = "Cut p99 latency from 480 ms to 65 ms across 18 services in Go."
        provider = RoutingProvider({"primary-model": [json.dumps(bad), json.dumps(clean())]})
        with TemporaryDirectory() as directory:
            toolkit = LLMToolkit(
                settings=make_settings(Path(directory)),
                providers={FAKE: provider},
                prices=PriceTable({}),
            )
            result = toolkit.extract(
                tier=ModelTier.STANDARD,
                task="Tailor a resume from the facts.",
                contract=TAILORED_CONTRACT,
                external_text="Senior backend engineer role using Go and Kafka.",
                validators=[make_validator(RESUME_ONLY, job_skills=JOB_SKILLS)],
                static_system="FACTS GO HERE",
            )
            ledger = (Path(directory) / "ledger.jsonl").read_text(encoding="utf-8")
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.data, clean())
        retry_prompt = provider.requests[1].user_prompt
        self.assertIn("<validator_feedback>", retry_prompt)
        self.assertIn("bullet 1", retry_prompt)
        self.assertIn("65", retry_prompt)  # the model is told which figure to remove
        self.assertIn("number_not_in_cited_facts", ledger)
        self.assertNotIn("65", ledger.replace("sha256", ""))  # but the ledger keeps codes only

    def test_the_validator_indexes_the_facts_once_and_works_for_every_retry(self):
        validator = make_validator(RESUME_ONLY, job_skills=JOB_SKILLS)
        self.assertEqual(list(validator(clean(), "")), [])
        self.assertEqual(codes(validator(with_bullet(0, role="Boss"), "")), ["role_mismatch"])
        self.assertEqual(list(validator(clean(), "different job text")), [])

    def test_a_fact_store_loaded_from_json_works_like_a_parse_result(self):
        store = fx.loads(fx.dumps(fx.to_document(RESUME_ONLY, {"master_resume.md": RESUME})))
        self.assertEqual(check(clean(), source=store), [])
        self.assertEqual(codes(check(with_bullet(0, role="Boss"), source=store)), ["role_mismatch"])


class HostileInputTests(unittest.TestCase):
    SLOW_SECONDS = 3.0

    def test_very_long_outputs_are_checked_quickly(self):
        inventory = Inventory(RESUME_ONLY)
        for text in ("Aa Bb " * 20_000, "a" * 100_000, "at Aa " * 20_000, "1,234 " * 20_000):
            output = clean()
            output["summary"] = text
            start = time.perf_counter()
            check_tailored(output, RESUME_ONLY, inventory=inventory)
            self.assertLess(time.perf_counter() - start, self.SLOW_SECONDS, text[:8])


if __name__ == "__main__":
    unittest.main()
