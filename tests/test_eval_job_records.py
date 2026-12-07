import contextlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from job_record_support import FIXTURE_DIRECTORY, FixtureProvider, fixtures

from job_hunt_llm import PriceTable, ToolkitSettings
import eval_job_records

ENVIRON = {
    "LLM_CHEAP_PROVIDER": "groq",
    "LLM_CHEAP_MODEL": "openai/gpt-oss-20b",
    "LLM_CHEAP_ESCALATION_MODEL": "openai/gpt-oss-120b",
}
FIXTURES = fixtures()


class EvalScriptCase(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def run_script(self, argv, environ=None, providers=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = eval_job_records.run(
                ["--fixtures", str(FIXTURE_DIRECTORY), *argv],
                environ=ENVIRON if environ is None else environ,
                project_root=self.root,
                providers=providers,
                run_id="test-run",
            )
        return code, out.getvalue(), err.getvalue()


class DryRunTests(EvalScriptCase):
    def test_dry_run_prints_the_plan_and_cost_and_writes_nothing(self):
        code, out, _ = self.run_script([])
        self.assertEqual(code, 0)
        self.assertIn("Fixtures: 10 (9 labelled, 1 guard).", out)
        self.assertIn("Modes: json_object", out)
        self.assertIn("worst case $", out)
        self.assertIn("Dry run only", out)
        self.assertNotIn("CRITICAL", out)
        self.assertFalse((self.root / "logs").exists())

    def test_dry_run_never_builds_providers_so_no_key_is_needed(self):
        code, out, _ = self.run_script([])
        self.assertEqual(code, 0)
        self.assertIn("GROQ_API_KEY: MISSING", out)

    def test_dry_run_reports_key_presence_without_the_key(self):
        secret = "not-a-real-key-0123456789"
        code, out, err = self.run_script([], environ={**ENVIRON, "GROQ_API_KEY": secret})
        self.assertEqual(code, 0)
        self.assertIn("GROQ_API_KEY: present", out)
        self.assertNotIn(secret, out + err)

    def test_several_modes_multiply_the_estimate(self):
        _, one, _ = self.run_script([])
        _, three, _ = self.run_script(["--modes", "json_object,json_schema,json_schema_strict"])
        self.assertIn("All 1 mode(s)", one)
        self.assertIn("All 3 mode(s)", three)

    def test_unknown_mode_is_rejected(self):
        code, _, err = self.run_script(["--modes", "json_object,banana"])
        self.assertEqual(code, 1)
        self.assertIn("ConfigError", err)

    def test_modes_flag_needs_a_groq_cheap_tier(self):
        environ = {**ENVIRON, "LLM_CHEAP_PROVIDER": "other", "LLM_CHEAP_MODEL": "some-model"}
        code, _, err = self.run_script(["--modes", "json_object"], environ=environ)
        self.assertEqual(code, 1)
        self.assertIn("groq", err)

    def test_environment_json_mode_is_the_default(self):
        _, out, _ = self.run_script([], environ={**ENVIRON, "LLM_GROQ_JSON_MODE": "json_schema_strict"})
        self.assertIn("Modes: json_schema_strict", out)

    def test_missing_fixture_directory_is_a_clean_error(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = eval_job_records.run(
                ["--fixtures", str(self.root / "nope")], environ=ENVIRON, project_root=self.root
            )
        self.assertEqual(code, 1)


class EstimateTests(unittest.TestCase):
    def estimate(self, environ=ENVIRON):
        settings = ToolkitSettings.from_env(environ, Path("/tmp"))
        return eval_job_records.estimate_cost(settings, PriceTable.from_file(), FIXTURES)

    def test_estimate_counts_calls_for_primary_and_escalation_attempts(self):
        estimate = self.estimate()
        # 9 postings reach the model; 2 primary attempts + 1 escalation attempt each.
        self.assertEqual(estimate.max_calls, 9 * 3)
        self.assertGreater(estimate.worst_case_usd, estimate.expected_usd)
        self.assertGreater(estimate.expected_usd, 0)

    def test_worst_case_includes_max_tokens_output_for_every_attempt(self):
        estimate = self.estimate()
        settings = ToolkitSettings.from_env(ENVIRON, Path("/tmp"))
        config = settings.model_for(eval_job_records.ModelTier.CHEAP)
        price = PriceTable.from_file().lookup("groq", "openai/gpt-oss-20b")
        floor = 9 * 2 * config.max_tokens * price.output / 1_000_000
        self.assertGreater(estimate.worst_case_usd, floor)

    def test_unknown_model_gives_no_estimate(self):
        self.assertIsNone(self.estimate({**ENVIRON, "LLM_CHEAP_MODEL": "made-up-model"}))


class LiveRunTests(EvalScriptCase):
    def providers(self, **kwargs):
        provider = FixtureProvider(FIXTURES, **kwargs)
        return provider, {"groq": provider}

    def test_a_perfect_provider_passes_and_writes_a_report_per_mode(self):
        provider, providers = self.providers()
        code, out, _ = self.run_script(
            ["--live", "--modes", "json_object,json_schema_strict"], providers=providers
        )
        self.assertEqual(code, 0, out)
        self.assertIn("CRITICAL", out)
        run_directory = self.root / "logs" / "eval" / "test-run"
        for mode in ("json_object", "json_schema_strict"):
            self.assertTrue((run_directory / mode / "llm-ledger.jsonl").exists(), mode)
            self.assertTrue((run_directory / mode / "llm-cache.json").exists(), mode)
            report = (run_directory / mode / "report.md").read_text(encoding="utf-8")
            self.assertIn("Result: PASS.", report)
            # 9 calls at 900 input and 200 output tokens on gpt-oss-20b: exact cost.
            self.assertIn("Provider calls: 9. Estimated cost: $0.002025.", report)
        self.assertIn("json_object: PASS", out)

    def test_each_mode_has_its_own_cache_so_none_reuses_another_modes_answers(self):
        provider, providers = self.providers()
        self.run_script(["--live", "--modes", "json_object,json_schema"], providers=providers)
        self.assertEqual(len(provider.calls), 18)

    def test_a_wrong_answer_fails_the_run_and_names_the_check(self):
        provider, providers = self.providers(
            overrides={"03_security_engineer_citizens_only": {"work_authorization": "unstated"}}
        )
        code, out, _ = self.run_script(["--live"], providers=providers)
        self.assertEqual(code, 1)
        self.assertIn("json_object: FAIL", out)
        self.assertIn("FAIL missed_restrictions", out)
        report = (self.root / "logs" / "eval" / "test-run" / "json_object" / "report.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Result: FAIL.", report)

    def test_the_guard_fixture_never_reaches_the_provider(self):
        provider, providers = self.providers()
        self.run_script(["--live"], providers=providers)
        self.assertNotIn("08_injection_attempt", provider.calls)
        self.assertEqual(len(provider.calls), 9)

    def test_live_without_a_key_fails_cleanly_before_any_call(self):
        code, out, err = self.run_script(["--live"])
        self.assertEqual(code, 1)
        self.assertIn("GROQ_API_KEY is not set", err)


if __name__ == "__main__":
    unittest.main()
