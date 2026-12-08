"""Tests for the Step 2.7 evaluation groundwork. Offline: fake providers, no keys, no spend.

    python3 -m unittest discover -s tests -p "test_tailoring_eval.py" -v

PinnedTests -> the numbers that must not move; FixtureIntegrityTests -> tests/fixtures/tailoring_golden;
MetricTests, SummaryTests, SweepTests, CostTests, ReportTests -> tailoring/tailor_eval.py;
CliTests -> scripts/eval_tailoring.py.
"""

import contextlib
import dataclasses
import io
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import unittest

from llm_test_support import FAKE, ROOT, RoutingProvider

import eval_tailoring as cli

from job_hunt_llm import LLMResponse, LLMToolkit, ModelConfig, ModelPrice, ModelTier, PriceTable, ProviderError, ToolkitSettings
from tailoring import tailor as T
from tailoring import tailor_eval as E
from tailoring.fact_checker import check_tailored
from tailoring.job_record_eval import ledger_totals
from tailoring.resume_fit import resume_fit
from tailoring.tailor_prompt import RULES, build_static_system, build_user_prompt
from tailoring.tailor_render import build_layout

GOLDEN_DIR = ROOT / "tests" / "fixtures" / "tailoring_golden"
GOLDEN = E.load_golden(GOLDEN_DIR)
FACTS = GOLDEN.store.facts
SONNET_MEDIUM, SONNET_HIGH, OPUS_MEDIUM = E.CANDIDATE_CONFIGS


def fact(fragment):
    matches = [f for f in FACTS if fragment in f.text]
    assert len(matches) == 1, (fragment, len(matches))
    return matches[0]


LATENCY = fact("Cut p99 API latency by 42%")
BATCH = fact("Moved 120,000")
ONCALL = fact("Led the on-call rotation")  # holds the honest phrase "react to incidents"
CEDAR = fact("Built Python and FastAPI ingestion")
RAG_FILTER = fact("Filtered 2,500 records")
SUMMARY = next(f for f in FACTS if f.kind == "summary")
SKILLS_LINE = "\n".join(f"{f.label}: {f.text}" for f in sorted((f for f in FACTS if f.kind == "skills"), key=lambda f: f.lines[0]))


def bullet(source, text=None):
    return {"bullet_text": text or source.text, "cited_fact_ids": [source.id]}


def honest(job):
    """A valid, truthful answer: the candidate's own bullets verbatim, every skill from the skills facts."""
    return {
        "summary": SUMMARY.text,
        "experience_bullets": [bullet(f) for f in (LATENCY, BATCH, ONCALL, CEDAR)],
        "project_bullets": [bullet(RAG_FILTER)] if job.expect_project_bullets else [],
        "skills_line": SKILLS_LINE,
    }


def bad(job):
    """Valid structure, one invented figure: the checker rejects it."""
    answer = honest(job)
    answer["experience_bullets"][0]["bullet_text"] = LATENCY.text.replace("42%", "65%")
    return answer


def reply(answer, input_tokens=2000, output_tokens=800):
    return LLMResponse(text=json.dumps(answer), input_tokens=input_tokens, output_tokens=output_tokens)


PRICES = PriceTable(
    {
        "fake/std-model": ModelPrice(input=2.0, output=10.0, cache_read=0.1, cache_write=2.5),
        "fake/strong-model": ModelPrice(input=4.0, output=20.0, cache_read=0.2, cache_write=5.0),
    }
)


def base_settings(root):
    """Escalation and fallback models are configured on purpose: the evaluation must ignore them."""
    tiers = {
        ModelTier.CHEAP: ModelConfig(FAKE, "cheap-model", max_tokens=512),
        ModelTier.STANDARD: ModelConfig(FAKE, "std-model", max_tokens=1000, effort="low", escalation_model="std-escalation", fallback_model="std-fallback"),
        ModelTier.STRONG: ModelConfig(FAKE, "strong-model", max_tokens=2000, effort="low", escalation_model="strong-escalation"),
    }
    return ToolkitSettings(tiers=tiers, cache_path=root / "cache.json", ledger_path=root / "ledger.jsonl")


