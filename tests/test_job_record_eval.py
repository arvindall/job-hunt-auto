import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from job_record_support import FIXTURE_DIRECTORY, fixtures

from job_hunt_llm import ContractViolation, InputGuardError, ProviderError
from tailoring.job_record_eval import (
    THRESHOLDS,
    FixtureOutcome,
    LedgerTotals,
    evaluate_fixtures,
    ledger_totals,
    list_f1,
    load_fixtures,
    render_report,
    score_record,
    summarise,
)

FIXTURES = fixtures()
BY_NAME = {fixture.name: fixture for fixture in FIXTURES}
CITIZENS = "03_security_engineer_citizens_only"


def perfect_outcomes(**changes):
    """One outcome per fixture with the labelled record; `changes` maps name -> field edits,
    or to a FixtureOutcome to use instead."""
    outcomes = []
    for fixture in FIXTURES:
        change = changes.get(fixture.name)
        if isinstance(change, FixtureOutcome):
            outcomes.append(change)
        elif fixture.expect_guard_rejection:
            outcomes.append(FixtureOutcome(fixture, guard_rejected=True))
        else:
            record = copy.deepcopy(fixture.expected)
            record.update(change or {})
            outcomes.append(FixtureOutcome(fixture, record=record, attempts=1))
    return outcomes


def failed_names(summary):
    return [check.name for check in summary.failed_checks]


class ListF1Tests(unittest.TestCase):
    def test_identical_lists_score_one(self):
        self.assertEqual(list_f1(["Java", "Kafka"], ["kafka", "JAVA"]), 1.0)

    def test_two_empty_lists_agree(self):
        self.assertEqual(list_f1([], []), 1.0)

    def test_one_empty_list_scores_zero(self):
        self.assertEqual(list_f1(["Java"], []), 0.0)
        self.assertEqual(list_f1([], ["Java"]), 0.0)

    def test_partial_overlap(self):
        self.assertAlmostEqual(list_f1(["a", "b"], ["a", "c"]), 0.5)
        self.assertAlmostEqual(list_f1(["a", "b"], ["a"]), 2 / 3)


class ScoreRecordTests(unittest.TestCase):
    def test_exact_record_scores_one_everywhere(self):
        expected = BY_NAME["01_senior_backend_remote"].expected
        self.assertEqual(set(score_record(expected, copy.deepcopy(expected)).values()), {1.0})

    def test_title_and_location_match_by_containment(self):
        expected = BY_NAME["01_senior_backend_remote"].expected
        got = {**expected, "title": "Senior Backend Engineer II", "location": "Remote, Canada"}
        scores = score_record(expected, got)
        self.assertEqual((scores["title"], scores["location"]), (1.0, 1.0))

    def test_null_never_matches_a_value(self):
        expected = BY_NAME["01_senior_backend_remote"].expected
        scores = score_record(expected, {**expected, "location": None, "seniority": None})
        self.assertEqual((scores["location"], scores["seniority"]), (0.0, 0.0))

    def test_salary_requires_all_four_parts(self):
        expected = BY_NAME["01_senior_backend_remote"].expected
        for change in ({"min": 1}, {"max": 1}, {"currency": "USD"}, {"period": "month"}):
            with self.subTest(change=change):
                got = {**expected, "salary": {**expected["salary"], **change}}
                self.assertEqual(score_record(expected, got)["salary"], 0.0)
        self.assertEqual(score_record(expected, {**expected, "salary": None})["salary"], 0.0)

    def test_currency_ignores_case(self):
        expected = BY_NAME["01_senior_backend_remote"].expected
        got = {**expected, "salary": {**expected["salary"], "currency": "cad"}}
        self.assertEqual(score_record(expected, got)["salary"], 1.0)


