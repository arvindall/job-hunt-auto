"""Base tokenizer and number derivation for source facts.

Tokens and numbers are always derived from text by these functions, never typed by hand. Step
2.4 extends this with slash expansion, an alias table and a policy for English words that are
also technology names; until then "c/c++" stays one token. A stored facts file records the
derivation version, so changing the rules makes old files fail loudly instead of drifting.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from .text_match import numbers_in_text

# Bump when tokenize() or derive_numbers() change, so stored derived fields are regenerated.
# v2: numbers with an M or B scale, or the words thousand, million and billion, are expanded.
TOKEN_DERIVATION = "tokens-v2"

# A token is a run of letters and digits that may carry + and # (C++, C#), may be joined by
# . / _ ' - (Node.js, CI/CD, front-end), or may start with a dot (.NET).
_TOKEN = re.compile(
    r"[a-z0-9][a-z0-9+#]*(?:[./_'\u2019-][a-z0-9+#]+)*|\.[a-z][a-z0-9+#]*"
)


def tokenize(text: str) -> tuple[str, ...]:
    """Sorted unique tokens that contain at least one letter, casefolded.

    Pure numbers and measurements ("99.9", "5+") are excluded here; numbers are derived
    separately by derive_numbers().
    """
    found = {token for token in _TOKEN.findall(text.casefold()) if any(c.isalpha() for c in token)}
    return tuple(sorted(found))


def derive_numbers(text: str) -> tuple[float, ...]:
    """Sorted unique numbers stated in the text ("10K" and "10,000" both give 10000.0)."""
    return tuple(sorted(numbers_in_text(text)))


@dataclass(frozen=True)
class SurfaceToken:
    surface: str  # exactly as written, so capitalisation survives
    start: int
    end: int


_SURFACE = re.compile(_TOKEN.pattern, re.IGNORECASE)


def surface_tokens(text: str) -> list[SurfaceToken]:
    """The same tokens as `tokenize`, in order, as written and with their positions.

    Matching that depends on capitalisation or on neighbouring words (the ambiguous-word policy
    in `skills.py`) needs this; it does not change `tokenize`, so stored facts stay valid.
    """
    return [SurfaceToken(m.group(), m.start(), m.end()) for m in _SURFACE.finditer(text)]
