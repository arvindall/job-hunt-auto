import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from llm_test_support import (
    FAKE,
    INVALID,
    VALID,
    RoutingProvider,
    job_contract,
    make_settings,
)

from job_hunt_llm import (
    AnthropicProvider,
    ContractViolation,
    LLMResponse,
    LLMToolkit,
    ModelRole,
    ModelTier,
    PriceTable,
    Violation,
)

WRONG_TITLE = '{"title": "Wrong", "seniority": null}'


def reject_wrong_title(data, source):
    if data["title"] == "Wrong":
        return [
            Violation("title_not_in_source", "title 'Wrong' does not appear in the posting")
        ]
    return []


class ValidationFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def toolkit(self, script, **settings_kwargs):
        provider = RoutingProvider(script)
        toolkit = LLMToolkit(
            settings=make_settings(self.root, **settings_kwargs),
            providers={FAKE: provider},
            prices=PriceTable({}),
        )
        return toolkit, provider

    def extract(self, toolkit, text="Backend role details.", **kwargs):
        return toolkit.extract(
            tier=ModelTier.CHEAP,
            task="extract job requirements",
            contract=job_contract(),
            external_text=text,
            **kwargs,
        )

    def ledger_text(self) -> str:
        return (self.root / "ledger.jsonl").read_text()

    def ledger(self):
        return [json.loads(line) for line in self.ledger_text().splitlines()]

    def test_validator_messages_reach_the_next_attempt_but_not_the_ledger(self) -> None:
        toolkit, provider = self.toolkit({"primary-model": [WRONG_TITLE, VALID]})

        result = self.extract(toolkit, validators=[reject_wrong_title])

        self.assertEqual(result.attempts, 2)
        self.assertNotIn("validator_feedback", provider.requests[0].user_prompt)
        second = provider.requests[1].user_prompt
        self.assertIn("<validator_feedback>", second)
        self.assertIn("title 'Wrong' does not appear in the posting", second)
        records = self.ledger()
        self.assertEqual(
            [record["outcome"] for record in records], ["validation_failed", "success"]
        )
        self.assertEqual(records[0]["detail"], "semantic: title_not_in_source")
        self.assertNotIn("does not appear", self.ledger_text())

    def test_contract_problems_are_also_fed_back(self) -> None:
        toolkit, provider = self.toolkit({"primary-model": [INVALID, VALID]})

        self.extract(toolkit)

        self.assertIn(
            "field 'title' violates its contract", provider.requests[1].user_prompt
        )

    def test_feedback_is_bounded_and_single_line(self) -> None:
        calls = {"count": 0}

        def noisy(data, source):
            calls["count"] += 1
            if calls["count"] > 1:
                return []
            return [
                Violation(f"code{i}", f"problem {i}\nsecond line " + "x" * 400)
                for i in range(12)
            ]

        toolkit, provider = self.toolkit({"primary-model": [VALID, VALID]})

        self.extract(toolkit, validators=[noisy])

        prompt = provider.requests[1].user_prompt
        block = prompt.split("<validator_feedback>\n")[1].split("\n</validator_feedback>")[0]
        lines = block.split("\n")
        self.assertEqual(len(lines), 10)
        self.assertTrue(
            all(line.startswith("- problem ") and len(line) <= 302 for line in lines)
        )
        self.assertIn("second line", lines[0])

    def test_a_cached_result_that_fails_a_validator_is_recomputed(self) -> None:
        toolkit, provider = self.toolkit({"primary-model": [WRONG_TITLE, VALID]})
        self.extract(toolkit)

        result = self.extract(toolkit, validators=[reject_wrong_title])

        self.assertFalse(result.cached)
        self.assertEqual(result.data["title"], "Engineer")
        self.assertEqual(provider.calls, ["primary-model", "primary-model"])

    def test_a_broken_validator_is_recorded_then_raised(self) -> None:
        def broken(data, source):
            raise RuntimeError("boom")

        toolkit, _ = self.toolkit({"primary-model": [VALID]})

        with self.assertRaises(RuntimeError):
            self.extract(toolkit, validators=[broken])

        last = self.ledger()[-1]
        self.assertEqual((last["outcome"], last["detail"]), ("validator_error", "RuntimeError"))
        self.assertNotIn("boom", self.ledger_text())

    def test_a_refusal_skips_retries_and_escalates(self) -> None:
        refusal = LLMResponse(text="I can't help with that.", stop_reason="refusal")
        toolkit, provider = self.toolkit(
            {"primary-model": [refusal], "escalation-model": [VALID]},
            escalation="escalation-model",
        )

        result = self.extract(toolkit)

        self.assertEqual(provider.calls, ["primary-model", "escalation-model"])
        self.assertEqual(result.role, ModelRole.ESCALATION)

    def test_a_refusal_without_escalation_raises_a_clear_error(self) -> None:
        refusal = LLMResponse(text="I can't help with that.", stop_reason="refusal")
        toolkit, provider = self.toolkit({"primary-model": [refusal]})

        with self.assertRaises(ContractViolation) as caught:
            self.extract(toolkit)

        self.assertIn("refused", str(caught.exception))
        self.assertEqual(provider.calls, ["primary-model"])

    def test_failure_flags_describe_the_last_model_run(self) -> None:
        truncated = LLMResponse(text='{"title": "En', stop_reason="max_tokens")
        toolkit, _ = self.toolkit(
            {"primary-model": [truncated], "escalation-model": [INVALID]},
            escalation="escalation-model",
        )

        with self.assertRaises(ContractViolation) as caught:
            self.extract(toolkit)

        self.assertIn("retry limit", str(caught.exception))
        self.assertNotIn("truncated", str(caught.exception))

    def test_static_system_reaches_the_provider_and_is_part_of_the_cache_key(self) -> None:
        toolkit, provider = self.toolkit({"primary-model": [VALID, VALID]})

        self.extract(toolkit, static_system="facts A")
        second = self.extract(toolkit, static_system="facts B")

        self.assertEqual(
            [request.static_system for request in provider.requests],
            ["facts A", "facts B"],
        )
        self.assertFalse(second.cached)

    def test_static_system_prefix_is_byte_stable_across_jobs(self) -> None:
        toolkit, provider = self.toolkit({"primary-model": [VALID, VALID]})

        self.extract(toolkit, text="JOB-ONE-MARKER role details", static_system="facts")
        self.extract(toolkit, text="JOB-TWO-MARKER role details", static_system="facts")

        first, second = (
            AnthropicProvider.build_kwargs(request) for request in provider.requests
        )
        self.assertEqual(
            json.dumps(first["system"], sort_keys=True),
            json.dumps(second["system"], sort_keys=True),
        )
        self.assertNotIn("MARKER", json.dumps(first["system"]))
        self.assertEqual(first["system"][-1]["cache_control"], {"type": "ephemeral"})
        self.assertNotEqual(first["messages"], second["messages"])


if __name__ == "__main__":
    unittest.main()
