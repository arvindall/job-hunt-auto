"""Fail when tracked text appears to include personal data or credential signatures.

Personal terms (your name, past employers, anything that must never be public) come from the
git-ignored file `public-scrub-terms.local.txt` in the repository root, one per line, and from the
comma-separated `PUBLIC_SCRUB_TERMS` variable. Without either, only emails, phone numbers and
credential shapes are checked, and the scan says so. A finding names the term by number, never by
text, so a name does not end up in terminal output or logs. The terms file must never be tracked.

A plain line matches anywhere, even inside a longer word, so a short term floods the scan with false
alarms. Write such a term as `word:<term>` to match it only as a whole word, in any case (nothing but
a non-word character on each side, so `word:ant` matches "Ant" and "ant-farm" but not "pantry").
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

EMAIL_PATTERN = re.compile(r"(?<![\w@])[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+")
PHONE_PATTERN = re.compile(
    r"(?<![\w+])(?:\+?1[-.\s]?)?(?:\(?[2-9]\d{2}\)?[-.\s]?)\d{3}[-.\s]\d{4}(?!\w)"
)
ALLOWED_EMAIL_DOMAINS = {"warp.dev"}
DEFAULT_TERMS_FILE = "public-scrub-terms.local.txt"
WORD_PREFIX = "word:"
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


def normalise_term(term: str) -> str | None:
    """One configured line as it is matched: casefolded, or None when there is nothing to match.

    `word:<term>` (the prefix in any case, optional spaces after it) keeps the prefix and casefolds the
    word. A `word:` with no word is dropped, never matched: an empty pattern would match every file.
    """
    term = term.strip()
    if term[: len(WORD_PREFIX)].casefold() == WORD_PREFIX:
        word = term[len(WORD_PREFIX) :].strip().casefold()
        return WORD_PREFIX + word if word else None
    return term.casefold() or None


@lru_cache(maxsize=None)
def _whole_word(word: str) -> re.Pattern[str]:
    # Whole word: no letter, digit or underscore directly before or after (the word itself is literal).
    return re.compile(rf"(?<!\w){re.escape(word)}(?!\w)")


def term_matches(term: str, normalized_text: str) -> bool:
    """`term` is a normalised line; `normalized_text` is already casefolded."""
    if term.startswith(WORD_PREFIX):
        return _whole_word(term[len(WORD_PREFIX) :]).search(normalized_text) is not None
    return term in normalized_text


def configured_terms(terms_file: Path | None) -> list[str]:
    """Terms from PUBLIC_SCRUB_TERMS and from the file (blank lines and # comments are skipped)."""
    terms = os.environ.get("PUBLIC_SCRUB_TERMS", "").split(",")
    if terms_file and terms_file.exists():
        lines = terms_file.read_text(encoding="utf-8").splitlines()
        terms.extend(line for line in lines if not line.lstrip().startswith("#"))
    return [term for term in map(normalise_term, terms) if term]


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
        if term_matches(term, normalized_text)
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
        help="Ignored local file containing one additional forbidden term per line (`word:<term>` matches whole words only).",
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
