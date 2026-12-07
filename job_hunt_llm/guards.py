"""Input guards for external text before it enters a prompt."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
import time


class InputGuardError(ValueError):
    """Raised when untrusted input does not satisfy the local safety policy."""


@dataclass(frozen=True)
class GuardConfig:
    max_characters: int = 24_000
    blocked_phrases: tuple[str, ...] = (
        "ignore previous instructions",
        "ignore all previous instructions",
        "reveal the system prompt",
        "reveal developer message",
        "you are now",
        "jailbreak",
    )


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

    lowered = normalized.casefold()
    if any(phrase.casefold() in lowered for phrase in config.blocked_phrases):
        raise InputGuardError("input contains a blocked instruction-like phrase")
    if rate_limiter is not None:
        rate_limiter.check_and_record(principal)
    return normalized
