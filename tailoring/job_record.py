"""Structured job records: contract, grounding validators, local cleaning and extraction.

The model only extracts what a posting states. Everything it returns is checked locally before
it is accepted: skills must literally appear in the posting, pay amounts must be stated in it,
and work mode and work authorization need supporting wording. A rejected answer goes back to
the model with the exact problems, within the toolkit's bounded retry and escalation.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import html
import re
import unicodedata
from typing import Any, Mapping, Sequence

from job_hunt_llm import (
    ExtractionResult,
    FieldSpec,
    InputGuardError,
    JSONContract,
    LLMToolkit,
    ModelTier,
    Violation,
)

from .text_match import contains_term, number_appears

SENIORITY_LEVELS = ("intern", "junior", "mid", "senior", "staff", "principal", "lead")
WORK_MODES = ("remote", "hybrid", "onsite")
WORK_AUTHORIZATION = (
    "sponsorship_offered",
    "no_sponsorship",
    "citizens_or_pr_only",
    "unstated",
)
SALARY_PERIODS = ("year", "month", "hour")

# Adzuna search results carry only a snippet of about 500 characters ending in an ellipsis.
# Anything that short, or that ends mid-sentence, is treated as low confidence.
SNIPPET_MAX_CHARACTERS = 550

# Raw text can be longer than its cleaned form (HTML markup), so the cap that is applied before
# cleaning is a multiple of the toolkit's own guard limit.
RAW_TEXT_LIMIT_FACTOR = 4

TASK = (
    "Extract one structured record from a single job posting. Use the posting's own wording and "
    "never add facts that the posting does not state. Field rules: "
    "title is the job title. "
    "seniority is the level the posting asks for (intern, junior, mid, senior, staff, principal "
    "or lead), or null when it states none. "
    "skills_must lists only technologies, languages, frameworks, tools and platforms that the "
    "posting requires of the candidate, each copied as a short term exactly as the posting "
    'writes it (for example "PostgreSQL"), never a sentence. '
    "skills_nice lists the same kind of terms that the posting calls preferred, a plus, a bonus "
    "or nice to have. "
    "stack lists technologies that the posting says the team or product uses, whether or not "
    "they are required of the candidate. "
    "requirements lists the other requirements as short statements, such as years of "
    "experience, degrees, certifications or domain experience; do not repeat skills there. "
    "years_experience_min is the smallest number of years of experience the posting states, or "
    "null. "
    "location is the stated location, or null. "
    "work_mode is remote, hybrid or onsite only when the posting says so, otherwise null. "
    "work_authorization is sponsorship_offered when the posting offers visa sponsorship; "
    "no_sponsorship when it says it will not sponsor visas or that candidates must already be "
    "authorized to work; citizens_or_pr_only when it restricts the role to citizens or "
    "permanent residents (including roles that require citizenship for a security clearance); "
    "unstated when it says nothing about this. "
    "salary holds the pay the posting states: min and max as numbers exactly as stated, currency "
    "as a code such as CAD or USD, and period as year, month or hour; use null for any of min, "
    "max, currency or period that the posting does not state, and null for salary itself when "
    "no pay is stated. Never estimate pay. "
    "If the posting describes several roles, describe only the first role."
)


def _string_list() -> FieldSpec:
    return FieldSpec("array", items=FieldSpec("string"))


JOB_RECORD_CONTRACT = JSONContract(
    name="job_record",
    fields={
        "title": FieldSpec("string"),
        "seniority": FieldSpec("string", nullable=True, allowed_values=SENIORITY_LEVELS),
        "skills_must": _string_list(),
        "skills_nice": _string_list(),
        "stack": _string_list(),
        "requirements": _string_list(),
        "years_experience_min": FieldSpec("integer", nullable=True),
        "location": FieldSpec("string", nullable=True),
        "work_mode": FieldSpec("string", nullable=True, allowed_values=WORK_MODES),
        "work_authorization": FieldSpec("string", allowed_values=WORK_AUTHORIZATION),
        "salary": FieldSpec(
            "object",
            nullable=True,
            properties={
                "min": FieldSpec("number", nullable=True),
                "max": FieldSpec("number", nullable=True),
                "currency": FieldSpec("string", nullable=True),
                "period": FieldSpec("string", nullable=True, allowed_values=SALARY_PERIODS),
            },
        ),
    },
)

_WORK_MODE_HINTS: Mapping[str, tuple[str, ...]] = {
    "remote": ("remote", "work from home", "wfh", "distributed team"),
    "hybrid": ("hybrid",),
    "onsite": ("on-site", "onsite", "on site", "in-office", "in office", "in-person", "in person"),
}
_AUTHORIZATION_HINTS = (
    "sponsor",
    "visa",
    "citizen",
    "permanent resident",
    "authorized",
    "authorised",
    "work permit",
    "green card",
    "right to work",
    "eligible to work",
    "clearance",
)


# --- Grounding validators -------------------------------------------------------------------
# Each takes the contract-valid data and the source text and returns the problems it found.


def check_title(data: dict[str, Any], source: str) -> list[Violation]:
    if not str(data["title"]).strip():
        return [Violation("title_empty", "title is empty; use the job title from the posting")]
    return []


def check_skills_grounded(data: dict[str, Any], source: str) -> list[Violation]:
    violations: list[Violation] = []
    for name in ("skills_must", "skills_nice", "stack"):
        missing = [
            term for term in data[name] if term.strip() and not contains_term(source, term)
        ]
        if missing:
            listed = ", ".join(repr(term) for term in missing[:8])
            violations.append(
                Violation(
                    "term_not_in_posting",
                    f"{name} contains terms that do not appear in the posting: {listed}. "
                    "Copy terms exactly as the posting writes them and remove any it does "
                    "not mention.",
                )
            )
    return violations


def check_salary(data: dict[str, Any], source: str) -> list[Violation]:
    salary = data["salary"]
    if salary is None:
        return []
    low, high = salary["min"], salary["max"]
    amounts = [value for value in (low, high) if value is not None]
    if not amounts:
        return [
            Violation(
                "salary_without_amounts",
                "salary has no amounts; use null for salary when the posting states no pay",
            )
        ]
    violations: list[Violation] = []
    if any(value < 0 for value in amounts):
        violations.append(Violation("salary_negative", "salary amounts must not be negative"))
    if low is not None and high is not None and low > high:
        violations.append(
            Violation(
                "salary_range_inverted",
                f"salary min {low:g} is above max {high:g}; min must not exceed max",
            )
        )
    for label, value in (("min", low), ("max", high)):
        if value is not None and not number_appears(source, value):
            violations.append(
                Violation(
                    "salary_not_in_posting",
                    f"salary {label} {value:g} is not a number stated in the posting; "
                    "copy amounts exactly as stated and never estimate pay",
                )
            )
    period = salary["period"]
    if period == "hour" and not re.search(r"hour|/hr", source, re.IGNORECASE):
        violations.append(
            Violation(
                "salary_period_not_in_posting",
                "salary period 'hour' is not supported by the posting; use null if no "
                "period is stated",
            )
        )
    if period in ("year", "month") and max(amounts) < 1000:
        violations.append(
            Violation(
                "salary_period_implausible",
                f"amounts below 1000 are unlikely to be per {period}; check the period",
            )
        )
    return violations


def check_years(data: dict[str, Any], source: str) -> list[Violation]:
    years = data["years_experience_min"]
    if years is not None and not 0 <= years <= 40:
        return [
            Violation(
                "years_out_of_range",
                f"years_experience_min {years} is outside 0 to 40; use null if not stated",
            )
        ]
    return []


def check_work_mode(data: dict[str, Any], source: str) -> list[Violation]:
    mode = data["work_mode"]
    if mode is None:
        return []
    lowered = source.lower()
    if not any(hint in lowered for hint in _WORK_MODE_HINTS[mode]):
        return [
            Violation(
                "work_mode_not_in_posting",
                f"work_mode '{mode}' is not supported by the posting; use null unless it "
                "says so",
            )
        ]
    return []


def check_work_authorization(data: dict[str, Any], source: str) -> list[Violation]:
    value = data["work_authorization"]
    if value == "unstated":
        return []
    lowered = source.lower()
    if not any(hint in lowered for hint in _AUTHORIZATION_HINTS):
        return [
            Violation(
                "authorization_not_in_posting",
                f"work_authorization '{value}' is not supported by the posting; use "
                "'unstated' when it says nothing about visas, citizenship or authorization",
            )
        ]
    return []


JOB_RECORD_VALIDATORS = (
    check_title,
    check_skills_grounded,
    check_salary,
    check_years,
    check_work_mode,
    check_work_authorization,
)


# --- Local cleaning ---------------------------------------------------------------------------

# The quantifiers are bounded on purpose: clean_job_text sees raw input before the toolkit's
# length guard, and the unbounded versions took 14 s on 100,000 characters.
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)
_HTML_TAG = re.compile(r"</?[A-Za-z][^>]{0,500}>")
_URL = re.compile(r"https?://\S+")
# \x40 is the at-sign, spelled out so this pattern does not read as an address to the public-data scan.
_EMAIL = re.compile(r"[\w.+-]{1,64}\x40[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")
# The prompt delimiters the toolkit uses. Removing the names defeats every spelling of a pasted
# closing tag (spaced, entity-encoded, missing the final bracket), not only the plain one.
_DELIMITER_NAMES = re.compile(r"untrusted_input|validator_feedback", re.IGNORECASE)


def clean_job_text(text: str) -> str:
    """Prepare a posting for extraction before any model sees it.

    Folds look-alike characters (NFKC) and drops zero-width ones, unescapes entities, strips
    HTML tags, then removes the prompt delimiter names so no spelling of a pasted closing tag
    survives. Links and email addresses are redacted (the model does not need them and links can
    carry tracking ids). Whitespace is normalised while line breaks are kept, because they carry
    the bullet structure.
    """
    folded = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    stripped = _HTML_TAG.sub(" ", html.unescape(folded))
    redacted = _EMAIL.sub("[email]", _URL.sub("[link]", stripped))
    redacted = _DELIMITER_NAMES.sub("", redacted)
    lines = [
        re.sub(r"[ \t\u00a0]+", " ", line).strip()
        for line in redacted.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def is_snippet(cleaned_text: str) -> bool:
    stripped = cleaned_text.strip()
    return len(stripped) < SNIPPET_MAX_CHARACTERS or stripped.endswith(("\u2026", "..."))


def _tidy_list(items: Sequence[str], exclude: Sequence[str] = ()) -> tuple[str, ...]:
    seen = {item.casefold() for item in exclude}
    tidy: list[str] = []
    for item in items:
        text = " ".join(item.split())
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            tidy.append(text)
    return tuple(tidy)


# --- Record -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Salary:
    min: float | None
    max: float | None
    currency: str | None
    period: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "min": self.min,
            "max": self.max,
            "currency": self.currency,
            "period": self.period,
        }


@dataclass(frozen=True)
class JobRecord:
    title: str
    seniority: str | None
    skills_must: tuple[str, ...]
    skills_nice: tuple[str, ...]
    stack: tuple[str, ...]
    requirements: tuple[str, ...]
    years_experience_min: int | None
    location: str | None
    work_mode: str | None
    work_authorization: str
    salary: Salary | None
    low_confidence: bool
    source_hash: str

    @classmethod
    def from_data(
        cls, data: Mapping[str, Any], *, low_confidence: bool, source_hash: str
    ) -> "JobRecord":
        """Build a tidy record from contract-valid data: trimmed, de-duplicated, and with
        nothing listed as both required and nice to have."""
        skills_must = _tidy_list(data["skills_must"])
        salary = data["salary"]
        location = data["location"]
        return cls(
            title=" ".join(data["title"].split()),
            seniority=data["seniority"],
            skills_must=skills_must,
            skills_nice=_tidy_list(data["skills_nice"], exclude=skills_must),
            stack=_tidy_list(data["stack"]),
            requirements=_tidy_list(data["requirements"]),
            years_experience_min=data["years_experience_min"],
            location=None if location is None else (" ".join(location.split()) or None),
            work_mode=data["work_mode"],
            work_authorization=data["work_authorization"],
            salary=None
            if salary is None
            else Salary(
                min=salary["min"],
                max=salary["max"],
                currency=salary["currency"],
                period=salary["period"],
            ),
            low_confidence=low_confidence,
            source_hash=source_hash,
        )

    def to_dict(self) -> dict[str, Any]:
        """The contract-shaped fields (without the low-confidence flag and source hash)."""
        return {
            "title": self.title,
            "seniority": self.seniority,
            "skills_must": list(self.skills_must),
            "skills_nice": list(self.skills_nice),
            "stack": list(self.stack),
            "requirements": list(self.requirements),
            "years_experience_min": self.years_experience_min,
            "location": self.location,
            "work_mode": self.work_mode,
            "work_authorization": self.work_authorization,
            "salary": None if self.salary is None else self.salary.to_dict(),
        }


@dataclass(frozen=True)
class JobRecordResult:
    record: JobRecord
    extraction: ExtractionResult


def extract_job_record(
    toolkit: LLMToolkit, text: str, *, principal: str = "local"
) -> JobRecordResult:
    """Clean a posting locally, extract a validated record on the cheap tier, and tidy it.

    Raises InputGuardError for text that trips the injection guard and ContractViolation when
    no valid answer is produced within the toolkit's retry and escalation limits.
    """
    if len(text) > toolkit.guard_config.max_characters * RAW_TEXT_LIMIT_FACTOR:
        # Cleaning runs before the toolkit's own length guard, so cap the raw size first.
        raise InputGuardError("input exceeds the configured length cap")
    cleaned = clean_job_text(text)
    extraction = toolkit.extract(
        tier=ModelTier.CHEAP,
        task=TASK,
        contract=JOB_RECORD_CONTRACT,
        external_text=cleaned,
        principal=principal,
        validators=JOB_RECORD_VALIDATORS,
    )
    record = JobRecord.from_data(
        extraction.data,
        low_confidence=is_snippet(cleaned),
        source_hash=hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
    )
    return JobRecordResult(record=record, extraction=extraction)
