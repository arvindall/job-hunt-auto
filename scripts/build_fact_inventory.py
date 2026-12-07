"""Build the private fact inventory from the master resume and the project inventory.

Reads `resume-tailoring/master_resume.md` and `resume-tailoring/project_inventory.md` and writes
`facts.json` (the source of truth for citations) and `facts_review.md` (for your one-time review)
into `resume-tailoring/private/`. It refuses to write anywhere git would not ignore, because
the output holds your real career history. Output to the terminal is counts and line numbers,
never fact text.

  python3 scripts/build_fact_inventory.py            build
  python3 scripts/build_fact_inventory.py --check    is facts.json current for the sources?
  python3 scripts/build_fact_inventory.py --refresh-example    rewrite the tracked synthetic example
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from typing import Callable, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tailoring import facts  # noqa: E402

FIXTURE_RESUME = "master_resume.synthetic.md"
FIXTURE_INVENTORY = "project_inventory.synthetic.md"


def is_private_location(path: Path, repo_root: Path) -> bool:
    """True when `path` is outside the repository or git ignores it, so it cannot be committed
    by accident. Pass a file path: directory-only patterns such as `private/` match files in it."""
    resolved, root = path.resolve(), repo_root.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return True
    result = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", "--", str(resolved)], capture_output=True
    )
    return result.returncode == 0


def example_text(project_root: Path) -> str:
    """The tracked synthetic example, generated from the tracked synthetic fixtures."""
    fixtures = project_root / "tests" / "fixtures" / "resume"
    _, document = facts.build(
        (fixtures / FIXTURE_RESUME).read_text(encoding="utf-8"),
        (fixtures / FIXTURE_INVENTORY).read_text(encoding="utf-8"),
        resume_name=FIXTURE_RESUME,
        inventory_name=FIXTURE_INVENTORY,
    )
    return facts.dumps(document)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def _write_private(path: Path, text: str) -> None:
    """Write owner-only: the file is created with mode 600, so it is never briefly readable by
    others. A pre-existing file keeps its old mode until the chmod below tightens it."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)


def run(
    argv: Sequence[str] | None,
    *,
    project_root: Path,
    is_private: Callable[[Path, Path], bool] = is_private_location,
) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    base = project_root / "resume-tailoring"
    parser.add_argument("--resume", type=Path, default=base / "master_resume.md")
    parser.add_argument("--inventory", type=Path, default=base / "project_inventory.md")
    parser.add_argument("--out-dir", type=Path, default=base / "private")
    parser.add_argument("--no-review", action="store_true", help="Skip facts_review.md.")
    parser.add_argument("--check", action="store_true", help="Verify facts.json against the sources.")
    parser.add_argument(
        "--refresh-example",
        action="store_true",
        help="Rewrite resume-tailoring/examples/facts.example.json from the synthetic fixtures.",
    )
    args = parser.parse_args(argv)

    if args.refresh_example:
        target = base / "examples" / "facts.example.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(example_text(project_root), encoding="utf-8")
        print(f"wrote {target.relative_to(project_root)} (synthetic data only)")
        return 0

    facts_path = args.out_dir / "facts.json"
    review_path = args.out_dir / "facts_review.md"

    if args.check:
        try:
            store = facts.load(facts_path)
        except OSError:
            print(f"no facts file at {facts_path}; run without --check first", file=sys.stderr)
            return 1
        except facts.FactsFileError as error:
            print(f"{facts_path.name} is not usable: {error}", file=sys.stderr)
            return 1
        stale = []
        for name, path in ((args.resume.name, args.resume), (args.inventory.name, args.inventory)):
            recorded = store.sources.get(name, {}).get("sha256")
            if not path.exists() or recorded != _sha256(path):
                stale.append(name)
        if stale:
            print(f"stale: {', '.join(stale)} changed since the facts were built; rebuild", file=sys.stderr)
            return 1
        print(f"up to date: {len(store.facts)} facts from {len(store.sources)} sources")
        return 0

    texts = {}
    for path in (args.resume, args.inventory):
        try:
            texts[path] = path.read_text(encoding="utf-8")
        except OSError:
            print(f"cannot read {path}", file=sys.stderr)
            return 1

    outputs = [facts_path] + ([] if args.no_review else [review_path])
    for output in outputs:
        if not is_private(output, project_root):
            print(
                f"refusing to write personal facts to {output}: it is not outside the repository "
                "and not git-ignored. Use --out-dir with a git-ignored directory.",
                file=sys.stderr,
            )
            return 1

    result, document = facts.build(
        texts[args.resume],
        texts[args.inventory],
        resume_name=args.resume.name,
        inventory_name=args.inventory.name,
    )
    _write_private(facts_path, facts.dumps(document))
    if not args.no_review:
        _write_private(review_path, facts.render_review(result))

    for line in facts.summarise(result):
        print(line)
    for output in outputs:
        print(f"wrote {output}")
    return 0


def main() -> int:
    return run(None, project_root=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
