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
LAG = fid(EVERYTHING, "Cut consumer lag")  # inventory project, no dates
RAFT = fid(EVERYTHING, "Implemented Raft")  # academic project in the master resume, May 2018
CNN = fid(EVERYTHING, "Trained a small CNN")  # academic project, Apr 2017
CLI = fid(EVERYTHING, "Built a CLI used by 40")  # a second inventory project

JOB_SKILLS = ["Go", "React", "Kafka"]


def bullet(text, *cited):
    return {"bullet_text": text, "cited_fact_ids": list(cited)}


def clean():
    return {
        "summary": "Backend engineer with 8+ years of experience building distributed services in Go, Python and SQL.",
        "experience_bullets": [
            bullet("Cut p99 latency from 480 ms to 190 ms across 18 services by rewriting hot paths in Go.", LATENCY),
            bullet("Moved 120K daily batch jobs to Kubernetes while keeping 99.95% uptime.", BATCH),
            bullet("Mentored 4 engineers and led the on-call rotation.", MENTOR),
            bullet("Built FastAPI ingestion pipelines handling 4.5 million events per day.", INGEST),
            bullet("Saved $50,000 per year by retiring unused cloud resources.", SAVED),
            bullet("Wrote runbooks so teams can react to incidents faster.", RUNBOOKS),
        ],
        "project_bullets": [],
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


def with_project(*bullets):
    output = clean()
    output["project_bullets"] = list(bullets)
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

    def test_a_header_written_by_the_model_is_rejected_because_the_fields_no_longer_exist(self):
        # Contract v2 removed employer, role and date_range from the model's output: the header
        # comes from the cited entry when the resume is rendered, so there is nothing to forge.
        # The v1 header-equality checks went with the fields; tests/test_tailor.py proves the
        # rendered header equals the cited entry.
        for field, value in (("employer", "Invented Corp"), ("role", "Principal Staff Architect"), ("date_range", "Jan 2019 - Present")):
            with self.subTest(field=field):
                self.assert_only(with_bullet(0, **{field: value}), ["malformed_output"])
        self.assertNotIn("employer", json.dumps(TAILORED_CONTRACT.json_schema()))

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


class LinkAndMarkupTests(unittest.TestCase):
    """A posting can try to talk the model into putting a link in the resume, and the output is
    rendered as Markdown, so links, addresses and markup are refused unless the facts hold them."""

    BASE = "Cut p99 latency from 480 ms to 190 ms across 18 services in Go"
    # "\x40" is the at-sign, written as an escape so no address appears in this source file.
    HOSTILE = (
        BASE + ", see https://evil.test/profile for details.",
        BASE + "; details at www.evil.test/cv.",
        BASE + "; ask recruiter\x40evil.test.",
        BASE + " ([details](evil)).",
        BASE + " <img src=x onerror=1>.",
        "<b>" + BASE + "</b>.",
    )

    def test_every_model_written_field_is_checked(self):
        for text in self.HOSTILE:
            with self.subTest(text=text[len(self.BASE):]):
                self.assertIn("link_or_markup_not_in_facts", codes(check(with_bullet(0, bullet_text=text))))
                summary = clean()
                summary["summary"] = text
                self.assertIn("link_or_markup_not_in_facts", codes(check(summary)))
                skills = clean()
                skills["skills_line"] = "Go, Python, " + text
                self.assertIn("link_or_markup_not_in_facts", codes(check(skills)))
                self.assertIn("link_or_markup_not_in_facts", codes(check(with_project(bullet(text, CNN)), source=EVERYTHING)))

    def test_the_message_names_what_to_remove(self):
        violations = check(with_bullet(0, bullet_text=self.HOSTILE[0]))
        self.assertIn("evil.test", " ".join(v.message for v in violations))

    def test_ordinary_punctuation_is_not_markup(self):
        for text in (
            self.BASE + " (p99, not p50).",
            self.BASE + " while keeping latency under <200 ms.",
            self.BASE + "; CI/CD, C/C++ and A->B routing.",
        ):
            with self.subTest(text=text[len(self.BASE):]):
                self.assertNotIn("link_or_markup_not_in_facts", codes(check(with_bullet(0, bullet_text=text))))

    def test_text_the_facts_really_contain_is_allowed_and_nothing_else(self):
        source = fx.parse_master_resume(RESUME.replace(
            "- Wrote runbooks so teams can react to incidents faster.",
            "- Wrote runbooks at www.example.test/runbooks so teams can react to incidents faster.",
        ))
        runbooks = fid(source, "Wrote runbooks")
        allowed = with_bullet(5, bullet_text="Wrote runbooks at www.example.test/runbooks so teams can react to incidents faster.", cited_fact_ids=[runbooks])
        self.assertEqual(check(allowed, source=source), [])
        other = with_bullet(5, bullet_text="Wrote runbooks at www.evil.test/runbooks so teams can react to incidents faster.", cited_fact_ids=[runbooks])
        self.assertEqual(codes(check(other, source=source)), ["link_or_markup_not_in_facts"])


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


class ProjectBulletTests(unittest.TestCase):
    """Projects have no employer, so they get their own bullet list and their own citation rule.

    The master resume's academic projects have section `projects` and the project inventory's
    have section `inventory`; both may back a project bullet.
    """

    def project_codes(self, *bullets, **kwargs):
        return codes(check(with_project(*bullets), source=EVERYTHING, **kwargs))

    def test_projects_from_both_sources_are_accepted(self):
        output = with_project(
            bullet("Implemented Raft consensus in Go with 3 and 5 node clusters.", RAFT),
            bullet("Trained a small CNN in Python that reached 92% accuracy.", CNN),
            bullet("Cut consumer lag from 12 minutes to under 30 seconds.", LAG),
            bullet("Designed an order-event pipeline processing 4.5 million events per day.", CORE_FACT),
        )
        self.assertEqual(check(output, source=EVERYTHING), [])

    def test_the_two_kinds_of_project_have_the_sections_the_rule_names(self):
        entries = {e.id: e.section for e in EVERYTHING.entries}
        sections = {entries[f.entry] for f in EVERYTHING.facts if f.id in (RAFT, LAG)}
        self.assertEqual(sections, {"projects", "inventory"})

    def test_a_project_bullet_cannot_cite_a_job(self):
        violations = check(with_project(bullet("Cut p99 latency from 480 ms to 190 ms in Go.", LATENCY)), source=EVERYTHING)
        self.assertEqual(codes(violations), ["citation_not_project"])
        self.assertTrue(violations[0].message.startswith("project bullet 1:"), violations[0].message)

    def test_a_project_bullet_cannot_cite_the_summary(self):
        self.assertEqual(self.project_codes(bullet("Backend engineer in Go.", SUMMARY_FACT)), ["citation_not_project"])

    def test_a_job_bullet_cannot_cite_a_project_and_is_pointed_to_project_bullets(self):
        for fact in (RAFT, LAG):
            with self.subTest(fact=fact):
                violations = check(with_bullet(0, cited_fact_ids=[fact]), source=EVERYTHING)
                self.assertEqual(codes(violations), ["citation_not_experience"])
                self.assertIn("project_bullets", violations[0].message)

    def test_one_project_bullet_cannot_span_two_projects(self):
        text = "Implemented Raft consensus in Go and cut consumer lag from 12 minutes to under 30 seconds."
        self.assertEqual(self.project_codes(bullet(text, RAFT, LAG)), ["citations_span_entries"])
        self.assertEqual(self.project_codes(bullet(text, LAG, CLI)), ["citations_span_entries"])

    def test_a_figure_from_another_project_is_rejected(self):
        text = "Built a CLI used by 12 engineers to scaffold services."  # 12 belongs to the pipeline project
        self.assertEqual(self.project_codes(bullet(text, CLI)), ["number_not_in_cited_facts"])
        text = "Trained a small CNN in Python that reached 95% accuracy."
        self.assertEqual(self.project_codes(bullet(text, CNN)), ["number_not_in_cited_facts"])

    def test_project_citations_get_the_same_id_and_empty_checks(self):
        self.assertEqual(self.project_codes(bullet("Trained a CNN.")), ["no_citation"])
        self.assertEqual(self.project_codes(bullet("Trained a CNN.", "pi-inv-deadbeef")), ["unknown_fact_id"])
        self.assertIn("empty_bullet", self.project_codes(bullet(" ", CNN)))

    def test_project_prose_is_held_to_the_technology_and_organisation_rules(self):
        text = "Trained a small CNN in Python and served it with Rust."
        self.assertEqual(self.project_codes(bullet(text, CNN), job_skills=["Rust"]), ["technology_not_in_facts"])
        text = "Trained a small CNN in Python for Acme Corp."
        self.assertEqual(self.project_codes(bullet(text, CNN)), ["unknown_organization"])

    def test_a_dated_project_allows_its_own_year_and_no_other(self):
        # The Raft project is dated May 2018.
        self.assertEqual(self.project_codes(bullet("In 2018, implemented Raft consensus in Go with 3 and 5 node clusters.", RAFT)), [])
        self.assertEqual(
            self.project_codes(bullet("In 2020, implemented Raft consensus in Go with 3 and 5 node clusters.", RAFT)),
            ["date_not_in_entry"],
        )

    def test_an_undated_inventory_project_allows_no_year_unless_a_cited_fact_states_it(self):
        text = "In 2022, cut consumer lag from 12 minutes to under 30 seconds."
        violations = check(with_project(bullet(text, LAG)), source=EVERYTHING)
        self.assertEqual(codes(violations), ["date_not_in_entry"])
        self.assertIn("no dates", violations[0].message)

        dated = fx.build(RESUME, INVENTORY.replace(
            "- Kept 99.9% availability over 18 months.",
            "- Kept 99.9% availability over 18 months.\n- Shipped the first release in 2022.",
        ))[0]
        release = fid(dated, "Shipped the first release")
        lag = fid(dated, "Cut consumer lag")
        stated = with_project(bullet("Shipped the first release in 2022.", release))
        self.assertEqual(check(stated, source=dated), [])
        borrowed = with_project(bullet(text, lag))  # 2022 is stated, but not by the fact this bullet cites
        self.assertEqual(codes(check(borrowed, source=dated)), ["date_not_in_entry"])

    def test_project_bullets_are_optional(self):
        self.assertEqual(check(clean(), source=EVERYTHING), [])

    def test_every_project_violation_is_located(self):
        violations = check(with_project(bullet("Processed 40M events at Beta Systems.", CNN)), source=EVERYTHING)
        self.assertTrue(violations)
        for violation in violations:
            self.assertTrue(violation.message.startswith("project bullet 1:"), violation.message)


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

    def test_a_dotted_skill_the_facts_list_is_accepted_in_the_skills_line(self):
        # Regression: ".NET" was canonicalised to "net" on the requirement side, so a supported
        # .NET skill was rejected as not in the facts.
        source = fx.parse_master_resume(RESUME.replace("gRPC, FastAPI, Spring Boot", "gRPC, FastAPI, .NET"))
        output = clean()
        output["skills_line"] = "Go, .NET"
        self.assertEqual(check(output, source=source), [])
        output["skills_line"] = "Go, ASP.NET"
        self.assertEqual(check(output, source=source), [])
        output["skills_line"] = "Go, .NET, Elixir"
        self.assertEqual(codes(check(output, source=source)), ["skill_not_in_facts"])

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

    def test_the_contract_has_only_prose_and_citations_for_the_model_to_write(self):
        self.assertEqual(sorted(TAILORED_CONTRACT.fields), ["experience_bullets", "project_bullets", "skills_line", "summary"])
        for name in ("experience_bullets", "project_bullets"):
            self.assertEqual(sorted(TAILORED_CONTRACT.fields[name].items.properties), ["bullet_text", "cited_fact_ids"])

    def test_missing_or_extra_fields_are_malformed(self):
        missing = clean()
        del missing["skills_line"]
        no_projects = clean()
        del no_projects["project_bullets"]
        extra = {**clean(), "notes": "hello"}
        wrong_type = {**clean(), "experience_bullets": "none"}
        for name, output in (("missing", missing), ("no_projects", no_projects), ("extra", extra), ("type", wrong_type)):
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
        output = with_bullet(0, bullet_text="Processed 4.5M events at Beta Systems in Go.")
        self.assertGreaterEqual(len(check(output)), 2)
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
        # The ledger keeps codes only. (An earlier probe looked for the bare string "65", but the
        # ledger holds a SHA-256 hex digest that contains "65" by chance whenever the prompt or
        # contract changes. Compare the structured fields instead.)
        entries = [json.loads(line) for line in ledger.splitlines()]
        self.assertEqual([e["detail"] for e in entries], ["semantic: number_not_in_cited_facts", None])
        content = json.dumps([{k: v for k, v in e.items() if k != "content_hash"} for e in entries])
        for leaked in ("65 ms", "p99", "480", "bullet 1"):
            self.assertNotIn(leaked, content)

    def test_the_validator_indexes_the_facts_once_and_works_for_every_retry(self):
        validator = make_validator(RESUME_ONLY, job_skills=JOB_SKILLS)
        self.assertEqual(list(validator(clean(), "")), [])
        self.assertEqual(codes(validator(with_bullet(0, cited_fact_ids=[LATENCY, INGEST]), "")), ["citations_span_entries"])
        self.assertEqual(list(validator(clean(), "different job text")), [])

    def test_a_fact_store_loaded_from_json_works_like_a_parse_result(self):
        store = fx.loads(fx.dumps(fx.to_document(RESUME_ONLY, {"master_resume.md": RESUME})))
        self.assertEqual(check(clean(), source=store), [])
        self.assertEqual(codes(check(with_bullet(0, cited_fact_ids=[LATENCY, INGEST]), source=store)), ["citations_span_entries"])


class HostileInputTests(unittest.TestCase):
    SLOW_SECONDS = 3.0

    def test_very_long_outputs_are_checked_quickly(self):
        inventory = Inventory(RESUME_ONLY)
        hostile = (
            "Aa Bb " * 20_000, "a" * 100_000, "at Aa " * 20_000, "1,234 " * 20_000,
            "https://" * 20_000, "a\x40" * 50_000, "a" * 100_000 + "\x40", "<a " * 30_000, "<a" + " b" * 50_000,
            "]" * 100_000, "www." * 25_000,
        )
        for text in hostile:
            output = clean()
            output["summary"] = text
            start = time.perf_counter()
            check_tailored(output, RESUME_ONLY, inventory=inventory)
            self.assertLess(time.perf_counter() - start, self.SLOW_SECONDS, text[:8])


if __name__ == "__main__":
    unittest.main()
