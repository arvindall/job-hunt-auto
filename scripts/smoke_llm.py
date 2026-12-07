"""Smoke-test the configured model tiers.

Dry run by default: prints the resolved configuration (never any secret) and exits.
Pass --live to make one small real API call per selected tier. That spends a little
money on your provider accounts, so it is never the default.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Mapping, Sequence
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from job_hunt_llm import (  # noqa: E402
    DEFAULT_PROVIDERS,
    ConfigError,
    ContractViolation,
    FieldSpec,
    InputGuardError,
    JSONContract,
    LLMProvider,
    ModelRole,
    ModelTier,
    PriceTable,
    ProviderError,
    ToolkitSettings,
    build_toolkit,
    default_env_paths,
    load_env,
)

TASK = "extract structured fields from a synthetic job posting"
SAMPLE_JOB = (
    "Example Systems is hiring a Senior Backend Engineer. Location: remote within Canada. "
    "You will build and operate Java and Spring Boot services that process order events "
    "through Kafka and PostgreSQL. Requirements: 5+ years of backend experience, strong "
    "Java, REST API design and distributed-systems fundamentals. Nice to have: Kubernetes "
    "and AWS."
)
CONTRACT = JSONContract(
    name="job_extract",
    fields={
        "title": FieldSpec("string"),
        "seniority": FieldSpec(
            "string",
            nullable=True,
            allowed_values=("junior", "mid", "senior", "staff", "principal"),
        ),
        "remote": FieldSpec("boolean", nullable=True),
        "location": FieldSpec("string", nullable=True),
        "must_have_skills": FieldSpec("array", items=FieldSpec("string")),
        "nice_to_have_skills": FieldSpec("array", items=FieldSpec("string")),
    },
)


def describe_configuration(
    settings: ToolkitSettings,
    environ: Mapping[str, str],
    tiers: Sequence[ModelTier],
    prices: PriceTable,
) -> list[str]:
    """Human-readable configuration summary. Reports key presence, never key values."""
    lines: list[str] = []
    for tier in tiers:
        config = settings.model_for(tier)
        temperature = "unset" if config.temperature is None else config.temperature
        lines.append(
            f"{tier.value}: provider={config.provider} model={config.model} "
            f"effort={config.effort or 'default'} max_tokens={config.max_tokens} "
            f"temperature={temperature}"
        )
        for role in (ModelRole.PRIMARY, ModelRole.ESCALATION, ModelRole.FALLBACK):
            routed = config.for_role(role)
            if routed is not None:
                price = "known" if prices.lookup(routed.provider, routed.model) else "unknown"
                lines.append(f"    {role.value}: {routed.model} (price {price})")
        spec = DEFAULT_PROVIDERS.get(config.provider)
        if spec is not None and spec.key_variable is not None:
            state = "present" if environ.get(spec.key_variable, "").strip() else "MISSING"
            lines.append(f"    {spec.key_variable}: {state}")
    return lines


def run(
    argv: Sequence[str] | None,
    *,
    environ: Mapping[str, str],
    project_root: Path,
    providers: Mapping[str, LLMProvider] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--tier",
        choices=[*(tier.value for tier in ModelTier), "all"],
        default="cheap",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Make real API calls (spends a small amount of money).",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Bypass the local result cache so the call really reaches the provider.",
    )
    args = parser.parse_args(argv)
    tiers = list(ModelTier) if args.tier == "all" else [ModelTier(args.tier)]
    prices = PriceTable.from_file()

    failures = 0
    try:
        settings = ToolkitSettings.from_env(environ, project_root)
        for line in describe_configuration(settings, environ, tiers, prices):
            print(line)
        if not args.live:
            print(
                "Dry run only. Add --live to make one real call per tier (typically a "
                "cent or two in total; each tier's max_tokens caps the worst case)."
            )
            return 0

        print("CRITICAL: --live spends a small amount on your provider accounts.")
        toolkit = build_toolkit(
            project_root=project_root,
            environ=environ,
            tiers=tiers,
            prices=prices,
            providers=providers,
        )
        for tier in tiers:
            text = SAMPLE_JOB
            if args.fresh:
                text += f"\nReference: {uuid.uuid4().hex[:8]}"
            try:
                result = toolkit.extract(
                    tier=tier, task=TASK, contract=CONTRACT, external_text=text
                )
            except (ProviderError, ContractViolation, InputGuardError) as error:
                failures += 1
                print(f"{tier.value}: FAILED {type(error).__name__}: {error}")
                continue
            cost = (
                "n/a"
                if result.estimated_cost_usd is None
                else f"${result.estimated_cost_usd:.6f}"
            )
            print(
                f"{tier.value}: OK model={result.model} role={result.role.value} "
                f"attempts={result.attempts} cached={result.cached} "
                f"tokens_in={result.input_tokens} tokens_out={result.output_tokens} "
                f"cost={cost}"
            )
            print("    " + json.dumps(result.data, sort_keys=True))
    except ConfigError as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1

    print(f"Usage ledger: {settings.ledger_path}")
    return 1 if failures else 0


def main() -> int:
    return run(None, environ=load_env(default_env_paths(ROOT)), project_root=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