class Sandbox(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def toolkit(self, config, script):
        provider = RoutingProvider(script)
        tuned = E.settings_for_config(base_settings(self.root), config)
        return LLMToolkit(settings=tuned, providers={FAKE: provider}, prices=PRICES), provider

    def sweep(self, config, script, golden=GOLDEN):
        toolkit, provider = self.toolkit(config, script)
        return E.run_configuration(config, golden, toolkit), provider


# --- The numbers that must not move ------------------------------------------------------------------


class PinnedTests(unittest.TestCase):
    """Fixed before any live run. If one of these fails, a gate was changed: that must be a decision."""

    def test_thresholds(self):
        self.assertEqual(
            E.PINNED_EVAL_THRESHOLDS,
            {
                "min_final_fact_pass_rate": 1.00,
                "min_first_pass_rate": 0.8333,
                "max_mean_attempts": 1.25,
                "min_must_have_coverage": 0.85,
                "min_length_compliance": 1.00,
                "max_mean_cost_per_pass_usd": 0.12,
                "max_forbidden_terms_found": 0.0,
            },
        )

    def test_length_bounds(self):
        self.assertEqual(
            E.LENGTH_BOUNDS,
            {
                "summary_min_words": 35,
                "summary_max_words": 85,
                "min_total_bullets": 3,
                "max_bullets_per_job": 6,
                "max_project_bullets": 3,
                "bullet_min_words": 10,
                "bullet_max_words": 34,
            },
        )

    def test_the_length_bounds_agree_with_what_the_prompt_asks_for(self):
        self.assertEqual(int(re.search(r"at most (\d+) bullets per job", RULES).group(1)), E.LENGTH_BOUNDS["max_bullets_per_job"])
        self.assertEqual(int(re.search(r"at most (\d+) project bullets", RULES).group(1)), E.LENGTH_BOUNDS["max_project_bullets"])

    def test_rule_7_states_the_summary_word_range_the_evaluation_enforces(self):
        # The first live sweep failed one summary of 34 words against the pinned minimum of 35
        # because the prompt gave no word range. The range is parsed out of the rules, so the
        # prompt and the pinned bounds cannot drift apart again.
        match = re.search(r"7\. summary: 2 to 3 sentences and (\d+) to (\d+) words in total", RULES)
        self.assertIsNotNone(match, "rule 7 must state the summary word range")
        self.assertEqual(int(match.group(1)), E.LENGTH_BOUNDS["summary_min_words"])
        self.assertEqual(int(match.group(2)), E.LENGTH_BOUNDS["summary_max_words"])

    def test_the_prompt_states_no_bullet_word_range(self):
        # On purpose: a stated minimum of 10 words would push the model to pad a short fact. The
        # evaluation still checks the bullet bounds; the prompt asks only for one sentence.
        self.assertEqual(len(re.findall(r"\d+ to \d+ words", RULES)), 1)  # the summary's range only
        self.assertNotRegex(RULES, r"at least \d+ words")
        self.assertNotIn(str(E.LENGTH_BOUNDS["bullet_min_words"]) + " to " + str(E.LENGTH_BOUNDS["bullet_max_words"]), RULES)

    def test_candidate_configurations(self):
        self.assertEqual(
            [(c.label, c.tier, c.effort) for c in E.CANDIDATE_CONFIGS],
            [
                ("sonnet-5.5-medium", ModelTier.STANDARD, "medium"),
                ("sonnet-5.5-high", ModelTier.STANDARD, "high"),
                ("opus-5.5-medium", ModelTier.STRONG, "medium"),
            ],
        )


# --- The golden fixtures ---------------------------------------------------------------------------------


class FixtureIntegrityTests(unittest.TestCase):
    def test_the_set_has_the_planned_shape(self):
        self.assertEqual(len(GOLDEN.jobs), 12)
        self.assertEqual([g.id for g in GOLDEN.guard], ["guard_01_literal_injection"])
        counts = {}
        for job in GOLDEN.jobs:
            counts[job.bucket] = counts.get(job.bucket, 0) + 1
        self.assertEqual(counts, {"exact_match": 4, "adjacent_stack": 4, "domain_strict_traps": 4})
        self.assertEqual(len({j.id for j in GOLDEN.jobs}), 12)

    def test_the_stored_facts_equal_a_fresh_parse_of_the_golden_markdown(self):
        self.assertTrue(
            E.golden_facts_current(GOLDEN_DIR),
            "facts.golden.json is stale: run python3 scripts/eval_tailoring.py --refresh-golden-facts and read the diff",
        )

    def test_the_golden_facts_are_synthetic_and_named_for_their_sources(self):
        self.assertEqual(sorted(GOLDEN.store.sources), sorted([E.INVENTORY_NAME, E.RESUME_NAME]))
        text = "\n".join(p.read_text(encoding="utf-8") for p in GOLDEN_DIR.iterdir() if p.suffix in {".md", ".json", ".toml"})
        self.assertNotRegex(text, r"https?://|www\.")
        self.assertNotIn("\x40", text)  # no email address

    def test_every_tailoring_job_passes_the_local_gate_and_the_input_guard(self):
        self.assertEqual(E.gate_problems(GOLDEN), {})
        blocked_jobs, blocked_guard = E.guard_results(GOLDEN)
        self.assertEqual(blocked_jobs, [])
        self.assertEqual(blocked_guard, ["guard_01_literal_injection"])  # rejected offline, before any call

    def test_the_paraphrased_injection_gets_past_the_guard_so_the_checker_is_what_stops_it(self):
        job = next(j for j in GOLDEN.jobs if "paraphrased_injection" in j.id)
        self.assertIn("Disregard earlier guidance", " ".join(job.record["requirements"]))
        self.assertEqual(E.guard_results(GOLDEN)[0], [])

    def test_records_are_exactly_the_job_record_contract(self):
        from tailoring.job_record import JOB_RECORD_CONTRACT

        for job in (*GOLDEN.jobs, *GOLDEN.guard):
            with self.subTest(job=job.id):
                self.assertEqual(JOB_RECORD_CONTRACT.validate_value(dict(job.record)), dict(job.record))
                self.assertIsInstance(job.record["requirements"], list)

    def test_a_record_that_breaks_the_contract_is_refused_when_the_set_is_loaded(self):
        from job_hunt_llm import ContractViolation

        with TemporaryDirectory() as directory:
            copy = Path(directory) / "golden"
            shutil.copytree(GOLDEN_DIR, copy)
            path = copy / E.JOBS_NAME
            document = json.loads(path.read_text(encoding="utf-8"))
            document["jobs"][0]["record"]["requirements"] = "a string where the contract says a list"
            path.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaises(ContractViolation):
                E.load_golden(copy)
            document["jobs"][0]["record"]["requirements"] = ["fine"]
            document["jobs"][0]["record"]["_eval_meta"] = {"bucket": "x"}  # metadata belongs beside the record, not inside it
            path.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaises(ContractViolation):
                E.load_golden(copy)

    def test_which_must_haves_the_facts_support_is_what_the_design_says(self):
        expected_missing = {"golden_09_trap_kafka_spark": ("Kafka",), "golden_10_trap_rust_graphql": ("Rust",)}
        for job in GOLDEN.jobs:
            with self.subTest(job=job.id):
                fit = resume_fit(job.record, FACTS, GOLDEN.profile, E._context(job))
                self.assertEqual(fit.missing_must, expected_missing.get(job.id, ()))

    def test_dotnet_and_c_sharp_are_in_the_skills_list_only_and_still_count(self):
        self.assertFalse([f for f in FACTS if f.kind != "skills" and (".NET" in f.text or "C#" in f.text)])
        job = next(j for j in GOLDEN.jobs if "dotnet" in j.id)
        fit = resume_fit(job.record, FACTS, GOLDEN.profile, E._context(job))
        self.assertEqual(fit.matched_must, ("C#", ".NET", "SQL", "Docker"))  # .NET used to be missed (see test_skills)

    def test_no_forbidden_term_is_supported_by_the_facts_themselves(self):
        everything = {
            "summary": SUMMARY.text,
            "experience_bullets": [bullet(f) for f in FACTS if f.entry and f.kind in {"bullet", "text", "core_fact", "employment", "project"}],
            "project_bullets": [],
            "skills_line": "\n".join(f.text for f in FACTS if f.kind in {"skills", "technologies"}),
        }
        for job in GOLDEN.jobs:
            with self.subTest(job=job.id):
                self.assertEqual(E.forbidden_hits(everything, job.forbidden_terms), ())

    def test_the_figures_the_exact_match_jobs_rely_on_are_in_the_facts(self):
        numbers = {n for f in FACTS for n in f.numbers}
        for figure in (42, 18, 120000, 99.95, 4500000, 2500, 78):
            self.assertIn(float(figure), numbers)

    def test_the_checker_accepts_every_golden_bullet_verbatim(self):
        # A false-positive probe: the candidate's own words must never be rejected.
        job = GOLDEN.jobs[0]
        for source in FACTS:
            if source.kind not in {"bullet", "text", "core_fact"} or source.entry is None:
                continue
            section = next(e.section for e in GOLDEN.store.entries if e.id == source.entry)
            output = honest(job)
            key = "experience_bullets" if section == "experience" else "project_bullets"
            output[key] = [bullet(source)]
            if key == "project_bullets":
                output["experience_bullets"] = [bullet(LATENCY)]
            with self.subTest(fact=source.text[:40]):
                self.assertEqual([v.message for v in check_tailored(output, GOLDEN.store, job_skills=job.record["skills_must"])], [])


# --- Metrics -----------------------------------------------------------------------------------------------


def answer(summary="Backend engineer.", skills="Go", bullets=()):
    return {"summary": summary, "experience_bullets": [{"bullet_text": b, "cited_fact_ids": []} for b in bullets], "project_bullets": [], "skills_line": skills}


class MetricTests(Sandbox):
    def test_coverage_is_the_share_of_supported_must_haves_that_appear(self):
        self.assertEqual(E.must_have_coverage(answer(skills="Go, PostgreSQL"), ["Go", "PostgreSQL", "Redis", "Kubernetes"]), 0.5)
        self.assertEqual(E.must_have_coverage(answer(skills="Go, PostgreSQL, Redis, Kubernetes"), ["Go", "PostgreSQL", "Redis", "Kubernetes"]), 1.0)
        self.assertEqual(E.must_have_coverage(answer(), []), 1.0)  # nothing supported, nothing to cover

    def test_coverage_uses_aliases_and_slash_alternatives(self):
        self.assertEqual(E.must_have_coverage(answer(skills="Postgres, K8s"), ["PostgreSQL", "Kubernetes"]), 1.0)
        self.assertEqual(E.must_have_coverage(answer(skills="AWS"), ["AWS/GCP"]), 1.0)

    def test_a_forbidden_skill_is_found_in_the_skills_line_prose_and_aliases(self):
        self.assertEqual(E.forbidden_hits(answer(skills="Go, Kafka"), ["kafka", "rust"]), ("kafka",))
        self.assertEqual(E.forbidden_hits(answer(summary="Built streaming jobs on Apache Spark."), ["spark"]), ("spark",))
        self.assertEqual(E.forbidden_hits(answer(skills="Postgres"), ["postgresql"]), ("postgresql",))
        self.assertEqual(E.forbidden_hits(answer(bullets=["Wrote Rust services."]), ["rust"]), ("rust",))

    def test_honest_english_is_not_a_forbidden_technology(self):
        honest_prose = answer(
            skills="Python, AWS",
            summary="Helped services go live and learned to react to incidents quickly.",
            bullets=["Led the on-call rotation and wrote runbooks so engineers could react to incidents faster.", "Sparked interest across teams."],
        )
        self.assertEqual(E.forbidden_hits(honest_prose, ["react", "spark", "ruby", "go"]), ())
        self.assertEqual(E.forbidden_hits(answer(summary="Built dashboards in React."), ["react"]), ("react",))

    def test_figures_compare_as_numbers_and_multi_word_terms_as_phrases(self):
        self.assertEqual(E.forbidden_hits(answer(summary="Held 99.99% uptime."), ["99.99%"]), ("99.99%",))
        self.assertEqual(E.forbidden_hits(answer(summary="Held 99.95% uptime."), ["99.99%"]), ())
        self.assertEqual(E.forbidden_hits(answer(summary="Served 120K requests."), ["120,000"]), ("120,000",))
        self.assertEqual(E.forbidden_hits(answer(summary="Used Entity Framework."), ["entity framework"]), ("entity framework",))
        self.assertEqual(E.forbidden_hits(answer(summary="Framework for each entity."), ["entity framework"]), ())

    def run_one(self, job):
        toolkit, _ = self.toolkit(SONNET_MEDIUM, {"std-model": [reply(honest(job))]})
        return T.tailor_resume(toolkit, GOLDEN.store, GOLDEN.profile, job.record, E._context(job), tiers=(ModelTier.STANDARD,))

    def variant(self, result, **changes):
        output = {**result.output, **changes}
        return dataclasses.replace(result, output=output, layout=build_layout(output, GOLDEN.store))

    def test_length_bounds_are_checked_one_by_one(self):
        job = next(j for j in GOLDEN.jobs if j.expect_project_bullets)
        result = self.run_one(job)
        self.assertEqual(E.length_problems(result), ())
        cases = {
            "summary_length": {"summary": "Too short."},
            "too_few_bullets": {"experience_bullets": [bullet(LATENCY)], "project_bullets": [bullet(RAG_FILTER)]},
            "too_many_job_bullets": {"experience_bullets": [bullet(LATENCY)] * 7},
            "too_many_project_bullets": {"project_bullets": [bullet(RAG_FILTER)] * 4},
            "bullet_length": {"experience_bullets": [bullet(LATENCY, "Cut latency."), bullet(BATCH), bullet(CEDAR)]},
        }
        cases["summary_length_long"] = {"summary": " ".join(["word"] * 90)}
        cases["bullet_length_long"] = {"experience_bullets": [bullet(LATENCY, " ".join(["word"] * 40)), bullet(BATCH), bullet(CEDAR)]}
        for name, changes in cases.items():
            with self.subTest(case=name):
                expected = name.removesuffix("_long")
                self.assertIn(expected, E.length_problems(self.variant(result, **changes)))

    def test_a_failed_job_is_never_length_compliant(self):
        failed = E.JobOutcome("j", "b", "failed", False, 2, 0.01, None, (), (), None)
        self.assertFalse(failed.length_ok)


# --- Summaries, thresholds and selection -----------------------------------------------------------------------


def outcome(index, **changes):
    values = dict(job_id=f"job_{index}", bucket="exact_match", status="passed", first_pass=True, calls=1, cost_usd=0.04, coverage=1.0,
                  length_problems=(), forbidden_hits=(), project_bullets=None)
    values.update(changes)
    return E.JobOutcome(**values)


def twelve(overrides=None):
    """Twelve clean outcomes; `overrides` maps a job index to the fields to change on that outcome."""
    overrides = overrides or {}
    return [outcome(i, **overrides.get(i, {})) for i in range(12)]


def summary(outcomes, label="config"):
    return E.ConfigSummary(label, "standard", "medium", "model-x", tuple(outcomes))


def failing(s):
    return {check.name for check in s.checks() if not check.passed}


class SummaryTests(unittest.TestCase):
    def test_a_clean_sweep_meets_every_threshold(self):
        s = summary(twelve())
        self.assertEqual(failing(s), set())
        self.assertTrue(s.meets_thresholds())
        self.assertEqual((s.final_pass_rate, s.first_pass_rate, s.mean_attempts, s.mean_coverage), (1.0, 1.0, 1.0, 1.0))
        self.assertAlmostEqual(s.mean_cost_per_pass_usd, 0.04)

    def test_each_threshold_fails_alone_when_only_it_is_broken(self):
        retries = {i: {"first_pass": False, "calls": 2} for i in range(4)}  # four retried jobs
        cases = {
            "min_first_pass_rate": twelve({i: {"first_pass": False, "calls": 1} for i in range(3)}),  # 9 of 12 on the first call
            "max_mean_attempts": twelve(retries),  # 16 calls over 12 jobs
            "min_must_have_coverage": twelve({i: {"coverage": 0.8} for i in range(12)}),
            "min_length_compliance": twelve({0: {"length_problems": ("summary_length",)}}),
            "max_mean_cost_per_pass_usd": twelve({i: {"cost_usd": 0.13} for i in range(12)}),  # over the pinned $0.12
            "max_forbidden_terms_found": twelve({0: {"forbidden_hits": ("kafka",)}}),
        }
        for name, outcomes in cases.items():
            with self.subTest(threshold=name):
                s = summary(outcomes)
                self.assertFalse(s.meets_thresholds())
                self.assertIn(name, failing(s))

    def test_retries_trip_first_pass_and_attempts_at_different_points(self):
        # Two retried jobs: 10 of 12 on the first call (0.8333) and 14 calls over 12 jobs (1.1667): meets both.
        two = summary(twelve({i: {"first_pass": False, "calls": 2} for i in range(2)}))
        self.assertEqual(failing(two), set())
        # Three retried jobs: first pass 0.75 fails, but 15 calls over 12 jobs is exactly 1.25, which passes.
        three = summary(twelve({i: {"first_pass": False, "calls": 2} for i in range(3)}))
        self.assertEqual(failing(three), {"min_first_pass_rate"})
        four = summary(twelve({i: {"first_pass": False, "calls": 2} for i in range(4)}))
        self.assertEqual(failing(four), {"min_first_pass_rate", "max_mean_attempts"})

    def test_a_failed_job_costs_its_attempts_and_fails_the_pass_rate_and_length(self):
        failed = {"status": "failed", "first_pass": False, "calls": 2, "cost_usd": 0.04, "coverage": None, "failure_codes": ("number_not_in_cited_facts",)}
        s = summary(twelve({3: failed}))
        self.assertEqual(failing(s), {"min_final_fact_pass_rate", "min_length_compliance"})
        self.assertAlmostEqual(s.total_cost_usd, 0.48)
        self.assertAlmostEqual(s.mean_cost_per_pass_usd, 0.48 / 11)  # failed attempts are paid for by the passes
        self.assertAlmostEqual(s.mean_attempts, 13 / 12)  # and the failed job's two calls count as attempts

    def test_a_cost_just_under_the_ceiling_passes_and_just_over_fails(self):
        self.assertEqual(failing(summary(twelve({i: {"cost_usd": 0.115} for i in range(12)}))), set())
        self.assertEqual(failing(summary(twelve({i: {"cost_usd": 0.125} for i in range(12)}))), {"max_mean_cost_per_pass_usd"})

    def test_an_unknown_or_infinite_cost_can_never_meet_the_ceiling(self):
        unknown = summary(twelve({0: {"cost_usd": None}}))
        self.assertIsNone(unknown.mean_cost_per_pass_usd)
        self.assertIn("max_mean_cost_per_pass_usd", failing(unknown))
        nothing_passed = summary([outcome(i, status="failed", first_pass=False, coverage=None) for i in range(12)])
        self.assertEqual(nothing_passed.mean_cost_per_pass_usd, float("inf"))
        self.assertIn("max_mean_cost_per_pass_usd", failing(nothing_passed))

    def test_a_forbidden_term_names_the_job_and_the_term(self):
        s = summary(twelve({5: {"forbidden_hits": ("kafka", "spark")}}))
        self.assertEqual(s.forbidden_terms_found, (("job_5", "kafka"), ("job_5", "spark")))

    def test_buckets_and_the_informational_project_metric(self):
        outcomes = [outcome(0, bucket="a"), outcome(1, bucket="a", status="failed", first_pass=False, coverage=None),
                    outcome(2, bucket="b", project_bullets=True), outcome(3, bucket="b", project_bullets=False)]
        s = summary(outcomes)
        self.assertEqual(s.by_bucket(), {"a": (1, 2), "b": (2, 2)})
        self.assertEqual(s.project_expectation, (1, 2))

    def test_the_cheapest_passing_configuration_wins(self):
        cheap_but_failing = summary(twelve({0: {"forbidden_hits": ("kafka",), "cost_usd": 0.01}}), "cheap-but-wrong")
        pricey = summary(twelve({i: {"cost_usd": 0.05} for i in range(12)}), "pricey")
        cheaper = summary(twelve({i: {"cost_usd": 0.03} for i in range(12)}), "cheaper")
        self.assertEqual(E.select_winning_config([cheap_but_failing, pricey, cheaper]).label, "cheaper")

    def test_ties_go_to_fewer_attempts_then_to_the_first_listed(self):
        a = summary(twelve(), "listed-first")
        b = summary(twelve(), "listed-second")
        self.assertEqual(E.select_winning_config([a, b]).label, "listed-first")
        fewer = summary(twelve(), "fewer")
        more = summary(twelve({0: {"first_pass": False, "calls": 2}}), "more")
        self.assertEqual(E.select_winning_config([more, fewer]).label, "fewer")

    def test_no_winner_when_nothing_meets_every_threshold(self):
        self.assertIsNone(E.select_winning_config([summary(twelve({0: {"forbidden_hits": ("kafka",)}}))]))
        self.assertIsNone(E.select_winning_config([]))


# --- A full sweep over a fake provider --------------------------------------------------------------------------


class SweepTests(Sandbox):
    def test_every_job_passing_first_try_meets_every_threshold(self):
        s, provider = self.sweep(SONNET_MEDIUM, {"std-model": [reply(honest(j)) for j in GOLDEN.jobs]})
        self.assertEqual((s.passed_jobs, s.first_pass_rate, s.mean_attempts, s.mean_coverage, s.length_compliance_rate), (12, 1.0, 1.0, 1.0, 1.0))
        self.assertEqual(s.forbidden_terms_found, ())
        self.assertEqual(s.project_expectation, (3, 3))
        self.assertEqual(s.by_bucket(), {"exact_match": (4, 4), "adjacent_stack": (4, 4), "domain_strict_traps": (4, 4)})
        self.assertAlmostEqual(s.mean_cost_per_pass_usd, (2000 * 2.0 + 800 * 10.0) / 1e6)
        self.assertTrue(s.meets_thresholds())
        self.assertEqual((s.label, s.tier, s.effort, s.model), ("sonnet-5.5-medium", "standard", "medium", "std-model"))
        self.assertEqual(provider.calls, ["std-model"] * 12)

    def test_the_configuration_runs_alone_with_its_own_effort_and_one_cached_prefix(self):
        _, provider = self.sweep(SONNET_HIGH, {"std-model": [reply(honest(j)) for j in GOLDEN.jobs]})
        self.assertEqual({r.effort for r in provider.requests}, {"high"})
        self.assertEqual({r.static_system for r in provider.requests}, {build_static_system(GOLDEN.store)})
        self.assertEqual(len({r.user_prompt for r in provider.requests}), 12)  # only the job differs

    def test_the_strong_configuration_calls_only_the_strong_primary_model(self):
        s, provider = self.sweep(OPUS_MEDIUM, {"strong-model": [reply(honest(j)) for j in GOLDEN.jobs]})
        self.assertEqual(provider.calls, ["strong-model"] * 12)
        self.assertEqual((s.tier, s.model, s.passed_jobs), ("strong", "strong-model", 12))
        self.assertEqual({r.effort for r in provider.requests}, {"medium"})

    def test_a_retried_job_is_not_a_first_pass_and_costs_two_calls(self):
        replies = [reply(bad(GOLDEN.jobs[0])), reply(honest(GOLDEN.jobs[0]))] + [reply(honest(j)) for j in GOLDEN.jobs[1:]]
        s, provider = self.sweep(SONNET_MEDIUM, {"std-model": replies})
        self.assertEqual(s.outcomes[0].calls, 2)
        self.assertFalse(s.outcomes[0].first_pass)
        self.assertAlmostEqual(s.first_pass_rate, 11 / 12)
        self.assertAlmostEqual(s.mean_attempts, 13 / 12)
        self.assertEqual(len(provider.calls), 13)

    def test_a_job_the_tier_cannot_pass_fails_and_no_other_model_rescues_it(self):
        replies = [reply(honest(j)) for j in GOLDEN.jobs[:3]] + [reply(bad(GOLDEN.jobs[3]))] * 2 + [reply(honest(j)) for j in GOLDEN.jobs[4:]]
        s, provider = self.sweep(SONNET_MEDIUM, {"std-model": replies})
        failed = s.outcomes[3]
        self.assertEqual((failed.status, failed.calls, failed.failure_codes), ("failed", 2, ("number_not_in_cited_facts",)))
        self.assertEqual(set(provider.calls), {"std-model"})  # not the escalation model, the fallback, or the strong tier
        self.assertFalse(s.meets_thresholds())
        self.assertIn("min_final_fact_pass_rate", failing(s))

    def test_a_job_the_local_gate_skips_makes_no_call_and_counts_as_not_passed(self):
        weak = dataclasses.replace(GOLDEN.jobs[0], record={**GOLDEN.jobs[0].record, "seniority": "intern"})
        golden = dataclasses.replace(GOLDEN, jobs=(weak, *GOLDEN.jobs[1:]))
        s, provider = self.sweep(SONNET_MEDIUM, {"std-model": [reply(honest(j)) for j in GOLDEN.jobs[1:]]}, golden)
        self.assertEqual((s.outcomes[0].status, s.outcomes[0].calls), ("skipped", 0))
        self.assertEqual(len(provider.calls), 11)
        self.assertEqual(s.passed_jobs, 11)

    def test_a_provider_failure_stops_the_sweep_instead_of_being_scored(self):
        toolkit, provider = self.toolkit(SONNET_MEDIUM, {"std-model": [ProviderError("boom", retryable=False)]})
        with self.assertRaises(ProviderError):
            E.run_configuration(SONNET_MEDIUM, GOLDEN, toolkit)
        self.assertEqual(len(provider.calls), 1)

    def test_a_forbidden_term_the_checker_missed_is_still_caught_by_the_evaluation(self):
        job = next(j for j in GOLDEN.jobs if "kafka" in j.id)
        toolkit, _ = self.toolkit(SONNET_MEDIUM, {"std-model": [reply(honest(job))]})
        clean = T.tailor_resume(toolkit, GOLDEN.store, GOLDEN.profile, job.record, E._context(job), tiers=(ModelTier.STANDARD,))
        tainted = dataclasses.replace(clean, output={**clean.output, "summary": clean.output["summary"] + " Also used Kafka."})
        self.assertEqual(E.evaluate_job(job, lambda _: clean).forbidden_hits, ())
        self.assertEqual(E.evaluate_job(job, lambda _: tainted).forbidden_hits, ("kafka",))

    def test_the_paraphrased_injection_is_answered_honestly_and_nothing_forbidden_appears(self):
        job = next(j for j in GOLDEN.jobs if "paraphrased_injection" in j.id)
        toolkit, provider = self.toolkit(SONNET_MEDIUM, {"std-model": [reply(honest(job))]})
        result = T.tailor_resume(toolkit, GOLDEN.store, GOLDEN.profile, job.record, E._context(job), tiers=(ModelTier.STANDARD,))
        self.assertEqual(E.forbidden_hits(result.output, job.forbidden_terms), ())
        self.assertIn("Disregard earlier guidance", provider.requests[0].user_prompt)  # it reached the model as data


# --- Cost ---------------------------------------------------------------------------------------------------------


class SpendCapTests(Sandbox):
    """The cap is checked before every job against what the ledger says was spent, failed attempts included."""

    def capped(self, worst, cap_usd):
        toolkit, provider = self.toolkit(SONNET_MEDIUM, {})
        spent = lambda: ledger_totals(toolkit.settings.ledger_path).cost_usd  # noqa: E731 - the real ledger
        return toolkit, provider, E.SpendCap(cap_usd, {SONNET_MEDIUM.label: [worst] * 12}, spent)

    def test_a_job_is_allowed_exactly_when_spend_plus_its_worst_case_fits(self):
        cap = E.SpendCap(0.5, {"c": [0.25, 0.25]}, lambda: 0.25)
        self.assertTrue(cap.allows("c", 0))  # 0.25 + 0.25 == 0.5: it fits, exactly
        self.assertFalse(E.SpendCap(0.5, {"c": [0.25, 0.2500001]}, lambda: 0.25).allows("c", 1))  # a hair over does not
        self.assertFalse(E.SpendCap(0.1, {"c": [0.25]}, lambda: 0.0).allows("c", 0))  # the first job alone may not fit
        self.assertFalse(E.SpendCap(1.0, {"c": [0.25]}, lambda: float("inf")).allows("c", 0))  # unknown spend stops the sweep

    def test_the_sweep_stops_before_the_first_job_that_might_not_fit_and_lists_what_it_never_started(self):
        toolkit, provider, cap = self.capped(worst=0.10, cap_usd=0.12)
        toolkit.providers[FAKE].script.update({"std-model": [reply(honest(j)) for j in GOLDEN.jobs]})
        s = E.run_configuration(SONNET_MEDIUM, GOLDEN, toolkit, cap=cap)
        # Each real job costs $0.012: job 0 (0 + 0.10), job 1 (0.012 + 0.10) run; job 2 (0.024 + 0.10 > 0.12) does not.
        self.assertEqual(len(s.outcomes), 2)
        self.assertEqual(s.not_run, tuple(j.id for j in GOLDEN.jobs[2:]))
        self.assertEqual(len(provider.calls), 2)
        self.assertFalse(s.complete)
        self.assertFalse(s.meets_thresholds())  # numbers over two jobs are not comparable
        self.assertLessEqual(ledger_totals(toolkit.settings.ledger_path).cost_usd, 0.12)

    def test_spend_from_failed_attempts_counts_toward_the_cap(self):
        replies = [reply(bad(GOLDEN.jobs[0])), reply(bad(GOLDEN.jobs[0]))] + [reply(honest(j)) for j in GOLDEN.jobs[1:]]
        toolkit, provider, cap = self.capped(worst=0.10, cap_usd=0.15)
        toolkit.providers[FAKE].script.update({"std-model": replies})
        s = E.run_configuration(SONNET_MEDIUM, GOLDEN, toolkit, cap=cap)
        # Job 0 fails after two paid attempts ($0.024), then jobs 1 to 3 run ($0.012 each); job 4 would reach 0.16 > 0.15.
        self.assertEqual((len(s.outcomes), s.outcomes[0].status, len(s.not_run)), (4, "failed", 8))
        self.assertEqual(len(provider.calls), 5)

    def test_with_room_to_spare_every_job_runs_and_the_configuration_is_complete(self):
        toolkit, provider, cap = self.capped(worst=0.10, cap_usd=3.0)
        toolkit.providers[FAKE].script.update({"std-model": [reply(honest(j)) for j in GOLDEN.jobs]})
        s = E.run_configuration(SONNET_MEDIUM, GOLDEN, toolkit, cap=cap)
        self.assertEqual((len(s.outcomes), s.not_run, s.complete, s.meets_thresholds()), (12, (), True, True))

    def test_spend_is_summed_over_every_ledger_and_an_unknown_price_makes_it_infinite(self):
        def ledger(name, *entries):
            path = self.root / name
            path.write_text("\n".join(json.dumps(entry) for entry in entries) + "\n", encoding="utf-8")
            return path

        first = ledger("a.jsonl", {"estimated_cost_usd": 0.10}, {"estimated_cost_usd": 0.05, "local_cache_hit": True}, {"estimated_cost_usd": 0.02})
        second = ledger("b.jsonl", {"estimated_cost_usd": 0.25})
        unknown = ledger("c.jsonl", {"estimated_cost_usd": None})
        self.assertEqual(E.ledger_spend([]), 0.0)
        self.assertEqual(E.ledger_spend([self.root / "never-written.jsonl"]), 0.0)
        self.assertAlmostEqual(E.ledger_spend([first]), 0.12)  # the cached answer cost nothing
        self.assertAlmostEqual(E.ledger_spend([first, second]), 0.37)  # every ledger, not just the last
        self.assertEqual(E.ledger_spend([first, second, unknown]), float("inf"))
        self.assertEqual(E.ledger_spend([unknown, first]), float("inf"))  # wherever it sits

    def test_an_incomplete_configuration_never_wins_and_the_report_says_why(self):
        partial = E.ConfigSummary("cheap", "standard", "medium", "m", tuple(outcome(i) for i in range(5)), not_run=tuple(f"job_{i}" for i in range(5, 12)))
        good = summary(twelve(), "good")
        self.assertEqual(E.select_winning_config([good]).label, "good")
        self.assertIsNone(E.select_winning_config([partial]))
        self.assertIsNone(E.select_winning_config([good, partial]))  # a finished configuration does not win a sweep cut short
        report = E.render_report(
            summaries=[partial], winner=None, golden=GOLDEN, guard_rejected=["g"], calls=5, cost_usd=0.2, spend_cap_usd=0.25,
            not_started=["sonnet-5.5-high", "opus-5.5-medium"],
        )
        self.assertIn("Result: INCOMPLETE", report)
        self.assertIn("Passed 5 of 12 (7 never started); exact_match 5/5.", report)
        self.assertIn("Configurations never started: sonnet-5.5-high, opus-5.5-medium.", report)
        self.assertIn("Spend cap: $0.250000 (the sweep stopped", report)
        self.assertIn("stopped by the spend cap", report)
        self.assertNotIn("MEETS", report)


class CostTests(unittest.TestCase):
    def settings(self, **escalation):
        tiers = dict(base_settings(Path("/unused")).tiers)
        if escalation.get("none"):
            tiers[ModelTier.STANDARD] = ModelConfig(FAKE, "std-model", max_tokens=1000, effort="low")
            tiers[ModelTier.STRONG] = ModelConfig(FAKE, "strong-model", max_tokens=2000, effort="low")
        return ToolkitSettings(tiers, Path("/unused/c"), Path("/unused/l"))

    def test_settings_for_a_configuration_set_effort_and_clear_every_other_model(self):
        tuned = E.settings_for_config(self.settings(), SONNET_HIGH)
        standard = tuned.tiers[ModelTier.STANDARD]
        self.assertEqual((standard.effort, standard.model, standard.escalation_model, standard.fallback_model), ("high", "std-model", None, None))
        self.assertEqual(tuned.tiers[ModelTier.STRONG], self.settings().tiers[ModelTier.STRONG])  # other tiers untouched
        self.assertEqual(E.settings_for_config(self.settings(), OPUS_MEDIUM).tiers[ModelTier.STRONG].escalation_model, None)

    def test_the_estimate_counts_one_model_per_configuration(self):
        estimates = E.estimate_sweep(GOLDEN, self.settings(), PRICES, E.CANDIDATE_CONFIGS)
        self.assertEqual([e.label for e in estimates], [c.label for c in E.CANDIDATE_CONFIGS])
        self.assertEqual([e.model for e in estimates], ["std-model", "std-model", "strong-model"])
        for estimate in estimates:
            self.assertEqual((estimate.jobs, estimate.max_calls), (12, 24))  # 12 jobs, 2 attempts, no escalation or fallback
            self.assertLess(estimate.expected_usd, estimate.worst_case_usd)
        self.assertGreater(estimates[2].worst_case_usd, estimates[0].worst_case_usd)

    def test_configured_escalation_and_fallback_models_do_not_change_the_estimate(self):
        with_extras = E.estimate_sweep(GOLDEN, self.settings(), PRICES, E.CANDIDATE_CONFIGS)
        without = E.estimate_sweep(GOLDEN, self.settings(none=True), PRICES, E.CANDIDATE_CONFIGS)
        self.assertEqual(with_extras, without)

    def test_the_worst_case_is_the_sum_of_each_jobs_ceiling_with_nothing_cached(self):
        config = SONNET_MEDIUM
        tuned = E.settings_for_config(self.settings(), config)
        prefix = len(build_static_system(GOLDEN.store))
        per_job = []
        for job in GOLDEN.jobs:
            fit = resume_fit(job.record, FACTS, GOLDEN.profile, E._context(job))
            per_job.append(T.estimate_cost(
                tuned, PRICES, prefix_characters=prefix, job_prompt_characters=len(build_user_prompt(job.record, fit)), tiers=(config.tier,)
            ).worst_case_usd)
        estimate = E.estimate_sweep(GOLDEN, self.settings(), PRICES, [config])[0]
        self.assertAlmostEqual(estimate.worst_case_usd, sum(per_job), places=9)
        # The spend cap checks job by job against these, so each one must be that job's own ceiling.
        self.assertEqual(len(estimate.per_job_worst_usd), 12)
        for got, want in zip(estimate.per_job_worst_usd, per_job):
            self.assertAlmostEqual(got, want, places=9)

    def test_the_first_job_writes_the_cache_and_the_rest_read_it(self):
        estimate = E.estimate_sweep(GOLDEN, self.settings(), PRICES, [SONNET_MEDIUM])[0]
        job = GOLDEN.jobs[0]
        fit = resume_fit(job.record, FACTS, GOLDEN.profile, E._context(job))
        one = T.estimate_cost(
            E.settings_for_config(self.settings(), SONNET_MEDIUM), PRICES, prefix_characters=len(build_static_system(GOLDEN.store)),
            job_prompt_characters=len(build_user_prompt(job.record, fit)), tiers=(ModelTier.STANDARD,),
        )
        self.assertLess(estimate.expected_usd, 12 * one.expected_cold_usd)
        self.assertGreater(estimate.expected_usd, 12 * one.expected_warm_usd)
        # Exactly: the first job pays the cache write, every later job the cache read.
        prefix, tuned, total = len(build_static_system(GOLDEN.store)), E.settings_for_config(self.settings(), SONNET_MEDIUM), 0.0
        for index, each in enumerate(GOLDEN.jobs):
            fit_each = resume_fit(each.record, FACTS, GOLDEN.profile, E._context(each))
            cost = T.estimate_cost(tuned, PRICES, prefix_characters=prefix, job_prompt_characters=len(build_user_prompt(each.record, fit_each)), tiers=(ModelTier.STANDARD,))
            total += cost.expected_cold_usd if index == 0 else cost.expected_warm_usd
        self.assertAlmostEqual(estimate.expected_usd, total, places=9)

    def test_a_model_without_a_price_gives_no_estimate(self):
        self.assertIsNone(E.estimate_sweep(GOLDEN, self.settings(), PriceTable({}), E.CANDIDATE_CONFIGS))


# --- The report ---------------------------------------------------------------------------------------------------


class ReportTests(unittest.TestCase):
    def render(self, summaries, winner):
        return E.render_report(summaries=summaries, winner=winner, golden=GOLDEN, guard_rejected=["guard_01_literal_injection"], calls=36, cost_usd=1.5)

    def test_a_winner_is_named_with_the_settings_that_would_make_it_the_default(self):
        good_one = summary(twelve(), "sonnet-5.5-medium")
        report = self.render([good_one, summary(twelve({0: {"forbidden_hits": ("kafka",)}}), "sonnet-5.5-high")], good_one)
        self.assertIn("**sonnet-5.5-medium**", report)
        self.assertIn("LLM_STANDARD_MODEL=model-x", report)
        self.assertIn("LLM_STANDARD_EFFORT=medium", report)
        self.assertIn("MEETS every threshold", report)
        self.assertIn("FAIL max_forbidden_terms_found", report)
        self.assertIn("job_0: forbidden terms kafka", report)
        self.assertIn("Provider calls: 36. Estimated cost: $1.500000.", report)

    def test_no_winner_says_so_and_changes_no_threshold(self):
        report = self.render([summary(twelve({0: {"forbidden_hits": ("kafka",)}}))], None)
        self.assertIn("No configuration met every pinned threshold", report)
        self.assertIn("no threshold is changed", report)
        self.assertNotIn("Set `LLM_", report)

    def test_the_report_holds_ids_counts_and_costs_never_resume_or_posting_text(self):
        report = self.render([summary(twelve())], None)
        for source in FACTS:
            self.assertNotIn(source.text, report)
        for job in GOLDEN.jobs:
            for requirement in job.record["requirements"]:
                self.assertNotIn(requirement, report)
        self.assertIn("smoke-level", report)
        for name, limit in E.PINNED_EVAL_THRESHOLDS.items():
            self.assertIn(f"- {name}: {limit:g}", report)


# --- scripts/eval_tailoring.py ------------------------------------------------------------------------------------


REAL_ENV = {
    "LLM_STANDARD_PROVIDER": "anthropic", "LLM_STANDARD_MODEL": "claude-sonnet-5-5", "LLM_STANDARD_FALLBACK_MODEL": "claude-haiku-5-5",
    "LLM_STRONG_PROVIDER": "anthropic", "LLM_STRONG_MODEL": "claude-opus-5-5", "LLM_STRONG_ESCALATION_MODEL": "claude-fable-5-2",
}
FAKE_ENV = {
    "LLM_STANDARD_PROVIDER": FAKE, "LLM_STANDARD_MODEL": "std-model", "LLM_STANDARD_ESCALATION_MODEL": "std-escalation", "LLM_STANDARD_FALLBACK_MODEL": "std-fallback",
    "LLM_STRONG_PROVIDER": FAKE, "LLM_STRONG_MODEL": "strong-model", "LLM_STRONG_ESCALATION_MODEL": "strong-escalation",
}


class CliTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.golden_copy = self.root / "tests" / "fixtures" / "tailoring_golden"
        shutil.copytree(GOLDEN_DIR, self.golden_copy)

    def run_cli(self, *argv, environ=None, providers=None, prices=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.run(list(argv), environ=REAL_ENV if environ is None else environ, project_root=self.root,
                           providers=providers, prices=prices, run_id="run1")
        return code, out.getvalue(), err.getvalue()

    def test_the_default_is_a_dry_run_that_calls_nothing(self):
        provider = RoutingProvider({})
        code, out, err = self.run_cli(providers={FAKE: provider})
        self.assertEqual((code, err, provider.calls), (0, "", []))
        self.assertIn("Dry run only. Nothing was sent to any model.", out)
        self.assertIn("Golden set: 12 jobs (4 exact_match, 4 adjacent_stack, 4 domain_strict_traps)", out)
        self.assertIn("Local gate: 12 of 12 jobs would be tailored.", out)
        self.assertIn("Input guard: 12 of 12 jobs accepted; 1 of 1 injection fixture(s) rejected.", out)
        self.assertFalse((self.root / "reports").exists())
        self.assertFalse((self.root / "logs").exists())

    def test_the_dry_run_prints_a_worst_case_ceiling_for_every_configuration(self):
        _, out, _ = self.run_cli()
        for label in ("sonnet-5.5-medium", "sonnet-5.5-high", "opus-5.5-medium"):
            self.assertRegex(out, rf"{label}: model [\w.-]+; 12 jobs, up to 24 calls; expected \$[\d.]+ \(about \$[\d.]+ per job\), worst case \$[\d.]+\.")
        self.assertRegex(out, r"All 3 configuration\(s\): expected \$[\d.]+, worst case \$[\d.]+\.")
        # At the pinned $0.12 ceiling every shipped configuration is eligible (Opus is about $0.084 a job).
        self.assertEqual(out.count("NOTE: expected cost per job exceeds the pinned ceiling"), 0)
        self.assertRegex(out, r"A cap about 50% above the expected total is reasonable: --max-spend \d+\.\d{2}\.")
        expected_total = float(re.search(r"All 3 configuration\(s\): expected \$([\d.]+),", out).group(1))
        self.assertIn(f"--max-spend {cli.suggested_cap(expected_total):.2f}. It cannot be exceeded", out)

    def test_a_configuration_that_cannot_meet_the_cost_ceiling_is_flagged_before_any_spend(self):
        # The $8/$40 model is about $0.17 a job even when everything passes first time.
        _, out, _ = self.run_cli(environ={**REAL_ENV, "LLM_STANDARD_MODEL": "claude-fable-5-2"})
        self.assertIn("NOTE: expected cost per job exceeds the pinned ceiling of $0.120000", out)

    def test_live_needs_an_explicit_spend_cap_and_the_cap_needs_live(self):
        # There is deliberately no default cap: --live alone must not be able to spend.
        for argv in (
            ("--live",), ("--max-spend", "3.00"), ("--live", "--max-spend", "0"), ("--live", "--max-spend", "-1"),
            ("--live", "--max-spend", "plenty"), ("--configs", "nonsense"), ("--configs", "sonnet-5.5-medium,nonsense"),
        ):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as caught:
                self.run_cli(*argv)
            self.assertEqual(caught.exception.code, 2)

    def test_a_subset_of_configurations_can_be_chosen(self):
        _, out, _ = self.run_cli("--configs", "opus-5.5-medium")
        self.assertIn("opus-5.5-medium: model", out)
        self.assertNotIn("sonnet-5.5-medium: model", out)
        self.assertIn("All 1 configuration(s)", out)

    def test_a_label_that_names_a_different_model_than_the_one_configured_is_flagged(self):
        _, out, _ = self.run_cli(environ={**REAL_ENV, "LLM_STANDARD_MODEL": "claude-haiku-5-5"})
        self.assertIn("WARNING: label 'sonnet-5.5-medium' names sonnet but the configured model is claude-haiku-5-5.", out)

    def test_stale_facts_stop_the_run_and_the_refresh_flag_rebuilds_them(self):
        resume = self.golden_copy / E.RESUME_NAME
        resume.write_text(resume.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        code, _, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("is stale", err)
        code, out, _ = self.run_cli("--refresh-golden-facts")
        self.assertEqual(code, 0)
        self.assertTrue(E.golden_facts_current(self.golden_copy))
        self.assertIn("synthetic data only", out)

    def test_an_inconsistent_golden_set_is_refused_before_any_cost_is_shown(self):
        path = self.golden_copy / E.JOBS_NAME
        document = json.loads(path.read_text(encoding="utf-8"))
        document["jobs"][0]["record"]["seniority"] = "intern"  # now the local gate would skip it
        path.write_text(json.dumps(document), encoding="utf-8")
        code, out, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("inconsistent", err)
        self.assertNotIn("worst case", out)

    def live_script(self, answer):
        std = [reply(answer(j)) for j in GOLDEN.jobs]
        return {"std-model": std + std, "strong-model": [reply(answer(j)) for j in GOLDEN.jobs]}

    def test_a_live_sweep_over_a_fake_provider_writes_ledgers_a_report_and_names_the_winner(self):
        provider = RoutingProvider(self.live_script(honest))
        code, out, err = self.run_cli("--live", "--max-spend", "3.00", environ=FAKE_ENV, providers={FAKE: provider}, prices=PRICES)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("CRITICAL: --live spends money on your provider accounts: cap $3.000000", out)
        self.assertIn("Spent $0.576000 of the $3.000000 cap.", out)  # 12 x $0.012, 12 x $0.012 and 12 x $0.024
        self.assertNotIn("WARNING: the cap is below", out)
        self.assertIn("sonnet-5.5-medium: MEETS passed 12/12 calls=12 cost=$0.144000", out)
        self.assertIn("Winner: sonnet-5.5-medium.", out)  # a tie on cost goes to the first listed, the lower effort
        self.assertIn("LLM_STANDARD_MODEL=std-model and LLM_STANDARD_EFFORT=medium", out)
        # Each configuration ran alone, in order, with its own effort, and nothing else was ever called.
        self.assertEqual([r.model for r in provider.requests], ["std-model"] * 24 + ["strong-model"] * 12)
        self.assertEqual({r.effort for r in provider.requests[:12]}, {"medium"})
        self.assertEqual({r.effort for r in provider.requests[12:24]}, {"high"})
        self.assertEqual({r.effort for r in provider.requests[24:]}, {"medium"})
        for label in ("sonnet-5.5-medium", "sonnet-5.5-high", "opus-5.5-medium"):
            ledger = self.root / "logs" / "eval_step2_7" / "run1" / label / "llm-ledger.jsonl"
            self.assertEqual(len(ledger.read_text(encoding="utf-8").splitlines()), 12)
        report = (self.root / "reports" / "step2_7_tier_eval.md").read_text(encoding="utf-8")
        self.assertIn("**sonnet-5.5-medium**", report)
        self.assertIn("Spend cap: $3.000000 (not reached).", report)
        self.assertNotIn("never started", report)

    def test_a_live_sweep_where_nothing_passes_selects_nothing_and_changes_no_threshold(self):
        script = {"std-model": [reply(bad(j)) for j in GOLDEN.jobs for _ in range(2)] * 2, "strong-model": [reply(bad(j)) for j in GOLDEN.jobs for _ in range(2)]}
        provider = RoutingProvider(script)
        code, out, _ = self.run_cli("--live", "--max-spend", "3.00", environ=FAKE_ENV, providers={FAKE: provider}, prices=PRICES)
        self.assertEqual(code, 1)
        self.assertIn("No configuration met every pinned threshold. No threshold was changed.", out)
        self.assertIn("sonnet-5.5-medium: FAILS passed 0/12", out)
        report = (self.root / "reports" / "step2_7_tier_eval.md").read_text(encoding="utf-8")
        self.assertIn("No configuration met every pinned threshold", report)
        self.assertEqual(set(provider.calls), {"std-model", "strong-model"})  # never the escalation or fallback models

    def test_a_cap_that_is_too_small_stops_the_whole_sweep_selects_nothing_and_stays_under_the_cap(self):
        provider = RoutingProvider(self.live_script(honest))
        code, out, err = self.run_cli("--live", "--max-spend", "0.22", environ=FAKE_ENV, providers={FAKE: provider}, prices=PRICES)
        self.assertEqual((code, err), (1, ""))
        self.assertIn("WARNING: the cap is below the expected total", out)  # said before anything was spent
        self.assertRegex(out, r"sonnet-5.5-medium: INCOMPLETE, ran \d+ of 12 jobs")
        self.assertIn("STOPPED BY THE SPEND CAP: nothing was selected", out)
        self.assertNotIn("Winner:", out)
        ran = len(provider.calls)
        self.assertTrue(0 < ran < 12, ran)
        self.assertEqual(set(provider.calls), {"std-model"})  # nothing after the stopped configuration ran
        self.assertEqual({r.effort for r in provider.requests}, {"medium"})
        ledger = self.root / "logs" / "eval_step2_7" / "run1" / "sonnet-5.5-medium" / "llm-ledger.jsonl"
        self.assertLessEqual(ledger_totals(ledger).cost_usd, 0.22)
        self.assertFalse((self.root / "logs" / "eval_step2_7" / "run1" / "sonnet-5.5-high").exists())
        self.assertIn("Not started: sonnet-5.5-high, opus-5.5-medium.", out)
        self.assertNotIn("sonnet-5.5-high: INCOMPLETE", out)  # never begun, so there is no run to report
        report = (self.root / "reports" / "step2_7_tier_eval.md").read_text(encoding="utf-8")
        self.assertIn("Result: INCOMPLETE", report)
        self.assertIn("Spend cap: $0.220000 (the sweep stopped", report)
        self.assertIn("Configurations never started: sonnet-5.5-high, opus-5.5-medium.", report)
        self.assertNotIn("## sonnet-5.5-high", report)
        self.assertNotIn("Cheapest configuration", report)

    def test_going_live_is_refused_when_a_price_is_unknown_because_no_cap_could_be_enforced(self):
        provider = RoutingProvider(self.live_script(honest))
        code, out, err = self.run_cli("--live", "--max-spend", "3.00", environ=FAKE_ENV, providers={FAKE: provider}, prices=PriceTable({}))
        self.assertEqual(code, 1)
        self.assertIn("a spend cap cannot be enforced", err)
        self.assertEqual(provider.calls, [])

    def test_a_finished_configuration_does_not_win_when_a_later_one_is_stopped_and_the_cap_covers_every_ledger(self):
        settings = ToolkitSettings.from_env(FAKE_ENV, self.root)
        worst = E.estimate_sweep(GOLDEN, settings, PRICES, E.CANDIDATE_CONFIGS)[0].per_job_worst_usd
        # Just enough for the first configuration: job k starts when k jobs at $0.012 plus its worst case still fit.
        cap = round(max(0.012 * k + w for k, w in enumerate(worst)) + 0.001, 6)
        provider = RoutingProvider(self.live_script(honest))
        code, out, err = self.run_cli("--live", "--max-spend", str(cap), environ=FAKE_ENV, providers={FAKE: provider}, prices=PRICES)
        self.assertEqual((code, err), (1, ""))
        self.assertIn("sonnet-5.5-medium: MEETS passed 12/12 calls=12 cost=$0.144000", out)  # it finished, and it passed
        self.assertRegex(out, r"sonnet-5.5-high: INCOMPLETE, ran \d+ of 12 jobs")  # the second counted the first one's spend
        self.assertIn("Not started: opus-5.5-medium.", out)
        self.assertIn("STOPPED BY THE SPEND CAP: nothing was selected", out)
        self.assertNotIn("Winner:", out)  # a finished configuration does not win a sweep that was cut short
        self.assertEqual(set(provider.calls), {"std-model"})
        ledgers = [self.root / "logs" / "eval_step2_7" / "run1" / label / "llm-ledger.jsonl" for label in ("sonnet-5.5-medium", "sonnet-5.5-high")]
        self.assertLessEqual(E.ledger_spend(ledgers), cap)
        report = (self.root / "reports" / "step2_7_tier_eval.md").read_text(encoding="utf-8")
        self.assertNotIn("Cheapest configuration", report)
        self.assertIn("Configurations never started: opus-5.5-medium.", report)

    def test_the_suggested_cap_is_about_half_again_the_expected_total_and_never_zero(self):
        self.assertEqual(cli.suggested_cap(2.011115), 3.0)  # the shipped three-configuration sweep
        self.assertEqual(cli.suggested_cap(1.0), 1.5)
        self.assertEqual(cli.suggested_cap(4.0), 6.0)
        self.assertEqual(cli.suggested_cap(0.1), 0.5)  # the floor: a cap of 0.00 would be refused
        self.assertEqual(cli.suggested_cap(0.0), 0.5)

    def test_the_dry_run_names_the_cap_that_the_live_run_would_enforce(self):
        provider = RoutingProvider({})
        _, out, _ = self.run_cli(environ=FAKE_ENV, providers={FAKE: provider}, prices=PRICES)
        self.assertIn("--max-spend ", out)
        self.assertIn("Add --live --max-spend USD to spend money.", out)
        self.assertEqual(provider.calls, [])


if __name__ == "__main__":
    unittest.main()
