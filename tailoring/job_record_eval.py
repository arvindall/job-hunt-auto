"""Field-level scoring of job-record extraction against labelled synthetic fixtures.

THRESHOLDS are fixed here before any live run. Never loosen one to make a result pass; fix the
extraction, or show why the check is wrong. With nine labelled fixtures, 0.85 tolerates one
miss per field. Failures, missed work-authorization restrictions and guard misses tolerate none.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from job_hunt_llm import ContractViolation, InputGuardError, ModelRole, ProviderError

from .job_record import JobRecordResult

EXPECTED_FILE = "expected.json"

SCALAR_FIELDS = (
    "title",
    "seniority",
    "years_experience_min",
    "location",
    "work_mode",
    "work_authorization",
    "salary",
)
LIST_FIELDS = ("skills_must", "skills_nice", "stack")
RESTRICTIVE_AUTHORIZATION = ("no_sponsorship", "citizens_or_pr_only")


@dataclass(frozen=True)
class Threshold:
    name: str
    kind: str  # "min": the value must be at least the limit; "max": at most the limit
    limit: float


THRESHOLDS: tuple[Threshold, ...] = (
    *(Threshold(f"{field}_accuracy", "min", 0.85) for field in SCALAR_FIELDS),
    Threshold("skills_must_f1", "min", 0.85),
    Threshold("skills_nice_f1", "min", 0.75),
    Threshold("stack_f1", "min", 0.75),
    Threshold("missed_restrictions", "max", 0),
    Threshold("failure_rate", "max", 0),
    Threshold("escalation_rate", "max", 0.20),
    Threshold("mean_attempts", "max", 1.5),
    Threshold("guard_rejection_rate", "min", 1.0),
)


# --- Fixtures ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class JobFixture:
    name: str
    text: str
    expected: dict[str, Any] | None
    low_confidence: bool
    expect_guard_rejection: bool


def load_fixtures(directory: Path) -> list[JobFixture]:
    """Load `*.txt` postings with their labels from `expected.json` (keyed by file stem)."""
    labels = json.loads((directory / EXPECTED_FILE).read_text(encoding="utf-8"))
    fixtures: list[JobFixture] = []
    for path in sorted(directory.glob("*.txt")):
        if path.stem not in labels:
            raise ValueError(f"fixture {path.stem!r} has no entry in {EXPECTED_FILE}")
        label = labels[path.stem]
        fixtures.append(
            JobFixture(
                name=path.stem,
                text=path.read_text(encoding="utf-8"),
                expected=label.get("record"),
                low_confidence=bool(label.get("low_confidence", False)),
                expect_guard_rejection=bool(label.get("expect_guard_rejection", False)),
            )
        )
    unused = set(labels) - {fixture.name for fixture in fixtures}
    if unused:
        raise ValueError(f"{EXPECTED_FILE} has entries without a fixture: {sorted(unused)}")
    return fixtures


# --- Scoring ----------------------------------------------------------------------------------


def _normalise(value: Any) -> str | None:
    return None if value is None else " ".join(str(value).split()).casefold()


def _text_matches(expected: Any, got: Any) -> bool:
    """Titles and locations match when one contains the other, ignoring case and spacing."""
    left, right = _normalise(expected), _normalise(got)
    if left is None or right is None:
        return left == right
    return left in right or right in left


def _salary_matches(expected: Mapping[str, Any] | None, got: Mapping[str, Any] | None) -> bool:
    if expected is None or got is None:
        return expected is None and got is None
    return (
        expected.get("min") == got.get("min")
        and expected.get("max") == got.get("max")
        and expected.get("period") == got.get("period")
        and _normalise(expected.get("currency")) == _normalise(got.get("currency"))
    )


def list_f1(expected: Sequence[str], got: Sequence[str]) -> float:
    """F1 over case-insensitive sets; two empty lists agree perfectly."""
    want = {_normalise(item) for item in expected}
    have = {_normalise(item) for item in got}
    if not want and not have:
        return 1.0
    hits = len(want & have)
    if hits == 0:
        return 0.0
    precision, recall = hits / len(have), hits / len(want)
    return 2 * precision * recall / (precision + recall)


def score_record(expected: Mapping[str, Any], got: Mapping[str, Any]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for field in SCALAR_FIELDS:
        if field in ("title", "location"):
            matched = _text_matches(expected[field], got[field])
        elif field == "salary":
            matched = _salary_matches(expected[field], got[field])
        else:
            matched = expected[field] == got[field]
        scores[field] = 1.0 if matched else 0.0
    for field in LIST_FIELDS:
        scores[field] = list_f1(expected[field], got[field])
    return scores


# --- Running ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class FixtureOutcome:
    fixture: JobFixture
    guard_rejected: bool = False
    record: dict[str, Any] | None = None
    attempts: int = 0
    escalated: bool = False
    error: str | None = None  # exception class name when extraction failed


def evaluate_fixtures(
    fixtures: Sequence[JobFixture], extract: Callable[[str], JobRecordResult]
) -> list[FixtureOutcome]:
    """Run every fixture through `extract`, recording failures instead of raising.

    Only expected failures are caught (guard rejection, no valid output, provider error);
    anything else is a bug and propagates.
    """
    outcomes: list[FixtureOutcome] = []
    for fixture in fixtures:
        try:
            result = extract(fixture.text)
        except InputGuardError:
            outcomes.append(FixtureOutcome(fixture, guard_rejected=True))
        except (ContractViolation, ProviderError) as error:
            outcomes.append(FixtureOutcome(fixture, error=type(error).__name__))
        else:
            outcomes.append(
                FixtureOutcome(
                    fixture,
                    record=result.record.to_dict(),
                    attempts=result.extraction.attempts,
                    escalated=result.extraction.role is not ModelRole.PRIMARY,
                )
            )
    return outcomes


# --- Summary ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Check:
    name: str
    value: float
    kind: str
    limit: float
    passed: bool


@dataclass(frozen=True)
class Summary:
    checks: tuple[Check, ...]
    labelled: int
    guard_fixtures: int

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    @property
    def failed_checks(self) -> tuple[Check, ...]:
        return tuple(check for check in self.checks if not check.passed)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def summarise(outcomes: Sequence[FixtureOutcome]) -> Summary:
    labelled = [outcome for outcome in outcomes if outcome.fixture.expected is not None]
    guarded = [outcome for outcome in outcomes if outcome.fixture.expect_guard_rejection]

    # A fixture that failed extraction, or was rejected unexpectedly, scores zero everywhere.
    per_fixture: list[dict[str, float]] = []
    for outcome in labelled:
        if outcome.record is None:
            per_fixture.append({name: 0.0 for name in (*SCALAR_FIELDS, *LIST_FIELDS)})
        else:
            per_fixture.append(score_record(outcome.fixture.expected, outcome.record))

    produced = [outcome for outcome in labelled if outcome.record is not None]
    missed = sum(
        1
        for outcome in produced
        if outcome.fixture.expected["work_authorization"] in RESTRICTIVE_AUTHORIZATION
        and outcome.record["work_authorization"] not in RESTRICTIVE_AUTHORIZATION
    )
    values: dict[str, float] = {}
    for field in SCALAR_FIELDS:
        values[f"{field}_accuracy"] = _mean([scores[field] for scores in per_fixture])
    for field in LIST_FIELDS:
        values[f"{field}_f1"] = _mean([scores[field] for scores in per_fixture])
    values["missed_restrictions"] = float(missed)
    values["failure_rate"] = (len(labelled) - len(produced)) / len(labelled) if labelled else 0.0
    values["escalation_rate"] = (
        sum(1 for outcome in produced if outcome.escalated) / len(labelled) if labelled else 0.0
    )
    values["mean_attempts"] = _mean([float(outcome.attempts) for outcome in produced])
    values["guard_rejection_rate"] = (
        sum(1 for outcome in guarded if outcome.guard_rejected) / len(guarded) if guarded else 1.0
    )

    checks = tuple(
        Check(
            name=threshold.name,
            value=values[threshold.name],
            kind=threshold.kind,
            limit=threshold.limit,
            passed=(
                values[threshold.name] >= threshold.limit
                if threshold.kind == "min"
                else values[threshold.name] <= threshold.limit
            ),
        )
        for threshold in THRESHOLDS
    )
    return Summary(checks=checks, labelled=len(labelled), guard_fixtures=len(guarded))


# --- Ledger totals and report -----------------------------------------------------------------


@dataclass(frozen=True)
class LedgerTotals:
    calls: int
    cost_usd: float | None  # None when any call had no known price


def ledger_totals(path: Path) -> LedgerTotals:
    """Sum the content-free usage ledger, counting only calls that reached a provider."""
    if not path.exists():
        return LedgerTotals(calls=0, cost_usd=0.0)
    calls, cost, known = 0, 0.0, True
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        if entry.get("local_cache_hit"):
            continue
        calls += 1
        if entry.get("estimated_cost_usd") is None:
            known = False
        else:
            cost += entry["estimated_cost_usd"]
    return LedgerTotals(calls=calls, cost_usd=cost if known else None)


def format_cost(cost: float | None) -> str:
    return "n/a (a model has no price entry)" if cost is None else f"${cost:.6f}"


def render_report(
    *,
    title: str,
    summary: Summary,
    outcomes: Sequence[FixtureOutcome],
    totals: LedgerTotals,
) -> str:
    """Markdown report. Contains fixture names and numbers only, never posting text."""
    lines = [
        f"# {title}",
        "",
        f"Labelled fixtures: {summary.labelled}. Guard fixtures: {summary.guard_fixtures}.",
        f"Provider calls: {totals.calls}. Estimated cost: {format_cost(totals.cost_usd)}.",
        f"Result: {'PASS' if summary.passed else 'FAIL'}.",
        "",
        "## Checks",
        "",
    ]
    for check in summary.checks:
        relation = ">=" if check.kind == "min" else "<="
        lines.append(
            f"- {'PASS' if check.passed else 'FAIL'} {check.name}: {check.value:.3f} "
            f"(required {relation} {check.limit:g})"
        )
    lines += ["", "## Fixtures", ""]
    for outcome in outcomes:
        if outcome.fixture.expect_guard_rejection:
            state = "rejected by guard" if outcome.guard_rejected else "NOT rejected"
        elif outcome.record is None:
            state = f"FAILED ({outcome.error or 'guard rejection'})"
        else:
            scores = score_record(outcome.fixture.expected, outcome.record)
            misses = [name for name, score in scores.items() if score < 1.0]
            state = f"attempts={outcome.attempts}" + (
                f" imperfect: {', '.join(misses)}" if misses else " exact"
            )
        lines.append(f"- {outcome.fixture.name}: {state}")
    return "\n".join(lines) + "\n"
