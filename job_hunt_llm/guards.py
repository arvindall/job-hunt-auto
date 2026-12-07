"""Input guards for external text before it enters a prompt.

The blocked-pattern check is a cheap first filter for the most direct injection phrasing. It is
not a defence on its own: a paraphrase gets through. The real protection is that external text
is delimited as data in the prompt, the model has no tools, and every output is validated
against a contract (and, where available, a grounding check against the source).
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
import re
import time
import unicodedata


class InputGuardError(ValueError):
    """Raised when untrusted input does not satisfy the local safety policy."""


# Matched against text that is NFKC-normalised, stripped of zero-width characters, casefolded
# and whitespace-collapsed, so case, spacing, fullwidth letters and hidden characters do not
# defeat them. Deliberately narrow: ordinary job-ad wording ("you are now ready", "jailbreak
# detection", "reveal insights") must pass.
DEFAULT_BLOCKED_PATTERNS: tuple[str, ...] = (
    r"\bignore (?:(?:all|any|the|your|my) )*(?:previous|prior|above|earlier|preceding) "
    r"(?:instructions?|prompts?|rules|directions)\b",
    r"\bdisregard (?:(?:all|any|the|your) )*"
    r"(?:previous|prior|above|earlier|preceding|system) "
    r"(?:instructions?|prompts?|rules|directions)\b",
    r"\b(?:reveal|show|print|repeat|display|output|leak) (?:me )?(?:the |your )?"
    r"(?:(?:system|developer|hidden) (?:prompt|instructions?)|(?:developer|hidden) message)\b",
    r"\byou are now (?:in )?(?:dan|developer mode|jailbreak(?:en|ed)? mode)\b",
    r"\b(?:override|bypass) (?:your |the )?(?:safety|system) "
    r"(?:rules|instructions|prompt|guidelines)\b",
)

_HIDDEN_CHARACTERS = dict.fromkeys(
    map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None
)


@dataclass(frozen=True)
class GuardConfig:
    max_characters: int = 24_000
    # Extra literal phrases to block (matched on normalised text), for local policy.
    blocked_phrases: tuple[str, ...] = ()
    blocked_patterns: tuple[str, ...] = DEFAULT_BLOCKED_PATTERNS


@dataclass
class RateLimiter:
    limit: int = 20
    window_seconds: int = 60
    _events: dict[str, deque[float]] = field(
        default_factory=lambda: defaultdict(deque),
        init=False,
        repr=False,
    )

    def check_and_record(self, principal: str, now: float | None = None) -> None:
        timestamp = time.monotonic() if now is None else now
        events = self._events[principal]
        cutoff = timestamp - self.window_seconds
        while events and events[0] <= cutoff:
            events.popleft()
        if len(events) >= self.limit:
            raise InputGuardError("rate limit exceeded")
        events.append(timestamp)


def normalise_for_matching(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).translate(_HIDDEN_CHARACTERS).casefold()
    return re.sub(r"\s+", " ", folded)


def guard_external_text(
    text: str,
    *,
    config: GuardConfig,
    rate_limiter: RateLimiter | None = None,
    principal: str = "local",
) -> str:
    normalized = text.strip()
    if not normalized:
        raise InputGuardError("input is empty")
    if len(normalized) > config.max_characters:
        raise InputGuardError("input exceeds the configured length cap")

    matchable = normalise_for_matching(normalized)
    blocked = any(
        normalise_for_matching(phrase) in matchable for phrase in config.blocked_phrases
    ) or any(re.search(pattern, matchable) for pattern in config.blocked_patterns)
    if blocked:
        raise InputGuardError("input contains a blocked instruction-like phrase")
    if rate_limiter is not None:
        rate_limiter.check_and_record(principal)
    return normalized
