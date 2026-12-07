import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import llm_test_support  # noqa: F401  (puts the repo root and scripts on sys.path)
import smoke_llm

from job_hunt_llm import LLMResponse, ProviderError

KEYS = {
    "GROQ_API_KEY": "sentinel-groq-secret",
    "ANTHROPIC_API_KEY": "sentinel-anthropic-secret",
}
MODELS = {
    "LLM_CHEAP_MODEL": "cheap-main",
    "LLM_CHEAP_ESCALATION_MODEL": "cheap-big",
    "LLM_STANDARD_MODEL": "std-main",
    "LLM_STANDARD_FALLBACK_MODEL": "std-small",
    "LLM_STRONG_MODEL": "strong-main",
}
JOB = {
    "title": "Senior Backend Engineer",
    "seniority": "senior",
    "remote": True,
    "location": "Canada",
    "must_have_skills": ["Java"],
    "nice_to_have_skills": ["AWS"],
}


class StaticProvider:
    def complete(self, request):
        return LLMResponse(text=json.dumps(JOB), input_tokens=100, output_tokens=50)


class FailingProvider:
    def complete(self, request):
        raise ProviderError("AuthenticationError (status=401)", retryable=False)


class SmokeScriptTests(unittest.TestCase):
    def run_script(self, argv, environ, providers=None):
        out, err = io.StringIO(), io.StringIO()
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = smoke_llm.run(
                    argv, environ=environ, project_root=root, providers=providers
                )
            ledger = root / "logs" / "llm-ledger.jsonl"
            ledger_text = ledger.read_text() if ledger.exists() else ""
        return code, out.getvalue(), err.getvalue(), ledger_text

    def test_dry_run_reports_configuration_without_secrets_or_calls(self) -> None:
        code, out, err, ledger = self.run_script(
            ["--tier", "all"], {**MODELS, **KEYS}
        )

        self.assertEqual(code, 0)
        self.assertIn("GROQ_API_KEY: present", out)
        self.assertIn("ANTHROPIC_API_KEY: present", out)
        self.assertIn("escalation: cheap-big", out)
        self.assertIn("fallback: std-small", out)
        self.assertIn("Dry run only", out)
        self.assertNotIn("sentinel", out + err)
        self.assertEqual(ledger, "")

    def test_dry_run_flags_a_missing_key(self) -> None:
        _, out, _, _ = self.run_script(
            ["--tier", "standard"], {**MODELS, "GROQ_API_KEY": "sentinel-groq-secret"}
        )

        self.assertIn("ANTHROPIC_API_KEY: MISSING", out)

    def test_live_run_uses_the_toolkit_and_writes_a_ledger(self) -> None:
        code, out, err, ledger = self.run_script(
            ["--tier", "cheap", "--live", "--fresh"],
            {**MODELS, **KEYS},
            providers={"groq": StaticProvider()},
        )

        self.assertEqual(code, 0)
        self.assertIn("CRITICAL", out)
        self.assertIn(
            "cheap: OK model=cheap-main role=primary attempts=1 cached=False", out
        )
        self.assertIn("cost=n/a", out)
        self.assertIn('"outcome": "success"', ledger)
        self.assertNotIn("sentinel", out + err + ledger)

    def test_live_run_reports_every_tier_even_when_one_provider_fails(self) -> None:
        code, out, err, ledger = self.run_script(
            ["--tier", "all", "--live", "--fresh"],
            {**MODELS, **KEYS},
            providers={"groq": StaticProvider(), "anthropic": FailingProvider()},
        )

        self.assertEqual(code, 1)
        self.assertIn("cheap: OK model=cheap-main", out)
        self.assertIn(
            "standard: FAILED ProviderError: AuthenticationError (status=401)", out
        )
        self.assertIn(
            "strong: FAILED ProviderError: AuthenticationError (status=401)", out
        )
        self.assertNotIn("sentinel", out + err + ledger)

    def test_configuration_errors_fail_cleanly_without_secrets(self) -> None:
        code, out, err, _ = self.run_script(
            ["--tier", "cheap"], {"GROQ_API_KEY": "sentinel-groq-secret"}
        )

        self.assertEqual(code, 1)
        self.assertIn("ConfigError: model must be configured", err)
        self.assertNotIn("sentinel", out + err)


if __name__ == "__main__":
    unittest.main()
