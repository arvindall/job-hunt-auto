"""Small, dependency-free text helpers for checking extracted values against their source."""

from __future__ import annotations

import re

# A term must not be glued to more word characters. "+" and "#" count as word characters so
# "C" does not match inside "C#" or "C++", and a hyphen followed by a letter or digit marks a
# compound ("Go-to-market", "C-level") rather than the term itself. A trailing "." is allowed so
# a term at the end of a sentence ("experience with Go.") still matches.
_BEFORE = r"(?<![A-Za-z0-9_+#])"
_AFTER = r"(?![A-Za-z0-9_+#]|-[A-Za-z0-9])"


def contains_term(text: str, term: str) -> bool:
    """True when `term` appears in `text` as a whole term, ignoring spacing between words.

    Matching is case-insensitive, except for very short Title-case names such as "Go" or "R",
    which are also ordinary words or letters ("we go live"), so they need the exact casing.
    """
    words = term.split()
    if not words:
        return False
    body = r"\s+".join(re.escape(word) for word in words)
    stripped = term.strip()
    exact_case = stripped.isalpha() and len(stripped) <= 3 and stripped.istitle()
    flags = 0 if exact_case else re.IGNORECASE
    return re.search(_BEFORE + body + _AFTER, text, flags) is not None


# A trailing scale multiplies the number: k or K, an uppercase M or B straight after the digits
# ("4.5M", "2B"), or the words thousand, million and billion after a space. A lower-case m or b is
# not a scale (metres, bytes), and "5MB" is not "5M": the scale must end the word.
_NUMBER = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?[kK]\b|[MB]\b|\s(?i:thousand|million|billion)\b)?"
)
_RANGE_SHORTHAND = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:-|\u2013|\u2014|to)\s*(\d+(?:\.\d+)?)\s?([kK]|[MB])\b"
)
_SCALES = {
    "k": 1_000.0,
    "thousand": 1_000.0,
    "m": 1_000_000.0,
    "million": 1_000_000.0,
    "b": 1_000_000_000.0,
    "billion": 1_000_000_000.0,
}


def numbers_in_text(text: str) -> set[float]:
    """Every number the text states, with thousands separators and scales expanded.

    "$140,000", "140000" and "140k" all give 140000.0; "4.5M", "4.5 million" and "4,500,000"
    all give 4500000.0, so "4.5M" and "4.5B" are different numbers. A range such as "120-150k"
    gives both 120000.0 and 150000.0. Digits glued to letters or dots ("p99", "v1.5") are ignored.
    """
    found: set[float] = set()
    for match in _NUMBER.finditer(text):
        value = float(match.group(1).replace(",", "") + (match.group(2) or ""))
        scale = (match.group(3) or "").strip().casefold()
        if scale:
            value = round(value * _SCALES[scale], 6)
        found.add(value)
    for match in _RANGE_SHORTHAND.finditer(text):
        found.add(round(float(match.group(1)) * _SCALES[match.group(3).casefold()], 6))
    return found


def number_appears(text: str, value: float, tolerance: float = 1e-6) -> bool:
    return any(abs(candidate - value) <= tolerance for candidate in numbers_in_text(text))
