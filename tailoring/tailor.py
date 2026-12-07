"""Tailor a resume for one job: gate, ask the model, check, escalate once, render.

The flow, one step per function, each failing in one way you can name:

    resume_fit(job, facts, profile)      local scoring; hard constraints become flags
      -> gate()                          weak or ineligible job: TailoringSkipped, ZERO model calls
    build_static_system(facts)           the cached prefix (tailor_prompt.py)
      -> toolkit.extract(STANDARD)       the checker (fact_checker.py) runs on every attempt;
                                         the toolkit retries with the checker's messages
      -> toolkit.extract(STRONG)         only if STANDARD ran out of attempts; it is also shown
                                         the problems STANDARD's last attempt had
      -> render_markdown(...)            headings come from the cited entries (tailor_render.py)
      -> TailoredResume                  Markdown, the model's JSON, and a provenance record
    both tiers rejected: TailoringFailed (check names and counts only, never text)

The toolkit escalates only inside one tier (to that tier's escalation model), so moving from the
STANDARD tier to the STRONG tier is this module's job. Nothing is retried after a provider error:
that propagates, because the toolkit has already applied its fallback rules.

Cost: `estimate_cost` is a dry-run upper bound from `model_prices.json`; `usage_since` reads what
a run actually spent from the toolkit's content-free ledger, with cache writes and reads separate
(a cache write costs 25% more than normal input, a read about 95% less).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from job_hunt_llm import (
    ContractViolation,
    LLMToolkit,
    ModelRole,
    ModelTier,
    PriceTable,
    ToolkitSettings,
    Violation,
)
from job_hunt_llm.prompts import PROMPT_VERSION, grounded_system_prompt

from . import job_record
from .fact_checker import TAILORED_CONTRACT, make_validator
from .job_record import JobRecord
from .profile import CandidateProfile
from .resume_fit import JobContext, ResumeFit, resume_fit
from .tailor_prompt import (
    TASK,
    build_static_system,
    build_user_prompt,
    prefix_sha256,
)
from .tailor_render import Layout, Section, build_layout, render_markdown

SCHEMA = "tailored-resume-v2"
TIERS = (ModelTier.STANDARD, ModelTier.STRONG)


# --- Outcomes ----------------------------------------------------------------------------------


class TailoringSkipped(Exception):
    """The job was not worth a model call. Carries the local fit result; no provider was called."""

    def __init__(self, reason: str, fit: ResumeFit) -> None:
        super().__init__(reason)
        self.reason = reason
        self.fit = fit


@dataclass(frozen=True)
class TierFailure:
    tier: str
    reason: str  # the toolkit's own message, which never contains model output
    codes: tuple[str, ...]  # checker codes from that tier's last rejected attempt


class TailoringFailed(Exception):
    """Neither tier produced output that passed the checker. Names checks, never content."""

    def __init__(self, failures: Sequence[TierFailure], usage: "Usage") -> None:
        parts = [
            f"{failure.tier}: {failure.reason}" + (f" [{', '.join(failure.codes)}]" if failure.codes else "")
            for failure in failures
        ]
        super().__init__("no acceptable output. " + "; ".join(parts))
        self.failures = tuple(failures)
        self.usage = usage


def gate(fit: ResumeFit) -> str | None:
    """Why this job should not be tailored, or None. The reason holds codes and flag names only."""
    if fit.status != "scored":
        return f"insufficient_data ({fit.reason})"
    if not fit.hard_pass:
        failed = ", ".join(flag.name for flag in fit.flags if flag.status == "fail")
        return f"hard_constraint_failed ({failed})"
    return None


# --- Usage from the ledger -----------------------------------------------------------------------


@dataclass(frozen=True)
class Usage:
    calls: int = 0  # requests that reached a provider
    local_cache_hits: int = 0
    input_tokens: int = 0  # uncached input
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float | None = 0.0  # None when any call had no price entry


def ledger_offset(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def usage_since(path: Path, offset: int) -> Usage:
    """Totals for the ledger lines written after `offset` (a run's own calls)."""
    if not path.exists():
        return Usage()
    with path.open("rb") as handle:
        handle.seek(offset)
        text = handle.read().decode("utf-8")
    calls = hits = inputs = outputs = writes = reads = 0
    cost: float | None = 0.0
    for line in text.splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        if entry.get("local_cache_hit"):
            hits += 1
            continue
        calls += 1
        inputs += entry.get("input_tokens") or 0
        outputs += entry.get("output_tokens") or 0
        writes += entry.get("cache_creation_input_tokens") or 0
        reads += entry.get("cache_read_input_tokens") or 0
        price = entry.get("estimated_cost_usd")
        cost = None if (cost is None or price is None) else cost + price
    return Usage(calls, hits, inputs, outputs, writes, reads, None if cost is None else round(cost, 8))


# --- Result --------------------------------------------------------------------------------------


def _records(sections: Sequence[Section]) -> list[dict[str, Any]]:
    return [
        {
            "entry": section.entry.id,
            "bullets": [{"text": bullet.text, "cited_fact_ids": list(bullet.fact_ids)} for bullet in section.bullets],
        }
        for section in sections
    ]


@dataclass(frozen=True)
class TailoredResume:
    output: dict[str, Any]  # what the model returned, after it passed the checker
    markdown: str
    layout: Layout
    fit: ResumeFit
    prefix_sha256: str
    prefix_characters: int
    model: str
    tier: ModelTier
    attempts: int
    escalated: bool  # the STRONG tier was needed
    earlier_codes: tuple[str, ...]  # what the STANDARD tier's last rejected attempt tripped
    forced: bool
    usage: Usage
    fact_sources: Mapping[str, str] = field(default_factory=dict)  # source file -> sha256

    def provenance(self) -> dict[str, Any]:
        """The paper trail: input boundary (sources, prefix), model boundary (its JSON), verdict."""
        return {
            "schema": SCHEMA,
            "prompt_version": PROMPT_VERSION,
            "forced": self.forced,
            "tier": self.tier.value,
            "model": self.model,
            "attempts": self.attempts,
            "escalated": self.escalated,
            "earlier_check_codes": list(self.earlier_codes),
            "prefix": {"sha256": self.prefix_sha256, "characters": self.prefix_characters},
            "fact_sources": dict(self.fact_sources),
            "fit": self.fit.to_dict(),
            "usage": {
                "calls": self.usage.calls,
                "local_cache_hits": self.usage.local_cache_hits,
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "cache_write_tokens": self.usage.cache_write_tokens,
                "cache_read_tokens": self.usage.cache_read_tokens,
                "cost_usd": self.usage.cost_usd,
            },
            "model_output": self.output,
            "placed": {
                "jobs": _records(self.layout.jobs),
                "projects": _records(self.layout.projects),
                "jobs_without_bullets": list(self.layout.omitted_jobs),
            },
        }


# --- The run -------------------------------------------------------------------------------------


class _Recorder:
    """Wraps the checker so the caller can see what it found on the most recent attempt."""

    def __init__(self, validator: Callable[[dict[str, Any], str], Sequence[Violation]]) -> None:
        self._validator = validator
        self.latest: list[Violation] = []

    def __call__(self, data: dict[str, Any], source_text: str) -> Sequence[Violation]:
        self.latest = list(self._validator(data, source_text))
        return self.latest

    def codes(self) -> tuple[str, ...]:
        return tuple(sorted({violation.code for violation in self.latest}))

    def messages(self) -> list[str]:
        return [violation.message for violation in self.latest]


LIST_FIELDS = ("skills_must", "skills_nice", "stack", "requirements")


def _fields(job: JobRecord | Mapping[str, Any]) -> dict[str, Any]:
    """The record as a dict. A hand-written record with a bare string in a list field is refused:
    scoring would read it one character at a time and report nonsense."""
    data = job.to_dict() if isinstance(job, JobRecord) else dict(job)
    for name in LIST_FIELDS:
        if not isinstance(data.get(name) or [], (list, tuple)):
            raise ValueError(f"job field {name!r} must be a list of strings")
    return data


def tailor_resume(
    toolkit: LLMToolkit,
    source: Any,
    profile: CandidateProfile,
    job: JobRecord | Mapping[str, Any],
    context: JobContext = JobContext(),
    *,
    header_lines: Sequence[str] = (),
    force: bool = False,
    principal: str = "local",
    tiers: Sequence[ModelTier] = TIERS,
) -> TailoredResume:
    """Tailor for one job. `source` is a FactStore (or anything with facts, entries, sources).

    `tiers` is the order to try: the default is STANDARD then STRONG. Pass one tier to measure a
    configuration alone, so a stronger tier cannot quietly rescue a weaker one.
    """
    tiers = tuple(tiers)
    if not tiers or any(tier not in TIERS for tier in tiers) or len(set(tiers)) != len(tiers):
        raise ValueError("tiers must be a non-empty selection of STANDARD and STRONG, each at most once")
    fields = _fields(job)
    fit = resume_fit(job, source.facts, profile, context)
    reason = gate(fit)
    if reason is not None and not force:
        raise TailoringSkipped(reason, fit)

    prefix = build_static_system(source)
    validator = make_validator(
        source,
        job_skills=[*fields.get("skills_must", ()), *fields.get("skills_nice", ()), *fields.get("stack", ())],
        allowed_names=[context.company] if context.company else [],
    )
    ledger = toolkit.settings.ledger_path
    start = ledger_offset(ledger)

    failures: list[TierFailure] = []
    earlier: list[str] = []
    for tier in tiers:
        recorder = _Recorder(validator)
        try:
            result = toolkit.extract(
                tier=tier,
                task=TASK,
                contract=TAILORED_CONTRACT,
                external_text=build_user_prompt(fields, fit, earlier_problems=earlier),
                principal=principal,
                static_system=prefix,
                validators=[recorder],
            )
        except ContractViolation as error:
            failures.append(TierFailure(tier.value, str(error), recorder.codes()))
            earlier = recorder.messages() or earlier  # no new problems (e.g. truncation): keep the old ones
            continue
        return TailoredResume(
            output=result.data,
            markdown=render_markdown(result.data, source, header_lines=header_lines),
            layout=build_layout(result.data, source),
            fit=fit,
            prefix_sha256=prefix_sha256(prefix),
            prefix_characters=len(prefix),
            model=result.model,
            tier=tier,
            attempts=result.attempts,
            escalated=bool(failures),
            earlier_codes=failures[0].codes if failures else (),
            forced=reason is not None,
            usage=usage_since(ledger, start),
            fact_sources={name: info["sha256"] for name, info in getattr(source, "sources", {}).items()},
        )
    raise TailoringFailed(failures, usage_since(ledger, start))


# --- Dry-run cost estimates ----------------------------------------------------------------------

CHARS_PER_TOKEN = 3  # deliberately low, so token counts (and cost) err high
FEEDBACK_CHARACTERS = 3_000  # ten checker messages of 300 characters, shown on a retry
EXPECTED_TAILORING_OUTPUT_TOKENS = 4_000  # an assumption: about 1.5K tokens of JSON plus some reasoning
EXPECTED_EXTRACTION_OUTPUT_TOKENS = 600


def _tokens(characters: int) -> int:
    return characters // CHARS_PER_TOKEN + 1


def _legs(settings: ToolkitSettings, tier: ModelTier) -> list[tuple[Any, int]]:
    """Every model the toolkit may call for a tier, with the attempts it may make.

    The fallback model replaces the primary's calls rather than adding to them, but it is listed
    in full anyway, so the estimate can only be too high.
    """
    config = settings.model_for(tier)
    legs = [(config, settings.max_validation_attempts)]
    for role, attempts in (
        (ModelRole.ESCALATION, settings.escalation_attempts),
        (ModelRole.FALLBACK, settings.max_validation_attempts),
    ):
        routed = config.for_role(role)
        if routed is not None:
            legs.append((routed, attempts))
    return legs


@dataclass(frozen=True)
class TailoringCost:
    prefix_tokens: int
    max_calls: int
    expected_cold_usd: float  # first run: the prefix is written to the cache
    expected_warm_usd: float  # a later run within the cache lifetime: the prefix is read
    worst_case_usd: float


def estimate_cost(
    settings: ToolkitSettings,
    prices: PriceTable,
    *,
    prefix_characters: int,
    job_prompt_characters: int,
    tiers: Sequence[ModelTier] = TIERS,
) -> TailoringCost | None:
    """Upper bound for tailoring one job, or None when a configured model has no price.

    Worst case: every attempt on every model of the given tiers pays the prefix at the dearer of
    the normal input and cache-write rates, plus feedback, and emits max_tokens. Expected: one
    attempt on the first tier that emits EXPECTED_TAILORING_OUTPUT_TOKENS.
    """
    cached = _tokens(len(grounded_system_prompt(TASK)) + prefix_characters)
    fresh = _tokens(len(TAILORED_CONTRACT.prompt_rules()) + job_prompt_characters)
    feedback = _tokens(FEEDBACK_CHARACTERS)
    worst = 0.0
    calls = 0
    for tier in tiers:
        for config, attempts in _legs(settings, tier):
            price = prices.lookup(config.provider, config.model)
            if price is None:
                return None
            prefix_rate = max(price.input, price.cache_write or 0.0)
            worst += attempts * (
                cached * prefix_rate + (fresh + feedback) * price.input + config.max_tokens * price.output
            )
            calls += attempts

    primary = settings.model_for(tiers[0])
    price = prices.lookup(primary.provider, primary.model)
    assert price is not None  # the loop above returned None otherwise
    output = min(EXPECTED_TAILORING_OUTPUT_TOKENS, primary.max_tokens) * price.output  # never above the ceiling
    cold = cached * (price.cache_write if price.cache_write is not None else price.input) + fresh * price.input + output
    warm = cached * (price.cache_read if price.cache_read is not None else price.input) + fresh * price.input + output
    return TailoringCost(cached, calls, cold / 1e6, warm / 1e6, worst / 1e6)


@dataclass(frozen=True)
class ExtractionCost:
    max_calls: int
    expected_usd: float
    worst_case_usd: float


def estimate_extraction_cost(
    settings: ToolkitSettings, prices: PriceTable, *, posting_characters: int
) -> ExtractionCost | None:
    """Upper bound for turning one posting into a job record on the cheap tier."""
    fixed = len(grounded_system_prompt(job_record.TASK)) + len(job_record.JOB_RECORD_CONTRACT.prompt_rules())
    tokens = _tokens(fixed + posting_characters + FEEDBACK_CHARACTERS // 2)
    worst = expected = 0.0
    calls = 0
    for index, (config, attempts) in enumerate(_legs(settings, ModelTier.CHEAP)):
        price = prices.lookup(config.provider, config.model)
        if price is None:
            return None
        worst += attempts * (tokens * price.input + config.max_tokens * price.output)
        calls += attempts
        if index == 0:
            expected = tokens * price.input + EXPECTED_EXTRACTION_OUTPUT_TOKENS * price.output
    return ExtractionCost(calls, expected / 1e6, worst / 1e6)
