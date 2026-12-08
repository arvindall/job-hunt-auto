"""Tailor your resume to one job.

Dry run by default: nothing here calls a model or spends money until you add --live. The dry run
checks that your facts file matches your source files, shows what the model would be sent
(sizes and a hash, never your text), scores the job locally when it has a job record, and prints
the worst-case cost from job_hunt_llm/model_prices.json.

  python3 tailor_resume.py [job_file.md]                          dry run
  python3 tailor_resume.py --job-record record.json --country CA  dry run with local fit score
  python3 tailor_resume.py job.md --country CA --live             extract, tailor, write files

With --live: the cheap model turns the posting into a job record, then the standard model (and the
strong model if the standard one cannot satisfy the fact checker) writes the resume content. The
headings, dates and education are copied from your own files. Output goes to
resume-tailoring/outputs/ (git-ignored, mode 600); the terminal gets paths and counts, not the
resume. Add --print to also print the Markdown. Use --job-record to skip extraction and --write-prompt
to save the exact prompt to a private file so you can read what the model receives.

Exit codes: 0 done, 1 error or no acceptable output, 2 bad usage, 3 skipped by the local fit gate.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
for _extra in (ROOT, ROOT / "scripts"):
    if str(_extra) not in sys.path:
        sys.path.insert(0, str(_extra))

from job_hunt_llm import (  # noqa: E402
    ConfigError,
    ContractViolation,
    InputGuardError,
    ModelTier,
    PriceTable,
    ProviderError,
    ToolkitSettings,
    build_toolkit,
    default_env_paths,
    load_env,
)
from smoke_llm import describe_configuration  # noqa: E402
from tailoring import facts as fx  # noqa: E402
from tailoring import tailor as T  # noqa: E402
from tailoring.job_record import JOB_RECORD_CONTRACT, JobRecord, extract_job_record  # noqa: E402
from tailoring.job_record_eval import format_cost  # noqa: E402
from tailoring.private_files import is_private_location, write_private  # noqa: E402
from tailoring.profile import ProfileError, load_profile  # noqa: E402
from tailoring.resume_fit import JobContext, resume_fit  # noqa: E402
from tailoring.tailor_prompt import build_static_system, build_user_prompt, prefix_sha256  # noqa: E402
from tailoring.tailor_render import resume_header  # noqa: E402

DEFAULT_POSTING_CHARACTERS = 6_000  # for the dry-run estimate when there is no posting to measure
DEFAULT_PROMPT_CHARACTERS = 2_500  # likewise for the per-job prompt when there is no record


def _slug(*parts: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "_", " ".join(parts).lower()).strip("_")
    return text[:60] or "job"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def stale_sources(store: fx.FactStore, sources: Mapping[str, Path]) -> list[str]:
    """Source files that are missing or have changed since the facts file was built."""
    stale = []
    for name, path in sources.items():
        recorded = store.sources.get(name, {}).get("sha256")
        if not path.exists() or recorded != _sha256(path):
            stale.append(name)
    return stale


def load_job_record(path: Path) -> tuple[JobRecord, bool]:
    """A saved or hand-written job record. Returns (record, low_confidence).

    Accepts the bare contract-shaped object, or the wrapper `--save-record` writes. The contract
    check refuses extra fields and wrong types, so a typo cannot silently become data.
    """
    document = json.loads(path.read_text(encoding="utf-8"))
    low_confidence = False
    source_hash = "from-file"
    if isinstance(document, dict) and "record" in document:
        low_confidence = bool(document.get("low_confidence", False))
        source_hash = str(document.get("source_hash", source_hash))
        document = document["record"]
    data = JOB_RECORD_CONTRACT.validate_value(document)
    return JobRecord.from_data(data, low_confidence=low_confidence, source_hash=source_hash), low_confidence


def _print_fit(fit: Any) -> None:
    flags = ", ".join(f"{flag.name}={flag.status}" for flag in fit.flags)
    if fit.status == "scored":
        print(
            f"Fit (local, no model): score {fit.score}, must-have {len(fit.matched_must)}/"
            f"{len(fit.matched_must) + len(fit.missing_must)}, hard constraints "
            f"{'pass' if fit.hard_pass else 'FAIL'}."
        )
        if fit.missing_must:
            print(f"  must-haves with no evidence in your facts: {', '.join(fit.missing_must)}")
    else:
        print(f"Fit (local, no model): no score ({fit.reason}); hard constraints {'pass' if fit.hard_pass else 'FAIL'}.")
    print(f"  flags: {flags}")
    reason = T.gate(fit)
    print(f"  gate: {'would skip, ' + reason if reason else 'would proceed'}")


def run(
    argv: Sequence[str] | None,
    *,
    environ: Mapping[str, str],
    project_root: Path,
    providers: Mapping[str, Any] | None = None,
    toolkit_factory: Callable[..., Any] = build_toolkit,
    is_private: Callable[[Path, Path], bool] = is_private_location,
    now: Callable[[], datetime] = datetime.now,
) -> int:
    base = project_root / "resume-tailoring"
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job_file", nargs="?", type=Path, help="Job posting text (default: current_job.md).")
    parser.add_argument("--job-record", type=Path, help="A saved or hand-written job record (JSON); skips extraction.")
    parser.add_argument("--live", action="store_true", help="Call the models. Spends money; see the cost lines.")
    parser.add_argument("--country", help="ISO 3166 alpha-2 country of the job, such as CA. Required with --live.")
    parser.add_argument("--company", help="The company, for the blocklist check and so its name may appear.")
    parser.add_argument("--force", action="store_true", help="Tailor even when the local fit gate would skip the job.")
    parser.add_argument("--save-record", action="store_true", help="Also save the extracted job record in outputs/.")
    parser.add_argument("--print", dest="show", action="store_true", help="Print the Markdown resume as well.")
    parser.add_argument("--write-prompt", action="store_true", help="Save the exact prompt to a private file in outputs/.")
    parser.add_argument("--tier", choices=("standard", "strong"), default="standard", help="First tier to try (default standard, then strong if needed). strong runs the strong tier only.")
    parser.add_argument("--no-escalate", action="store_true", help="With --tier standard: do not fall back to the strong tier.")
    parser.add_argument("--effort", choices=("low", "medium", "high"), help="Reasoning effort for the tier(s) that run (default: LLM_<TIER>_EFFORT or medium).")
    parser.add_argument("--facts", type=Path, default=base / "private" / "facts.json")
    parser.add_argument("--profile", type=Path, default=base / "private" / "profile.toml")
    parser.add_argument("--master-resume", type=Path, default=base / "master_resume.md")
    parser.add_argument("--inventory", type=Path, default=base / "project_inventory.md")
    parser.add_argument("--out-dir", type=Path, default=base / "outputs")
    args = parser.parse_args(argv)

    if args.live and not args.country:
        parser.error("--live needs --country (work authorization is per country)")
    country = args.country.upper() if args.country else None
    if country is not None and not re.fullmatch(r"[A-Z]{2}", country):
        parser.error("--country must be a two-letter code such as CA")
    if args.tier == "strong":
        tailor_tiers = (ModelTier.STRONG,)
    elif args.no_escalate:
        tailor_tiers = (ModelTier.STANDARD,)
    else:
        tailor_tiers = (ModelTier.STANDARD, ModelTier.STRONG)
    if args.effort:  # effort is a per-tier setting and part of the local cache key (not the provider's prefix cache), so it is explicit
        environ = {**environ, **{f"LLM_{tier.name}_EFFORT": args.effort for tier in tailor_tiers}}

    # --- Everything that can be checked without a model ------------------------------------------
    try:
        store = fx.load(args.facts)
    except OSError:
        print(f"no facts file at {args.facts}; run: python3 scripts/build_fact_inventory.py", file=sys.stderr)
        return 1
    except fx.FactsFileError as error:
        print(f"{args.facts.name} is not usable: {error}", file=sys.stderr)
        return 1
    stale = stale_sources(store, {args.master_resume.name: args.master_resume, args.inventory.name: args.inventory})
    if stale:
        print(
            f"stale: {', '.join(stale)} changed since the facts were built; run: "
            "python3 scripts/build_fact_inventory.py",
            file=sys.stderr,
        )
        return 1
    try:
        profile = load_profile(args.profile)
    except OSError:
        print(f"no profile at {args.profile}; copy resume-tailoring/examples/profile.example.toml there", file=sys.stderr)
        return 1
    except ProfileError as error:
        print(f"profile problem: {error}", file=sys.stderr)
        return 1
    try:
        settings = ToolkitSettings.from_env(environ, project_root)
        prices = PriceTable.from_file()
        tiers = list(tailor_tiers)
        posting_text = None
        record: JobRecord | None = None
        low_confidence = False
        if args.job_record is not None:
            record, low_confidence = load_job_record(args.job_record)
        else:
            posting_path = args.job_file or (base / "current_job.md")
            try:
                posting_text = posting_path.read_text(encoding="utf-8")
            except OSError:
                print(f"cannot read the job posting at {posting_path}", file=sys.stderr)
                return 1
            tiers.insert(0, ModelTier.CHEAP)
        for line in describe_configuration(settings, environ, tiers, prices):
            print(line)
    except (ConfigError, ContractViolation, ValueError, OSError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1

    prefix = build_static_system(store)
    context = JobContext(country=country, company=args.company)
    print(
        f"Facts: {len(store.facts)} facts, {len(store.entries)} entries, current for "
        f"{', '.join(sorted(store.sources))}. Profile countries: {', '.join(sorted(profile.authorization))}."
    )
    print(f"Prefix (cached): {len(prefix):,} characters, sha256 {prefix_sha256(prefix)[:16]}.")
    print("Tailoring tiers: " + " then ".join(tier.value for tier in tailor_tiers) + (" (no escalation)" if len(tailor_tiers) == 1 else "") + ".")

    fit = None
    if record is not None:
        fit = resume_fit(record, store.facts, profile, context)
        _print_fit(fit)
    else:
        print("No job record yet: add --live to extract one from the posting, or pass --job-record.")

    prompt_characters = (
        len(build_user_prompt(record.to_dict(), fit)) if record is not None and fit is not None else DEFAULT_PROMPT_CHARACTERS
    )
    tailoring_cost = T.estimate_cost(
        settings, prices, prefix_characters=len(prefix), job_prompt_characters=prompt_characters, tiers=tailor_tiers
    )
    extraction_cost = (
        None if posting_text is None
        else T.estimate_extraction_cost(settings, prices, posting_characters=len(posting_text) or DEFAULT_POSTING_CHARACTERS)
    )
    if tailoring_cost is None:
        print("Estimated cost: n/a (a configured model has no price entry).")
    else:
        print(
            f"Tailoring cost: expected {format_cost(tailoring_cost.expected_cold_usd)} first run, "
            f"{format_cost(tailoring_cost.expected_warm_usd)} with a warm cache; worst case "
            f"{format_cost(tailoring_cost.worst_case_usd)} over up to {tailoring_cost.max_calls} calls "
            "(every attempt on every configured model, each emitting max_tokens)."
        )
    if extraction_cost is not None:
        print(
            f"Extraction cost: expected {format_cost(extraction_cost.expected_usd)}, worst case "
            f"{format_cost(extraction_cost.worst_case_usd)} over up to {extraction_cost.max_calls} calls."
        )

    # --- Files this run may write: refuse before spending anything --------------------------------
    stamp = now().strftime("%Y%m%d_%H%M%S")
    stem = _slug(args.company or "", record.title if record is not None else (args.job_file.stem if args.job_file else "job"))
    wanted = {"prompt": args.out_dir / f"{stem}_{stamp}_prompt.txt"} if args.write_prompt else {}
    if args.live:
        wanted.update(
            resume=args.out_dir / f"{stem}_{stamp}.md",
            provenance=args.out_dir / f"{stem}_{stamp}.json",
        )
        if args.save_record:
            wanted["record"] = args.out_dir / f"{stem}_{stamp}_record.json"
    for label, path in wanted.items():
        if not is_private(path, project_root):
            print(
                f"refusing to write the {label} to {path}: it is not outside the repository and not "
                "git-ignored. Use --out-dir with a git-ignored directory.",
                file=sys.stderr,
            )
            return 1

    if args.write_prompt:
        if record is not None and fit is not None:
            user_part = build_user_prompt(record.to_dict(), fit)
        else:
            user_part = "(no job record yet: the per-job prompt is built from the extracted record)"
        write_private(wanted["prompt"], f"=== SYSTEM (cached prefix) ===\n{prefix}\n=== USER (inside <untrusted_input>) ===\n{user_part}\n")
        print(f"Wrote the exact prompt to {wanted['prompt']} (private).")

    if not args.live:
        print("Dry run only. Nothing was sent to any model. Add --live (and --country) to spend the money above.")
        return 0

    # --- Live ----------------------------------------------------------------------------------------
    worst = (tailoring_cost.worst_case_usd if tailoring_cost else None)
    print(
        "CRITICAL: --live spends money on your provider accounts"
        + (f" (tailoring worst case {format_cost(worst)})." if worst is not None else ".")
    )
    try:
        toolkit = toolkit_factory(project_root=project_root, environ=environ, tiers=tiers, prices=prices, providers=providers)
        if record is None:
            extracted = extract_job_record(toolkit, posting_text)
            record, low_confidence = extracted.record, extracted.record.low_confidence
            print(
                f"Extracted a job record: {len(record.skills_must)} must-have skills, "
                f"{len(record.skills_nice)} nice-to-have, low confidence: {low_confidence}; "
                f"{extracted.extraction.attempts} attempt(s), cost {format_cost(extracted.extraction.estimated_cost_usd)}."
            )
            if "record" in wanted:
                write_private(
                    wanted["record"],
                    json.dumps({"record": record.to_dict(), "low_confidence": low_confidence, "source_hash": record.source_hash}, indent=2) + "\n",
                )
                print(f"Saved the job record to {wanted['record']} (private); reuse it with --job-record.")
        master_text = args.master_resume.read_text(encoding="utf-8")
        result = T.tailor_resume(
            toolkit, store, profile, record, context,
            header_lines=resume_header(master_text), force=args.force, tiers=tailor_tiers,
        )
    except T.TailoringSkipped as skipped:
        print(f"Skipped, no tailoring call was made: {skipped.reason}. Use --force to tailor anyway.")
        _print_fit(skipped.fit)
        return 3
    except T.TailoringFailed as error:
        print(f"FAILED: {error}", file=sys.stderr)
        print(f"  calls {error.usage.calls}, cost {format_cost(error.usage.cost_usd)}", file=sys.stderr)
        return 1
    except (ProviderError, ContractViolation, InputGuardError, ConfigError, ValueError, OSError) as error:
        print(f"FAILED {type(error).__name__}: {error}", file=sys.stderr)
        return 1

    document = {**result.provenance(), "job_record": record.to_dict(), "context": {"country": country, "company": args.company}}
    write_private(wanted["resume"], result.markdown)
    write_private(wanted["provenance"], json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    usage = result.usage
    print(
        f"Done: {result.tier.value} tier, {result.model}, {result.attempts} attempt(s)"
        f"{', escalated after: ' + ', '.join(result.earlier_codes) if result.escalated else ''}"
        f"{', FORCED past the gate' if result.forced else ''}."
    )
    print(
        f"Cost {format_cost(usage.cost_usd)}: {usage.calls} call(s), cache write {usage.cache_write_tokens:,} / "
        f"cache read {usage.cache_read_tokens:,} / input {usage.input_tokens:,} / output {usage.output_tokens:,} tokens."
    )
    print(
        f"Bullets placed: {sum(len(s.bullets) for s in result.layout.jobs)} job, "
        f"{sum(len(s.bullets) for s in result.layout.projects)} project; "
        f"{len(result.layout.omitted_jobs)} job(s) had none and were left out."
    )
    print(f"Wrote {wanted['resume']} and {wanted['provenance']} (private).")
    if args.show:
        print()
        print(result.markdown)
    return 0


def main() -> int:
    return run(None, environ=load_env(default_env_paths(ROOT)), project_root=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
