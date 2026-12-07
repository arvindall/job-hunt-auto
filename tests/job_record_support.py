"""Shared fakes for the job-record tests (standard library only, no network or keys)."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from llm_test_support import FAKE, ROOT  # noqa: F401  (importing it puts the repo on sys.path)

from job_hunt_llm import LLMResponse  # noqa: E402
from tailoring.job_record import clean_job_text  # noqa: E402
from tailoring.job_record_eval import JobFixture, load_fixtures  # noqa: E402

FIXTURE_DIRECTORY = ROOT / "tests" / "fixtures" / "jobs"


def fixtures() -> list[JobFixture]:
    return load_fixtures(FIXTURE_DIRECTORY)


class FixtureProvider:
    """Answers each request with the labelled record of the fixture whose text it contains.

    `overrides` maps a fixture name to field replacements, to simulate a wrong answer.
    Token counts are fixed so cost arithmetic in tests is exact.
    """

    INPUT_TOKENS = 900
    OUTPUT_TOKENS = 200

    def __init__(
        self,
        known: Sequence[JobFixture],
        overrides: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self.known = [fixture for fixture in known if fixture.expected is not None]
        self.overrides = overrides or {}
        self.calls: list[str] = []

    def complete(self, request):
        for fixture in self.known:
            if clean_job_text(fixture.text) in request.user_prompt:
                self.calls.append(fixture.name)
                record = {**fixture.expected, **self.overrides.get(fixture.name, {})}
                return LLMResponse(
                    text=json.dumps(record),
                    input_tokens=self.INPUT_TOKENS,
                    output_tokens=self.OUTPUT_TOKENS,
                    stop_reason="stop",
                )
        raise AssertionError("the prompt contains no known fixture")
