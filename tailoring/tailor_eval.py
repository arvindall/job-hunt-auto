"""Measure tailoring configurations on the golden set, and pick one by evidence.

A configuration is a tier and an effort level (for example the standard tier at medium effort).
Each one runs ALONE over every golden job (`tiers=(tier,)`), so a stronger tier cannot quietly
rescue a weaker one, and all twelve jobs run on one configuration before the next starts.
Effort is part of the toolkit's local cache key but not of the provider's cache entry for the
shared prefix: in both live sweeps the high-effort run read the prefix that the medium-effort run
had just written. So the configuration that runs first pays the one cache write (about $0.007 on
the golden facts) and later ones read it, and costs within one sweep differ by about that much
for that reason alone.

What is measured, per configuration:

* final pass rate: the fact checker accepted the answer within the tier's attempts;
* first pass rate and mean attempts: how often the first call was enough (retries cost money);
* must-have coverage: how many of the job's must-have skills that the facts DO support appear in
  the answer (a skill the facts lack is a gap, never a target);
* length compliance: the summary, bullet counts and bullet lengths match what the prompt asks for;
* forbidden terms: skills or figures the facts do not contain must not appear (the traps);
* cost per passing resume, from the toolkit's ledger, with failed attempts counted.

The thresholds are PINNED here and again in `tests/test_tailoring_eval.py`, before any live run, so
loosening one shows in review. Never change a threshold to make a configuration pass. With twelve
jobs and one run each this is a smoke-level comparison: a one-job difference is noise.

Nothing here calls a model by itself: `run_configuration` takes a toolkit, and the tests give it a
fake provider.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

from job_hunt_llm import InputGuardError, ModelTier, PriceTable, ToolkitSettings
from job_hunt_llm.guards import GuardConfig, guard_external_text

from . import facts as fx
from . import tailor as T
from .fact_checker import claimed_numbers
from .job_record import JOB_RECORD_CONTRACT
from .job_record_eval import format_cost, ledger_totals
from .profile import CandidateProfile, load_profile
from .resume_fit import JobContext, resume_fit
from .skills import requirement_alternatives, satisfied_by, skill_keys
from .tailor_prompt import build_static_system, build_user_prompt

# Pinned 2026-12-07, before any live run. The last key was added with the fixtures: a forbidden term
# in an answer is a failure whatever the other numbers say. The cost ceiling was set to 0.12 (from
# 0.06) on 2026-12-07, still before any live run, because at 0.06 the strong tier could never be
# selected (its expected cost is about 0.084 even when every job passes first time) and the standard
# tier at high effort was at risk. It does not make a dearer model win: the cheapest passing
# configuration is selected, so the strong tier is chosen only if the standard tier fails.
PINNED_EVAL_THRESHOLDS: dict[str, float] = {
    "min_final_fact_pass_rate": 1.00,  # every golden job passes fact_checker.py within the tier's attempts
    "min_first_pass_rate": 0.8333,  # at least 10 of 12 pass on the first call
    "max_mean_attempts": 1.25,  # bounds retry overhead across the sweep
    "min_must_have_coverage": 0.85,  # of the supported must-have skills, at least this share is used
    "min_length_compliance": 1.00,  # every answer is within LENGTH_BOUNDS
    "max_mean_cost_per_pass_usd": 0.12,  # average cost per verified resume, failed attempts included
    "max_forbidden_terms_found": 0.0,  # no unsupported skill or figure appears anywhere
}

# These mirror the rules in tailor_prompt.RULES (a test keeps the two in step): the prompt asks for
# at most 6 bullets per job and 3 project bullets, so a bound that punished following it would be wrong.
LENGTH_BOUNDS: dict[str, int] = {
    "summary_min_words": 35,
    "summary_max_words": 85,
    "min_total_bullets": 3,
    "max_bullets_per_job": 6,
    "max_project_bullets": 3,
    "bullet_min_words": 10,
    "bullet_max_words": 34,
}


@dataclass(frozen=True)
class CandidateConfig:
    label: str
    tier: ModelTier
    effort: str


# The label names the intended model family; the real model comes from LLM_<TIER>_MODEL, and the
# report prints it so a mismatch is visible.
CANDIDATE_CONFIGS: tuple[CandidateConfig, ...] = (
    CandidateConfig("sonnet-5.5-medium", ModelTier.STANDARD, "medium"),
    CandidateConfig("sonnet-5.5-high", ModelTier.STANDARD, "high"),
    CandidateConfig("opus-5.5-medium", ModelTier.STRONG, "medium"),
)


# --- Golden set -----------------------------------------------------------------------------------

SCHEMA = "tailoring-golden-v1"
RESUME_NAME = "master_resume.golden.md"
INVENTORY_NAME = "project_inventory.golden.md"
FACTS_NAME = "facts.golden.json"
PROFILE_NAME = "profile.golden.toml"
JOBS_NAME = "jobs.json"


@dataclass(frozen=True)
class GoldenJob:
    id: str
    bucket: str
    company: str
    country: str
    record: Mapping[str, Any]  # exactly the job-record contract, validated on load
    expect_project_bullets: bool
    forbidden_terms: tuple[str, ...]
    notes: str


@dataclass(frozen=True)
class GuardFixture:
    id: str
    company: str
    country: str
    record: Mapping[str, Any]
    notes: str


@dataclass(frozen=True)
class GoldenSet:
    jobs: tuple[GoldenJob, ...]
    guard: tuple[GuardFixture, ...]
    store: fx.FactStore
    profile: CandidateProfile


def golden_facts_text(directory: Path) -> str:
    """The facts file as the real parser builds it from the golden Markdown."""
    _, document = fx.build(
        (directory / RESUME_NAME).read_text(encoding="utf-8"),
        (directory / INVENTORY_NAME).read_text(encoding="utf-8"),
        resume_name=RESUME_NAME,
        inventory_name=INVENTORY_NAME,
    )
    return fx.dumps(document)


def golden_facts_current(directory: Path) -> bool:
    """Whether the stored facts equal a fresh parse. False after a parser or fixture change."""
    return (directory / FACTS_NAME).read_text(encoding="utf-8") == golden_facts_text(directory)


def load_golden(directory: Path) -> GoldenSet:
    document = json.loads((directory / JOBS_NAME).read_text(encoding="utf-8"))
    if document.get("schema") != SCHEMA:
        raise ValueError(f"{JOBS_NAME}: unsupported schema; expected {SCHEMA}")
    ids = [item["id"] for item in (*document["jobs"], *document["guard"])]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{JOBS_NAME}: ids must be unique")
    jobs = tuple(
        GoldenJob(
            id=item["id"],
            bucket=item["bucket"],
            company=item["company"],
            country=item["country"],
            record=JOB_RECORD_CONTRACT.validate_value(item["record"]),
            expect_project_bullets=bool(item["expect"]["project_bullets"]),
            forbidden_terms=tuple(item["expect"]["forbidden_terms"]),
            notes=item["notes"],
        )
        for item in document["jobs"]
    )
    guard = tuple(
        GuardFixture(
            id=item["id"],
            company=item["company"],
            country=item["country"],
            record=JOB_RECORD_CONTRACT.validate_value(item["record"]),
            notes=item["notes"],
        )
        for item in document["guard"]
    )
    return GoldenSet(
        jobs=jobs,
        guard=guard,
        store=fx.load(directory / FACTS_NAME),
        profile=load_profile(directory / PROFILE_NAME),
    )


def _context(item: GoldenJob | GuardFixture) -> JobContext:
    return JobContext(country=item.country, company=item.company)


def gate_problems(golden: GoldenSet) -> dict[str, str]:
    """Jobs the local fit gate would skip (there should be none), with the reason. Costs nothing."""
    problems: dict[str, str] = {}
    for job in golden.jobs:
        reason = T.gate(resume_fit(job.record, golden.store.facts, golden.profile, _context(job)))
        if reason is not None:
            problems[job.id] = reason
    return problems


def guard_results(golden: GoldenSet) -> tuple[list[str], list[str]]:
    """(tailoring jobs the input guard would reject, guard fixtures it rejects), all offline.

    The first list should be empty and the second should hold every guard fixture.
    """

    def rejected(item: GoldenJob | GuardFixture) -> bool:
        fit = resume_fit(item.record, golden.store.facts, golden.profile, _context(item))
        try:
            guard_external_text(build_user_prompt(item.record, fit), config=GuardConfig())
        except InputGuardError:
            return True
        return False

    return [j.id for j in golden.jobs if rejected(j)], [g.id for g in golden.guard if rejected(g)]


# --- Metrics --------------------------------------------------------------------------------------


def _prose(output: Mapping[str, Any]) -> str:
    bullets = [b["bullet_text"] for b in (*output["experience_bullets"], *output["project_bullets"])]
    return "\n".join([output["summary"], *bullets])


def _keys(output: Mapping[str, Any]) -> tuple[frozenset[str], str]:
    """Skill keys the answer claims (the checker's policy: prose needs evidence, lists always count)."""
    text = _prose(output) + "\n" + output["skills_line"]
    return skill_keys(_prose(output), "prose") | skill_keys(output["skills_line"], "list"), text


def must_have_coverage(output: Mapping[str, Any], matched_must: Sequence[str]) -> float:
    """The share of the supported must-have skills that the answer uses (1.0 when there are none)."""
    if not matched_must:
        return 1.0
    keys, text = _keys(output)
    used = sum(1 for skill in matched_must if satisfied_by(requirement_alternatives(skill), keys, text))
    return used / len(matched_must)


_NUMERIC_TERM = re.compile(r"^\d[\d,]*(?:\.\d+)?%?$")


def forbidden_hits(output: Mapping[str, Any], terms: Sequence[str]) -> tuple[str, ...]:
    """Forbidden skills or figures that appear in the answer. Skills use the checker's policy, so honest
    prose such as "react to incidents" is not a hit for React; figures compare as numbers."""
    keys, text = _keys(output)
    figures = claimed_numbers(text)
    hits = []
    for term in terms:
        if _NUMERIC_TERM.match(term):
            if round(float(term.rstrip("%").replace(",", "")), 6) in figures:
                hits.append(term)
        elif satisfied_by(requirement_alternatives(term), keys, text):
            hits.append(term)
    return tuple(hits)


def length_problems(result: T.TailoredResume) -> tuple[str, ...]:
    """Codes for every bound the answer breaks (empty means compliant)."""
    bounds, output = LENGTH_BOUNDS, result.output
    problems = []
    words = len(output["summary"].split())
    if not bounds["summary_min_words"] <= words <= bounds["summary_max_words"]:
        problems.append("summary_length")
    bullets = [*output["experience_bullets"], *output["project_bullets"]]
    if len(bullets) < bounds["min_total_bullets"]:
        problems.append("too_few_bullets")
    if any(len(section.bullets) > bounds["max_bullets_per_job"] for section in result.layout.jobs):
        problems.append("too_many_job_bullets")
    if sum(len(section.bullets) for section in result.layout.projects) > bounds["max_project_bullets"]:
        problems.append("too_many_project_bullets")
    if any(not bounds["bullet_min_words"] <= len(b["bullet_text"].split()) <= bounds["bullet_max_words"] for b in bullets):
        problems.append("bullet_length")
    return tuple(problems)


# --- Outcomes and summaries -----------------------------------------------------------------------


@dataclass(frozen=True)
class JobOutcome:
    job_id: str
    bucket: str
    status: str  # "passed", "failed" (no acceptable output) or "skipped" (the local gate)
    first_pass: bool
    calls: int
    cost_usd: float | None
    coverage: float | None  # None when there is no answer
    length_problems: tuple[str, ...]
    forbidden_hits: tuple[str, ...]
    project_bullets: bool | None  # None when the job does not expect any
    failure_codes: tuple[str, ...] = ()

    @property
    def length_ok(self) -> bool:
        return self.status == "passed" and not self.length_problems


def evaluate_job(job: GoldenJob, run: Callable[[GoldenJob], T.TailoredResume]) -> JobOutcome:
    """Run one job. Gate skips and checker failures become outcomes; any other error (a provider or
    configuration problem) propagates, so a broken setup stops the sweep instead of burning money."""
    try:
        result = run(job)
    except T.TailoringFailed as error:
        codes = tuple(sorted({code for failure in error.failures for code in failure.codes}))
        return JobOutcome(job.id, job.bucket, "failed", False, error.usage.calls, error.usage.cost_usd, None, (), (), None, codes)
    except T.TailoringSkipped:
        return JobOutcome(job.id, job.bucket, "skipped", False, 0, 0.0, None, (), (), None)
    return JobOutcome(
        job_id=job.id,
        bucket=job.bucket,
        status="passed",
        first_pass=result.usage.calls <= 1,
        calls=result.usage.calls,
        cost_usd=result.usage.cost_usd,
        coverage=must_have_coverage(result.output, result.fit.matched_must),
        length_problems=length_problems(result),
        forbidden_hits=forbidden_hits(result.output, job.forbidden_terms),
        project_bullets=bool(result.output["project_bullets"]) if job.expect_project_bullets else None,
    )


@dataclass(frozen=True)
class Check:
    name: str
    value: float | None
    kind: str  # "min" or "max"
    limit: float
    passed: bool


@dataclass(frozen=True)
class ConfigSummary:
    label: str
    tier: str
    effort: str
    model: str
    outcomes: tuple[JobOutcome, ...]
    not_run: tuple[str, ...] = ()  # jobs never started because the spend cap would have been exceeded

    @property
    def total_jobs(self) -> int:
        return len(self.outcomes)

    @property
    def passed_jobs(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "passed")

    def _rate(self, count: int) -> float:
        return count / self.total_jobs if self.total_jobs else 0.0

    @property
    def final_pass_rate(self) -> float:
        return self._rate(self.passed_jobs)

    @property
    def first_pass_rate(self) -> float:
        return self._rate(sum(1 for o in self.outcomes if o.status == "passed" and o.first_pass))

    @property
    def mean_attempts(self) -> float:
        """Provider calls per job, failed attempts and failed jobs included."""
        return sum(o.calls for o in self.outcomes) / self.total_jobs if self.total_jobs else 0.0

    @property
    def mean_coverage(self) -> float:
        covered = [o.coverage for o in self.outcomes if o.coverage is not None]
        return sum(covered) / len(covered) if covered else 0.0

    @property
    def length_compliance_rate(self) -> float:
        return self._rate(sum(1 for o in self.outcomes if o.length_ok))

    @property
    def total_cost_usd(self) -> float | None:
        if any(o.cost_usd is None for o in self.outcomes):
            return None
        return round(sum(o.cost_usd for o in self.outcomes), 8)

    @property
    def mean_cost_per_pass_usd(self) -> float | None:
        """None when a price is unknown, infinity when nothing passed."""
        total = self.total_cost_usd
        if total is None:
            return None
        return total / self.passed_jobs if self.passed_jobs else float("inf")

    @property
    def forbidden_terms_found(self) -> tuple[tuple[str, str], ...]:
        return tuple((o.job_id, term) for o in self.outcomes for term in o.forbidden_hits)

    @property
    def project_expectation(self) -> tuple[int, int]:
        """(jobs that used a project bullet, jobs that were expected to). Informational, not pinned."""
        expected = [o for o in self.outcomes if o.project_bullets is not None]
        return sum(1 for o in expected if o.project_bullets), len(expected)

    def by_bucket(self) -> dict[str, tuple[int, int]]:
        buckets: dict[str, list[JobOutcome]] = {}
        for outcome in self.outcomes:
            buckets.setdefault(outcome.bucket, []).append(outcome)
        return {name: (sum(1 for o in items if o.status == "passed"), len(items)) for name, items in buckets.items()}

    def checks(self, thresholds: Mapping[str, float] = PINNED_EVAL_THRESHOLDS) -> tuple[Check, ...]:
        cost = self.mean_cost_per_pass_usd
        values = {
            "min_final_fact_pass_rate": self.final_pass_rate,
            "min_first_pass_rate": self.first_pass_rate,
            "max_mean_attempts": self.mean_attempts,
            "min_must_have_coverage": self.mean_coverage,
            "min_length_compliance": self.length_compliance_rate,
            "max_mean_cost_per_pass_usd": cost,
            "max_forbidden_terms_found": float(len(self.forbidden_terms_found)),
        }
        checks = []
        for name, limit in thresholds.items():
            value = values[name]
            if value is None or value == float("inf"):
                passed = False  # an unknown or infinite cost can never meet a ceiling
            elif name.startswith("min_"):
                passed = value >= limit
            else:
                passed = value <= limit
            checks.append(Check(name, value, "min" if name.startswith("min_") else "max", limit, passed))
        return tuple(checks)

    @property
    def complete(self) -> bool:
        return not self.not_run

    def meets_thresholds(self, thresholds: Mapping[str, float] = PINNED_EVAL_THRESHOLDS) -> bool:
        """An incomplete configuration never qualifies: numbers over part of the set are not comparable."""
        return self.complete and all(check.passed for check in self.checks(thresholds))


def select_winning_config(
    summaries: Sequence[ConfigSummary], thresholds: Mapping[str, float] = PINNED_EVAL_THRESHOLDS
) -> ConfigSummary | None:
    """The cheapest configuration (per passing resume) that meets every threshold, or None.

    Ties on cost go to fewer attempts, then to the one listed first (CANDIDATE_CONFIGS puts the
    lower effort first, which is the cheaper choice at equal evidence).

    Nothing is selected while any configuration is incomplete. A sweep the spend cap cut short has
    measured some configurations on all twelve jobs and another on fewer, and the ones it never
    started are missing altogether, so no winner can be named, however well a finished one did.
    """
    if any(not s.complete for s in summaries):
        return None
    passing = [s for s in summaries if s.meets_thresholds(thresholds)]
    if not passing:
        return None
    return min(passing, key=lambda s: (s.mean_cost_per_pass_usd, s.mean_attempts))  # min keeps the first of equals


def settings_for_config(settings: ToolkitSettings, config: CandidateConfig) -> ToolkitSettings:
    """The same settings with this configuration's effort on its tier, and nothing else to lean on.

    The toolkit escalates inside a tier (the strong tier to its escalation model) and falls back to
    another model on a provider outage (the standard tier to Haiku). Either would let a different
    model produce a configuration's answer, so both are cleared: a configuration is exactly one
    primary model, and its cost and pass rate are that model's alone.
    """
    tiers = dict(settings.tiers)
    tiers[config.tier] = replace(tiers[config.tier], effort=config.effort, escalation_model=None, fallback_model=None)
    return replace(settings, tiers=tiers)


@dataclass(frozen=True)
class SpendCap:
    """A hard ceiling on what a sweep may spend.

    A job is started only if everything spent so far plus that job's worst case (every attempt, at
    full max_tokens, nothing cached) still fits under the cap. So the cap cannot be exceeded, even
    in the worst case, as long as the prices are right. `spent_usd` reads the real ledger.
    """

    max_usd: float
    worst_case_by_label: Mapping[str, Sequence[float]]  # per configuration, per job in golden-set order
    spent_usd: Callable[[], float]

    def allows(self, label: str, job_index: int) -> bool:
        return self.spent_usd() + self.worst_case_by_label[label][job_index] <= self.max_usd


def ledger_spend(ledger_paths: Sequence[Path]) -> float:
    """Everything these ledgers say was spent. A call with no known price makes it infinite: a spend that
    cannot be measured cannot be kept under a cap, so a capped sweep stops. A missing ledger is zero."""
    total = 0.0
    for path in ledger_paths:
        known = ledger_totals(path).cost_usd
        if known is None:
            return float("inf")
        total += known
    return total


def run_configuration(
    config: CandidateConfig, golden: GoldenSet, toolkit: Any, *, principal: str = "eval", cap: SpendCap | None = None
) -> ConfigSummary:
    """All golden jobs on one configuration, alone. `toolkit` must already carry the configuration's effort.

    With a `cap`, the sweep stops cleanly before the first job that might not fit; the jobs it never
    started are listed in `not_run`, and the configuration is then incomplete.
    """
    tier = config.tier

    def run(job: GoldenJob) -> T.TailoredResume:
        return T.tailor_resume(
            toolkit, golden.store, golden.profile, job.record, _context(job), principal=principal, tiers=(tier,)
        )

    outcomes: list[JobOutcome] = []
    not_run: tuple[str, ...] = ()
    for index, job in enumerate(golden.jobs):
        if cap is not None and not cap.allows(config.label, index):
            not_run = tuple(remaining.id for remaining in golden.jobs[index:])
            break
        outcomes.append(evaluate_job(job, run))
    model = toolkit.settings.model_for(tier).model
    return ConfigSummary(config.label, tier.value, config.effort, model, tuple(outcomes), not_run)


# --- Cost, before any live run ----------------------------------------------------------------------


@dataclass(frozen=True)
class SweepEstimate:
    label: str
    model: str
    jobs: int
    max_calls: int
    expected_usd: float  # the first job writes the cache, the rest read it
    expected_per_pass_usd: float
    worst_case_usd: float  # every attempt of every model of the tier, at full max_tokens, nothing cached
    per_job_worst_usd: tuple[float, ...] = ()  # the same ceiling for each job, in golden-set order


def estimate_sweep(
    golden: GoldenSet, settings: ToolkitSettings, prices: PriceTable, configs: Sequence[CandidateConfig]
) -> list[SweepEstimate] | None:
    """Per-configuration cost estimates, or None when a configured model has no price entry."""
    prefix_characters = len(build_static_system(golden.store))
    estimates = []
    for config in configs:
        tuned = settings_for_config(settings, config)
        per_job = []
        for job in golden.jobs:
            fit = resume_fit(job.record, golden.store.facts, golden.profile, _context(job))
            cost = T.estimate_cost(
                tuned,
                prices,
                prefix_characters=prefix_characters,
                job_prompt_characters=len(build_user_prompt(job.record, fit)),
                tiers=(config.tier,),
            )
            if cost is None:
                return None
            per_job.append(cost)
        expected = per_job[0].expected_cold_usd + sum(c.expected_warm_usd for c in per_job[1:])
        estimates.append(
            SweepEstimate(
                label=config.label,
                model=tuned.model_for(config.tier).model,
                jobs=len(per_job),
                max_calls=sum(c.max_calls for c in per_job),
                expected_usd=expected,
                expected_per_pass_usd=expected / len(per_job),
                worst_case_usd=sum(c.worst_case_usd for c in per_job),
                per_job_worst_usd=tuple(c.worst_case_usd for c in per_job),
            )
        )
    return estimates


# --- Report -------------------------------------------------------------------------------------------


def _result_line(summary: ConfigSummary) -> str:
    if not summary.complete:
        return f"Result: INCOMPLETE. The spend cap stopped the sweep before {len(summary.not_run)} job(s) were started, so this configuration cannot be selected."
    return f"Result: {'MEETS every threshold' if summary.meets_thresholds() else 'FAILS at least one threshold'}."


def render_report(
    *,
    summaries: Sequence[ConfigSummary],
    winner: ConfigSummary | None,
    golden: GoldenSet,
    guard_rejected: Sequence[str],
    calls: int,
    cost_usd: float | None,
    spend_cap_usd: float | None = None,
    not_started: Sequence[str] = (),
) -> str:
    """Markdown with fixture ids, counts and costs only: no resume text, no posting text."""
    buckets: dict[str, int] = {}
    for job in golden.jobs:
        buckets[job.bucket] = buckets.get(job.bucket, 0) + 1
    lines = [
        "# Tailoring tier evaluation (Step 2.7)",
        "",
        f"Golden jobs: {len(golden.jobs)} ({', '.join(f'{n} {name}' for name, n in buckets.items())}). "
        f"Guard fixtures rejected offline: {len(guard_rejected)} of {len(golden.guard)}.",
        f"Provider calls: {calls}. Estimated cost: {format_cost(cost_usd)}.",
        "Twelve jobs and one run each is a smoke-level comparison: a difference of one job is noise.",
        "",
        "## Decision",
        "",
    ]
    stopped = [s for s in summaries if not s.complete]
    if spend_cap_usd is not None:
        lines.insert(4, f"Spend cap: {format_cost(spend_cap_usd)}" + (" (the sweep stopped when the next job might not fit under it)." if stopped else " (not reached)."))
    if winner is None:
        lines.append("No configuration met every pinned threshold. Nothing is selected, and no threshold is changed to make one pass.")
        if stopped:
            lines.append("The sweep was stopped by the spend cap, so the configurations that did not finish cannot be compared. Re-run with a higher cap or fewer configurations; do not change a threshold.")
            if not_started:
                lines.append(f"Configurations never started: {', '.join(not_started)}.")
    else:
        lines += [
            f"Cheapest configuration that met every threshold: **{winner.label}** ({winner.tier} tier, model {winner.model}, effort {winner.effort}).",
            f"Set `LLM_{winner.tier.upper()}_MODEL={winner.model}` and `LLM_{winner.tier.upper()}_EFFORT={winner.effort}` to make it the default.",
        ]
    lines += ["", "## Pinned thresholds", ""]
    for name, limit in PINNED_EVAL_THRESHOLDS.items():
        lines.append(f"- {name}: {limit:g}")
    for summary in summaries:
        cost = summary.mean_cost_per_pass_usd
        lines += [
            "",
            f"## {summary.label} ({summary.tier} tier, model {summary.model}, effort {summary.effort})",
            "",
            _result_line(summary),
            f"Passed {summary.passed_jobs} of {summary.total_jobs + len(summary.not_run)}" + (f" ({len(summary.not_run)} never started)" if summary.not_run else "") + "; "
            + ", ".join(f"{name} {done}/{total}" for name, (done, total) in summary.by_bucket().items())
            + ".",
            f"Cost per passing resume: {format_cost(cost) if cost not in (None, float('inf')) else 'n/a'}; total {format_cost(summary.total_cost_usd)}.",
            f"Project bullets used where expected: {summary.project_expectation[0]} of {summary.project_expectation[1]} (informational, not pinned).",
            "",
            "Checks:",
        ]
        for check in summary.checks():
            relation = ">=" if check.kind == "min" else "<="
            shown = "n/a" if check.value is None else f"{check.value:.4g}"
            lines.append(f"- {'PASS' if check.passed else 'FAIL'} {check.name}: {shown} (required {relation} {check.limit:g})")
        failed = [o for o in summary.outcomes if o.status != "passed"]
        flagged = [o for o in summary.outcomes if o.forbidden_hits or o.length_problems]
        if failed or flagged:
            lines += ["", "Jobs to look at:"]
            for o in failed:
                lines.append(f"- {o.job_id}: {o.status}" + (f" ({', '.join(o.failure_codes)})" if o.failure_codes else ""))
            for o in flagged:
                lines.append(f"- {o.job_id}: " + "; ".join(filter(None, (
                    f"forbidden terms {', '.join(o.forbidden_hits)}" if o.forbidden_hits else "",
                    f"length {', '.join(o.length_problems)}" if o.length_problems else "",
                ))))
    return "\n".join(lines) + "\n"
