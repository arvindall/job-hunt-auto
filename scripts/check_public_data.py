"""Fail when tracked text appears to include personal data or credential signatures.

Personal terms (your name, past employers, anything that must never be public) come from the
git-ignored file `public-scrub-terms.local.txt` in the repository root, one per line, and from the
comma-separated `PUBLIC_SCRUB_TERMS` variable. Without either, only emails, phone numbers and
credential shapes are checked, and the scan says so. A finding names the term by number, never by
text, so a name does not end up in terminal output or logs. The terms file must never be tracked.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

EMAIL_PATTERN = re.compile(r"(?<![\w@])[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+")
PHONE_PATTERN = re.compile(
    r"(?<![\w+])(?:\+?1[-.\s]?)?(?:\(?[2-9]\d{2}\)?[-.\s]?)\d{3}[-.\s]\d{4}(?!\w)"
)
ALLOWED_EMAIL_DOMAINS = {"warp.dev"}
DEFAULT_TERMS_FILE = "public-scrub-terms.local.txt"
SECRET_PATTERNS = (
    re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
        r"gsk_[A-Za-z0-9]{20,}|sk-ant-[A-Za-z0-9_-]{20,}|"
        r"AIza[A-Za-z0-9_-]{30,})\b"
    ),
    re.compile(r"-----BEGIN (?:RSA|EC|OPENSSH|PRIVATE) KEY-----"),
)


def tracked_files(repo_root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "-z"],
        check=True,
        capture_output=True,
    )
    return [repo_root / name for name in result.stdout.decode().split("\0") if name]


def configured_terms(terms_file: Path | None) -> list[str]:
    """Terms from PUBLIC_SCRUB_TERMS and from the file (blank lines and # comments are skipped)."""
    terms = os.environ.get("PUBLIC_SCRUB_TERMS", "").split(",")
    if terms_file and terms_file.exists():
        lines = terms_file.read_text(encoding="utf-8").splitlines()
        terms.extend(line for line in lines if not line.lstrip().startswith("#"))
    return [term.strip().casefold() for term in terms if term.strip()]


def findings_for_text(text: str, forbidden_terms: list[str]) -> list[str]:
    findings: list[str] = []
    if any(
        match.group().rsplit("@", 1)[1].casefold() not in ALLOWED_EMAIL_DOMAINS
        for match in EMAIL_PATTERN.finditer(text)
    ):
        findings.append("email address")
    if PHONE_PATTERN.search(text):
        findings.append("phone number")
    if any(pattern.search(text) for pattern in SECRET_PATTERNS):
        findings.append("credential signature")

    normalized_text = text.casefold()
    findings.extend(
        f"configured personal term #{number}"  # by number: the term itself must not reach logs
        for number, term in enumerate(forbidden_terms, 1)
        if term in normalized_text
    )
    return findings


def scan(repo_root: Path, terms_file: Path | None = None) -> dict[Path, list[str]]:
    terms_file = terms_file if terms_file is not None else repo_root / DEFAULT_TERMS_FILE
    forbidden_terms = configured_terms(terms_file)
    findings: dict[Path, list[str]] = {}
    tracked = tracked_files(repo_root)
    if terms_file in tracked:
        findings[terms_file.relative_to(repo_root)] = ["the personal-terms file is tracked by git: it would publish the terms"]
    for path in tracked:
        if path == terms_file:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        matches = findings_for_text(text, forbidden_terms)
        if matches:
            findings[path.relative_to(repo_root)] = matches
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--terms-file",
        type=Path,
        default=None,
        help="Ignored local file containing one additional forbidden term per line.",
    )
    args = parser.parse_args()
    repo_root = args.repo_root.resolve()
    findings = scan(repo_root, args.terms_file)
    if not findings:
        count = len(configured_terms(args.terms_file if args.terms_file is not None else repo_root / DEFAULT_TERMS_FILE))
        print(f"Public-data scrub passed ({count} personal term{'s' if count != 1 else ''} checked).")
        if count == 0:
            print(
                f"WARNING: no personal terms are configured, so names and employers were NOT checked. "
                f"Put one per line in {DEFAULT_TERMS_FILE} (git-ignored) or set PUBLIC_SCRUB_TERMS.",
                file=sys.stderr,
            )
        return 0

    for path, matches in findings.items():
        print(f"{path}: {', '.join(matches)}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