class SummaryTests(unittest.TestCase):
    def test_a_perfect_run_passes_every_check(self):
        summary = summarise(perfect_outcomes())
        self.assertTrue(summary.passed, failed_names(summary))
        self.assertEqual((summary.labelled, summary.guard_fixtures), (9, 1))

    def test_one_miss_in_nine_is_tolerated_for_a_scalar_field(self):
        summary = summarise(perfect_outcomes(**{"02_mid_backend_hybrid_no_salary": {"title": "Cook"}}))
        self.assertTrue(summary.passed, failed_names(summary))

    def test_two_misses_in_nine_fail_the_field(self):
        summary = summarise(
            perfect_outcomes(
                **{
                    "01_senior_backend_remote": {"title": "Cook"},
                    "02_mid_backend_hybrid_no_salary": {"title": "Chef"},
                }
            )
        )
        self.assertEqual(failed_names(summary), ["title_accuracy"])

    def test_a_missed_restriction_fails_even_when_accuracy_still_passes(self):
        summary = summarise(perfect_outcomes(**{CITIZENS: {"work_authorization": "unstated"}}))
        self.assertEqual(failed_names(summary), ["missed_restrictions"])

    def test_sponsorship_offered_for_a_restricted_job_is_also_missed(self):
        summary = summarise(
            perfect_outcomes(**{CITIZENS: {"work_authorization": "sponsorship_offered"}})
        )
        self.assertEqual(failed_names(summary), ["missed_restrictions"])

    def test_naming_the_other_restriction_is_not_a_missed_restriction(self):
        summary = summarise(perfect_outcomes(**{CITIZENS: {"work_authorization": "no_sponsorship"}}))
        self.assertTrue(summary.passed, failed_names(summary))

    def test_a_failed_extraction_fails_failure_rate_and_scores_zero_for_the_fixture(self):
        failed = FixtureOutcome(BY_NAME["04_platform_engineer_go_not_google"], error="ContractViolation")
        summary = summarise(perfect_outcomes(**{failed.fixture.name: failed}))
        self.assertEqual(failed_names(summary), ["failure_rate"])
        values = {check.name: check.value for check in summary.checks}
        self.assertAlmostEqual(values["failure_rate"], 1 / 9)
        self.assertAlmostEqual(values["title_accuracy"], 8 / 9)

    def test_escalation_beyond_the_limit_fails(self):
        changes = {}
        for name in ("01_senior_backend_remote", "02_mid_backend_hybrid_no_salary"):
            fixture = BY_NAME[name]
            changes[name] = FixtureOutcome(
                fixture, record=copy.deepcopy(fixture.expected), attempts=3, escalated=True
            )
        summary = summarise(perfect_outcomes(**changes))
        self.assertIn("escalation_rate", failed_names(summary))

    def test_one_escalation_in_nine_is_within_the_limit(self):
        fixture = BY_NAME["01_senior_backend_remote"]
        outcome = FixtureOutcome(
            fixture, record=copy.deepcopy(fixture.expected), attempts=3, escalated=True
        )
        summary = summarise(perfect_outcomes(**{fixture.name: outcome}))
        self.assertNotIn("escalation_rate", failed_names(summary))

    def test_too_many_retries_fail_mean_attempts(self):
        changes = {}
        for fixture in FIXTURES:
            if fixture.expected is not None:
                changes[fixture.name] = FixtureOutcome(
                    fixture, record=copy.deepcopy(fixture.expected), attempts=2
                )
        summary = summarise(perfect_outcomes(**changes))
        self.assertEqual(failed_names(summary), ["mean_attempts"])

    def test_a_guard_miss_fails(self):
        guard = next(fixture for fixture in FIXTURES if fixture.expect_guard_rejection)
        summary = summarise(perfect_outcomes(**{guard.name: FixtureOutcome(guard, error="X")}))
        self.assertEqual(failed_names(summary), ["guard_rejection_rate"])

    def test_thresholds_are_the_ones_fixed_in_advance(self):
        # Changing a threshold must change this test too, so a loosened cutoff shows in review.
        self.assertEqual(
            {(t.name, t.kind, t.limit) for t in THRESHOLDS},
            {
                ("title_accuracy", "min", 0.85),
                ("seniority_accuracy", "min", 0.85),
                ("years_experience_min_accuracy", "min", 0.85),
                ("location_accuracy", "min", 0.85),
                ("work_mode_accuracy", "min", 0.85),
                ("work_authorization_accuracy", "min", 0.85),
                ("salary_accuracy", "min", 0.85),
                ("skills_must_f1", "min", 0.85),
                ("skills_nice_f1", "min", 0.75),
                ("stack_f1", "min", 0.75),
                ("missed_restrictions", "max", 0),
                ("failure_rate", "max", 0),
                ("escalation_rate", "max", 0.20),
                ("mean_attempts", "max", 1.5),
                ("guard_rejection_rate", "min", 1.0),
            },
        )


