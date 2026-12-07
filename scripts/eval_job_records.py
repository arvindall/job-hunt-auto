"""Evaluate job-record extraction on the synthetic fixtures.

Dry run by default: prints the plan and an estimated cost, and makes no API call. Pass --live
to call the cheap tier on every fixture. That spends money on your provider account, so it
needs the owner's approval first. Each Groq JSON mode gets its own cache and ledger under
logs/eval/<run id>/<mode>/, so a cached answer from one mode can never stand in for another
and the cost of each mode can be read on its own.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
for _extra in (ROOT, ROOT / "scripts"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from job_hunt_llm import (  # noqa: E402
    ConfigError,
    LLMProvider,
    LLMToolkit,
    ModelRole,
    ModelTier,
    PriceTable,
    ToolkitSettings,
    build_providers,
    default_env_paths,
    load_env,
)
from job_hunt_llm.prompts import grounded_system_prompt  # noqa: E402
from job_hunt_llm.providers import GROQ_JSON_MODES  # noqa: E402
from smoke_llm import describe_configuration  # noqa: E402
from tailoring.job_record import (  # noqa: E402
    JOB_RECORD_CONTRACT,
    TASK,
    clean_job_text,
    extract_job_record,
)
from tailoring.job_record_eval import (  # noqa: E402
    JobFixture,
    evaluate_fixtures,
    format_cost,
    ledger_totals,
    load_fixtures,
    render_report,
    summarise,
)

CHARS_PER_TOKEN = 3  # deliberately low, so the input estimate errs high
RETRY_FEEDBACK_CHARACTERS = 1_500
EXPECTED_OUTPUT_TOKENS = 600  # a typical record plus a little reasoning on the cheap tier
DEFAULT_MODE_LABEL = "default"


@dataclass(frozen=True)
class CostEstimate:
    expected_usd: float
    worst_case_usd: float
    max_calls: int


def estimate_cost(
    settings: ToolkitSettings, prices: PriceTable, fixtures: Sequence[JobFixture]
) -> CostEstimate | None:
    """Per-mode cost estimate, or None when a model has no price entry.

    Expected: one attempt per fixture at EXPECTED_OUTPUT_TOKENS. Worst case: every allowed
    attempt on the primary and the escalation model, each producing max_tokens of output.
    """
    primary = settings.model_for(ModelTier.CHEAP)
    legs = [(primary, settings.max_validation_attempts)]
    escalation = primary.for_role(ModelRole.ESCALATION)
    if escalation is not None:
        legs.append((escalation, settings.escalation_attempts))

    fixed_characters = len(grounded_system_prompt(TASK)) + len(JOB_RECORD_CONTRACT.prompt_rules())
    expected = worst = 0.0
    calls = 0
    for fixture in fixtures:
        if fixture.expect_guard_rejection:
            continue  # rejected locally, never sent
        characters = fixed_characters + len(clean_job_text(fixture.text)) + RETRY_FEEDBACK_CHARACTERS
        input_tokens = characters // CHARS_PER_TOKEN + 1
        for index, (config, attempts) in enumerate(legs):
            price = prices.lookup(config.provider, config.model)
            if price is None:
                return None
            worst += attempts * (input_tokens * price.input + config.max_tokens * price.output)
            calls += attempts
            if index == 0:
                expected += input_tokens * price.input + EXPECTED_OUTPUT_TOKENS * price.output
    return CostEstimate(expected / 1_000_000, worst / 1_000_000, calls)


def resolve_modes(
    requested: str | None, settings: ToolkitSettings, environ: Mapping[str, str]
) -> list[str]:
    """Groq JSON modes to evaluate. Other providers have no such setting (one run)."""
    if settings.model_for(ModelTier.CHEAP).provider != "groq":
        if requested:
            raise ConfigError("--modes applies only when the cheap tier uses groq")
        return [DEFAULT_MODE_LABEL]
    if requested:
        modes = [mode.strip() for mode in requested.split(",") if mode.strip()]
    else:
        modes = [environ.get("LLM_GROQ_JSON_MODE", "").strip() or "json_object"]
    unknown = [mode for mode in modes if mode not in GROQ_JSON_MODES]
    if unknown or not modes:
        raise ConfigError(f"--modes must be from: {', '.join(GROQ_JSON_MODES)}")
    return list(dict.fromkeys(modes))


def run(
    argv: Sequence[str] | None,
    *,
    environ: Mapping[str, str],
    project_root: Path,
    providers: Mapping[str, LLMProvider] | None = None,
    run_id: str | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=project_root / "tests" / "fixtures" / "jobs",
        help="Directory with the *.txt postings and expected.json.",
    )
    parser.add_argument(
        "--modes",
        help="Comma-separated Groq JSON modes to compare: " + ", ".join(GROQ_JSON_MODES)
        + ". Default: LLM_GROQ_JSON_MODE, else json_object.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Make real API calls (spends money; needs the owner's approval).",
    )
    args = parser.parse_args(argv)

    try:
        fixtures = load_fixtures(args.fixtures)
        settings = ToolkitSettings.from_env(environ, project_root)
        modes = resolve_modes(args.modes, settings, environ)
        prices = PriceTable.from_file()
        estimate = estimate_cost(settings, prices, fixtures)
        for line in describe_configuration(settings, environ, [ModelTier.CHEAP], prices):
            print(line)
    except (ConfigError, OSError, ValueError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1

    labelled = sum(1 for fixture in fixtures if fixture.expected is not None)
    guarded = sum(1 for fixture in fixtures if fixture.expect_guard_rejection)
    print(f"Fixtures: {len(fixtures)} ({labelled} labelled, {guarded} guard).")
    print("Modes: " + ", ".join(modes))
    if estimate is None:
        print("Estimated cost: n/a (a configured model has no price entry).")
    else:
        print(
            f"Per mode: up to {estimate.max_calls} provider calls; expected "
            f"{format_cost(estimate.expected_usd)}, worst case {format_cost(estimate.worst_case_usd)}."
        )
        print(
            f"All {len(modes)} mode(s): expected {format_cost(estimate.expected_usd * len(modes))}, "
            f"worst case {format_cost(estimate.worst_case_usd * len(modes))}."
        )
    if not args.live:
        print("Dry run only. Add --live to make real calls.")
        return 0

    print("CRITICAL: --live spends money on your provider account.")
    run_directory = project_root / "logs" / "eval" / (
        run_id or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    )
    all_passed = True
    for mode in modes:
        mode_directory = run_directory / mode
        mode_settings = replace(
            settings,
            cache_path=mode_directory / "llm-cache.json",
            ledger_path=mode_directory / "llm-ledger.jsonl",
        )
        mode_environ = dict(environ)
        if mode != DEFAULT_MODE_LABEL:
            mode_environ["LLM_GROQ_JSON_MODE"] = mode
        try:
            mode_providers = (
                providers
                if providers is not None
                else build_providers(mode_settings, mode_environ, tiers=[ModelTier.CHEAP])
            )
        except ConfigError as error:
            print(f"{type(error).__name__}: {error}", file=sys.stderr)
            return 1
        toolkit = LLMToolkit(settings=mode_settings, providers=mode_providers, prices=prices)

        outcomes = evaluate_fixtures(
            fixtures, lambda text: extract_job_record(toolkit, text, principal="eval")
        )
        summary = summarise(outcomes)
        totals = ledger_totals(mode_settings.ledger_path)
        report = render_report(
            title=f"Job record evaluation ({mode})",
            summary=summary,
            outcomes=outcomes,
            totals=totals,
        )
        mode_directory.mkdir(parents=True, exist_ok=True)
        report_path = mode_directory / "report.md"
        report_path.write_text(report, encoding="utf-8")

        print(
            f"{mode}: {'PASS' if summary.passed else 'FAIL'} calls={totals.calls} "
            f"cost={format_cost(totals.cost_usd)}"
        )
        for check in summary.failed_checks:
            print(f"    FAIL {check.name}: {check.value:.3f} (limit {check.limit:g})")
        print(f"    report: {report_path}")
        all_passed = all_passed and summary.passed
    return 0 if all_passed else 1


def main() -> int:
    return run(None, environ=load_env(default_env_paths(ROOT)), project_root=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
