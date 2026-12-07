"""The candidate profile: work authorization, preferences and blocklists.

This is the owner's real situation, so the real file lives in the git-ignored
`resume-tailoring/private/profile.toml`; `resume-tailoring/examples/profile.example.toml` shows the
shape with placeholders. Work authorization is recorded per country because the finder searches
more than one, and a posting in one country says nothing about the owner's status in another.

Validation is strict: unknown keys are errors, so a typo cannot silently drop a blocklist entry.
Error messages name the key and never echo a value.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib
from typing import Any, Mapping, Sequence

from .job_record import SENIORITY_LEVELS, WORK_MODES

AUTHORIZATION_STATUSES = ("citizen", "permanent_resident", "work_permit", "needs_sponsorship")
_COUNTRY = re.compile(r"^[A-Z]{2}$")
_TOP_LEVEL = {"work_authorization", "preferences", "blocked"}
_PREFERENCES = {"work_modes", "target_seniority"}
_BLOCKED = {"companies", "title_keywords"}


class ProfileError(ValueError):
    """The profile file is malformed. Names keys and allowed values, never the owner's values."""


@dataclass(frozen=True)
class CandidateProfile:
    authorization: Mapping[str, str]  # ISO 3166 alpha-2 country code -> status
    work_modes: tuple[str, ...]
    target_seniority: tuple[str, ...]
    blocked_companies: tuple[str, ...]
    blocked_title_keywords: tuple[str, ...]

    def status_for(self, country: str) -> str | None:
        """The owner's authorization status in a country, or None when none is recorded."""
        return self.authorization.get(country.upper())


def _table(data: Mapping[str, Any], key: str, path: str, *, required: bool) -> Mapping[str, Any]:
    value = data.get(key)
    if value is None:
        if required:
            raise ProfileError(f"{path}: this table is required")
        return {}
    if not isinstance(value, dict):
        raise ProfileError(f"{path}: must be a table")
    return value


def _reject_unknown(table: Mapping[str, Any], allowed: set[str], path: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ProfileError(f"{path}: unknown key {unknown[0]!r}; allowed keys: {', '.join(sorted(allowed))}")


def _strings(
    table: Mapping[str, Any],
    key: str,
    path: str,
    *,
    allowed: Sequence[str] | None = None,
    required: bool = False,
) -> tuple[str, ...]:
    if key not in table:
        if required:
            raise ProfileError(f"{path}.{key}: this key is required")
        return ()
    value = table[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ProfileError(f"{path}.{key}: must be a list of strings")
    items = tuple(item.strip() for item in value)
    if any(not item for item in items):
        raise ProfileError(f"{path}.{key}: must not contain an empty string")
    if required and not items:
        raise ProfileError(f"{path}.{key}: must not be empty")
    if len({item.casefold() for item in items}) != len(items):
        raise ProfileError(f"{path}.{key}: must not repeat an entry")
    if allowed is not None and any(item not in allowed for item in items):
        raise ProfileError(f"{path}.{key}: every entry must be one of: {', '.join(allowed)}")
    return items


def parse_profile(text: str) -> CandidateProfile:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ProfileError(f"profile is not valid TOML: {error}") from None
    _reject_unknown(data, _TOP_LEVEL, "profile")

    authorization_table = _table(data, "work_authorization", "work_authorization", required=True)
    if not authorization_table:
        raise ProfileError("work_authorization: record at least one country")
    authorization: dict[str, str] = {}
    for country, status in authorization_table.items():
        if not _COUNTRY.match(country):
            raise ProfileError("work_authorization: keys must be two-letter uppercase country codes")
        if status not in AUTHORIZATION_STATUSES:
            raise ProfileError(
                f"work_authorization.{country}: status must be one of: {', '.join(AUTHORIZATION_STATUSES)}"
            )
        authorization[country] = status

    preferences = _table(data, "preferences", "preferences", required=True)
    _reject_unknown(preferences, _PREFERENCES, "preferences")
    blocked = _table(data, "blocked", "blocked", required=False)
    _reject_unknown(blocked, _BLOCKED, "blocked")

    return CandidateProfile(
        authorization=dict(sorted(authorization.items())),
        work_modes=_strings(preferences, "work_modes", "preferences", allowed=WORK_MODES, required=True),
        target_seniority=_strings(
            preferences, "target_seniority", "preferences", allowed=SENIORITY_LEVELS, required=True
        ),
        blocked_companies=_strings(blocked, "companies", "blocked"),
        blocked_title_keywords=_strings(blocked, "title_keywords", "blocked"),
    )


def load_profile(path: Path) -> CandidateProfile:
    return parse_profile(path.read_text(encoding="utf-8"))
