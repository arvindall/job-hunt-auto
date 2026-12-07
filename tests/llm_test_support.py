"""Shared fakes and fixtures for the toolkit tests (standard library only)."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for _extra in (ROOT, ROOT / "scripts"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from job_hunt_llm import (  # noqa: E402
    FieldSpec,
    JSONContract,
    LLMResponse,
    ModelConfig,
    ModelTier,
    ToolkitSettings,
)

FAKE = "fake"
VALID = '{"title": "Engineer", "seniority": "senior"}'
INVALID = '{"title": 123, "seniority": null}'


class RoutingProvider:
    """Scripted provider with a queue of replies per model id.

    A reply may be raw text, an LLMResponse, or an exception instance to raise.
    """

    def __init__(self, script):
        self.script = {model: list(replies) for model, replies in script.items()}
        self.calls = []
        self.requests = []

    def complete(self, request):
        self.calls.append(request.model)
        self.requests.append(request)
        reply = self.script[request.model].pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, LLMResponse):
            return reply
        return LLMResponse(text=reply, input_tokens=10, output_tokens=5)


def job_contract() -> JSONContract:
    return JSONContract(
        name="job_extract",
        fields={
            "title": FieldSpec("string"),
            "seniority": FieldSpec(
                "string",
                nullable=True,
                allowed_values=("junior", "senior", "staff"),
            ),
        },
    )


def make_settings(
    root: Path,
    *,
    escalation: str | None = None,
    fallback: str | None = None,
    max_validation_attempts: int = 2,
    escalation_attempts: int = 1,
) -> ToolkitSettings:
    config = ModelConfig(
        provider=FAKE,
        model="primary-model",
        max_tokens=512,
        escalation_model=escalation,
        fallback_model=fallback,
    )
    return ToolkitSettings(
        tiers={tier: config for tier in ModelTier},
        cache_path=root / "cache.json",
        ledger_path=root / "ledger.jsonl",
        max_validation_attempts=max_validation_attempts,
        escalation_attempts=escalation_attempts,
    )
