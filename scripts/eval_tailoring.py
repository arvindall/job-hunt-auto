"""Compare tailoring tier and effort configurations on the synthetic golden set (Step 2.7).

Dry run by default: it validates the golden set offline (every job passes the local fit gate, the
input guard accepts all twelve jobs and rejects the injection fixture), then prints each
configuration's model, an expected cost and a worst-case ceiling from job_hunt_llm/model_prices.json.
It makes no model call and spends nothing.

  python3 scripts/eval_tailoring.py                              dry run
  python3 scripts/eval_tailoring.py --live --confirm-budget      real calls: SPENDS MONEY

--live needs --confirm-budget as well, which means you have read the printed worst case. Each
configuration runs alone (no escalation to the other tier) over all twelve jobs before the next one
starts, in its own cache and ledger under logs/eval_step2_7/<run id>/, and the report goes to
reports/step2_7_tier_eval.md. The script prints which environment variables would make the winner
the default; it never edits your settings. Thresholds are pinned in tailoring/tailor_eval.py:
never loosen one to make a configuration pass.

Exit codes: 0 done (live: a configuration met every threshold), 1 error or no winner, 2 bad usage.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
for _extra in (ROOT, ROOT / "scripts"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from job_hunt_llm import (  # noqa: E402
    ConfigError,
    LLMToolkit,
    PriceTable,
    ToolkitSettings,
    build_providers,
    default_env_paths,
    load_env,
)
from smoke_llm import describe_configuration  # noqa: E402
from tailoring import tailor_eval as E  # noqa: E402
from tailoring.job_record_eval import format_cost, ledger_totals  # noqa: E402

FAMILIES = ("sonnet", "opus", "haiku", "fable")


def _label_mismatch(label: str, model: str) -> str | None:
    """A warning when a label names a model family that the configured model is not."""
    for family in FAMILIES:
        if family in label.lower() and family not in model.lower():
            return f"label '{label}' names {family} but the configured model is {model}"
    return None


def run(
    argv: Sequence[str] | None,
    *,
    environ: Mapping[str, str],
    project_root: Path,
    providers: Mapping[str, Any] | None = None,
    prices: PriceTable | None = None,
    run_id: str | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--golden", type=Path, default=project_root / "tests" / "fixtures" / "tailoring_golden")
    parser.add_argument("--configs", help="Comma-separated labels to run (default: all): " + ", ".join(c.label for c in E.CANDIDATE_CONFIGS))
    parser.add_argument("--live", action="store_true", help="Make real calls (spends money).")
    parser.add_argument("--confirm-budget", action="store_true", help="Required with --live: you have read the worst-case cost above.")
    parser.add_argument("--out", type=Path, default=project_root / "reports" / "step2_7_tier_eval.md")
    parser.add_argument("--refresh-golden-facts", action="store_true", help="Rebuild facts.golden.json from the golden Markdown.")
    args = parser.parse_args(argv)

    if args.live and not args.confirm_budget:
        parser.error("--live also needs --confirm-budget (read the worst-case cost first)")
    if args.confirm_budget and not args.live:
        parser.error("--confirm-budget only applies to --live")

    if args.refresh_golden_facts:
        target = args.golden / E.FACTS_NAME
        target.write_text(E.golden_facts_text(args.golden), encoding="utf-8")
        print(f"wrote {target} (synthetic data only)")
        return 0

    wanted = [label.strip() for label in args.configs.split(",")] if args.configs else None
    configs = [c for c in E.CANDIDATE_CONFIGS if wanted is None or c.label in wanted]
    if not configs or (wanted is not None and len(configs) != len(set(wanted))):
        parser.error("--configs must name known configurations: " + ", ".join(c.label for c in E.CANDIDATE_CONFIGS))

    # --- Offline checks: free, and they stop the run if the fixtures themselves are broken -------------
    try:
        if not E.golden_facts_current(args.golden):
            print(f"{E.FACTS_NAME} is stale; run: python3 scripts/eval_tailoring.py --refresh-golden-facts", file=sys.stderr)
            return 1
        golden = E.load_golden(args.golden)
    except (OSError, ValueError, KeyError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    skipped = E.gate_problems(golden)
    jobs_blocked, guard_blocked = E.guard_results(golden)
    buckets: dict[str, int] = {}
    for job in golden.jobs:
        buckets[job.bucket] = buckets.get(job.bucket, 0) + 1
    print(f"Golden set: {len(golden.jobs)} jobs ({', '.join(f'{n} {name}' for name, n in buckets.items())}), {len(golden.store.facts)} facts.")
    print(f"Local gate: {len(golden.jobs) - len(skipped)} of {len(golden.jobs)} jobs would be tailored.")
    print(f"Input guard: {len(golden.jobs) - len(jobs_blocked)} of {len(golden.jobs)} jobs accepted; {len(guard_blocked)} of {len(golden.guard)} injection fixture(s) rejected.")
    if skipped or jobs_blocked or len(guard_blocked) != len(golden.guard):
        print("The golden fixtures are inconsistent: " + str({"gate": skipped, "guard_blocked_jobs": jobs_blocked, "guard_rejected": guard_blocked}), file=sys.stderr)
        return 1

    try:
        settings = ToolkitSettings.from_env(environ, project_root)
        prices = prices if prices is not None else PriceTable.from_file()
        for line in describe_configuration(settings, environ, sorted({c.tier for c in configs}, key=lambda t: t.value), prices):
            print(line)
        estimates = E.estimate_sweep(golden, settings, prices, configs)
    except (ConfigError, OSError, ValueError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1

    print("Pinned thresholds: " + ", ".join(f"{name} {limit:g}" for name, limit in E.PINNED_EVAL_THRESHOLDS.items()))
    if estimates is None:
        print("Estimated cost: n/a (a configured model has no price entry).")
    else:
        for estimate in estimates:
            print(f"{estimate.label}: model {estimate.model}; {estimate.jobs} jobs, up to {estimate.max_calls} calls; expected {format_cost(estimate.expected_usd)} "
                  f"(about {format_cost(estimate.expected_per_pass_usd)} per job), worst case {format_cost(estimate.worst_case_usd)}.")
            mismatch = _label_mismatch(estimate.label, estimate.model)
            if mismatch:
                print(f"  WARNING: {mismatch}.")
            ceiling = E.PINNED_EVAL_THRESHOLDS["max_mean_cost_per_pass_usd"]
            if estimate.expected_per_pass_usd > ceiling:
                print(f"  NOTE: expected cost per job exceeds the pinned ceiling of {format_cost(ceiling)}, so this configuration is expected to fail "
                      "max_mean_cost_per_pass_usd even if every answer passes (the estimate assumes about 4,000 output tokens; high effort uses more).")
        print(f"All {len(estimates)} configuration(s): expected {format_cost(sum(e.expected_usd for e in estimates))}, "
              f"worst case {format_cost(sum(e.worst_case_usd for e in estimates))}.")

    if not args.live:
        print("Dry run only. Nothing was sent to any model. Add --live --confirm-budget to spend the money above.")
        return 0

    # --- Live ---------------------------------------------------------------------------------------------
    worst = None if estimates is None else sum(e.worst_case_usd for e in estimates)
    print("CRITICAL: --live spends money on your provider accounts" + (f" (worst case {format_cost(worst)})." if worst is not None else "."))
    run_directory = project_root / "logs" / "eval_step2_7" / (run_id or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"))
    summaries: list[E.ConfigSummary] = []
    calls, cost, cost_known = 0, 0.0, True
    for config in configs:
        directory = run_directory / config.label
        tuned = replace(
            E.settings_for_config(settings, config),
            cache_path=directory / "llm-cache.json",
            ledger_path=directory / "llm-ledger.jsonl",
        )
        try:
            built = providers if providers is not None else build_providers(tuned, environ, tiers=[config.tier])
        except ConfigError as error:
            print(f"{type(error).__name__}: {error}", file=sys.stderr)
            return 1
        toolkit = LLMToolkit(settings=tuned, providers=built, prices=prices)
        summary = E.run_configuration(config, golden, toolkit)
        summaries.append(summary)
        totals = ledger_totals(tuned.ledger_path)
        calls += totals.calls
        cost_known = cost_known and totals.cost_usd is not None
        cost += totals.cost_usd or 0.0
        print(f"{config.label}: {'MEETS' if summary.meets_thresholds() else 'FAILS'} passed {summary.passed_jobs}/{summary.total_jobs} "
              f"calls={totals.calls} cost={format_cost(totals.cost_usd)}")
        for check in summary.checks():
            if not check.passed:
                shown = "n/a" if check.value is None else f"{check.value:.4g}"
                print(f"    FAIL {check.name}: {shown} (limit {check.limit:g})")

    winner = E.select_winning_config(summaries)
    report = E.render_report(
        summaries=summaries, winner=winner, golden=golden, guard_rejected=guard_blocked,
        calls=calls, cost_usd=cost if cost_known else None,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(f"report: {args.out}")
    if winner is None:
        print("No configuration met every pinned threshold. No threshold was changed.")
        return 1
    print(f"Winner: {winner.label}. To make it the default set LLM_{winner.tier.upper()}_MODEL={winner.model} and "
          f"LLM_{winner.tier.upper()}_EFFORT={winner.effort} in .env (this script does not edit it).")
    return 0


def main() -> int:
    return run(None, environ=load_env(default_env_paths(ROOT)), project_root=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