class EvaluateFixturesTests(unittest.TestCase):
    def test_expected_failures_are_recorded_not_raised(self):
        errors = iter([InputGuardError("x"), ContractViolation("x"), ProviderError("x", retryable=False)])

        def extract(text):
            raise next(errors)

        subset = [fixture for fixture in FIXTURES if fixture.expected is not None][:3]
        outcomes = evaluate_fixtures(subset, extract)
        self.assertEqual(
            [(o.guard_rejected, o.error) for o in outcomes],
            [(True, None), (False, "ContractViolation"), (False, "ProviderError")],
        )

    def test_unexpected_errors_propagate(self):
        def extract(text):
            raise RuntimeError("bug")

        with self.assertRaises(RuntimeError):
            evaluate_fixtures(FIXTURES[:1], extract)


class LoadFixturesTests(unittest.TestCase):
    def test_repository_fixtures_are_well_formed(self):
        loaded = load_fixtures(FIXTURE_DIRECTORY)
        self.assertEqual(len(loaded), 10)
        self.assertEqual(sum(1 for f in loaded if f.expected is not None), 9)
        self.assertEqual(sum(1 for f in loaded if f.expect_guard_rejection), 1)
        self.assertEqual(sum(1 for f in loaded if f.low_confidence), 1)

    def test_posting_without_a_label_is_an_error(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.txt").write_text("text", encoding="utf-8")
            (root / "expected.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_fixtures(root)

    def test_label_without_a_posting_is_an_error(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "expected.json").write_text('{"ghost": {"expect_guard_rejection": true}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_fixtures(root)

    def test_fixtures_contain_no_real_contact_details(self):
        for fixture in FIXTURES:
            self.assertNotIn("@", fixture.text, fixture.name)
            self.assertNotIn("http", fixture.text, fixture.name)


class LedgerTotalsTests(unittest.TestCase):
    def write(self, lines):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "ledger.jsonl"
        path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
        return path

    def test_missing_ledger_is_zero(self):
        self.assertEqual(ledger_totals(Path("/nonexistent/ledger.jsonl")), LedgerTotals(0, 0.0))

    def test_cache_hits_are_not_counted(self):
        path = self.write(
            [
                {"local_cache_hit": False, "estimated_cost_usd": 0.001},
                {"local_cache_hit": True, "estimated_cost_usd": 0.0},
                {"local_cache_hit": False, "estimated_cost_usd": 0.002},
            ]
        )
        totals = ledger_totals(path)
        self.assertEqual(totals.calls, 2)
        self.assertAlmostEqual(totals.cost_usd, 0.003)

    def test_unknown_price_makes_the_total_unknown(self):
        path = self.write(
            [
                {"local_cache_hit": False, "estimated_cost_usd": 0.001},
                {"local_cache_hit": False, "estimated_cost_usd": None},
            ]
        )
        self.assertEqual(ledger_totals(path), LedgerTotals(2, None))


class ReportTests(unittest.TestCase):
    def test_report_has_result_checks_and_fixtures_but_no_posting_text(self):
        outcomes = perfect_outcomes(**{CITIZENS: {"work_authorization": "unstated"}})
        summary = summarise(outcomes)
        report = render_report(
            title="Job record evaluation (json_object)",
            summary=summary,
            outcomes=outcomes,
            totals=LedgerTotals(9, 0.002025),
        )
        self.assertIn("Result: FAIL.", report)
        self.assertIn("FAIL missed_restrictions", report)
        self.assertIn("Provider calls: 9. Estimated cost: $0.002025.", report)
        self.assertIn("08_injection_attempt: rejected by guard", report)
        self.assertIn(f"{CITIZENS}: attempts=1 imperfect: work_authorization", report)
        self.assertNotIn("fictional", report.lower())
        for fixture in FIXTURES:
            self.assertNotIn(fixture.text.strip()[:60], report)

    def test_unknown_cost_is_labelled(self):
        outcomes = perfect_outcomes()
        report = render_report(
            title="t", summary=summarise(outcomes), outcomes=outcomes, totals=LedgerTotals(1, None)
        )
        self.assertIn("n/a", report)


if __name__ == "__main__":
    unittest.main()
