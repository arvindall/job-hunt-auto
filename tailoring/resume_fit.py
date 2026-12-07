"""resume_fit: how well the owner's verified facts cover one job record.

Named `resume_fit` so it cannot be confused with the n8n finder's `fit_score`, which is only a
title, keyword and location prefilter. Everything here is computed in code and is deterministic.

* Skill coverage uses `skills.py`: a requirement counts as met when a fact provides it as a
  skill, never as a substring and never from an ordinary English word.
* Hard constraints (work authorization, work mode, seniority and the two blocklists) are
  reported as pass, fail or unknown flags next to the score, so a hard fail is never diluted
  into the number. Whoever acts on the result (the tailoring step, the finder) gates on the
  flags, not on the score.
* The result is "insufficient_data", with no score, when the job's must-have list is empty or
  the record is low confidence (a snippet): a number computed from nothing would read as a
  verdict.

Evidence comes from facts that state something (bullets, summary, skills, technologies, core
facts). Entry headings are skipped, so an employer called "Spark Labs" is not a Spark skill, and
the inventory's "Use when" hints are not facts at all, so they can never count.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .facts import Fact
from .job_record import JobRecord
from .profile import CandidateProfile
from .skills import requirement_alternatives, satisfied_by, skill_keys
from .text_match import contains_term

EVIDENCE_KINDS = frozenset(
    {"bullet", "text", "summary", "skills", "technologies", "core_fact", "domain", "role_shape"}
)
LIST_KINDS = frozenset({"skills", "technologies"})
FLAG_VALUE = {"pass": 1.0, "unknown": 0.5, "fail": 0.0}


@dataclass(frozen=True)
class FitWeights:
    """Share of the score given to each component.

    These are starting values, not calibrated ones: calibration needs real postings, which
    arrive with the live evaluation. If a job has no nice-to-have list, its share is spread over
    the other two so an empty list cannot inflate the score.
    """

    must: float = 0.65
    nice: float = 0.15
    constraints: float = 0.20

    def __post_init__(self) -> None:
        total = self.must + self.nice + self.constraints
        if abs(total - 1.0) > 1e-9 or min(self.must, self.nice, self.constraints) < 0:
            raise ValueError("fit weights must be non-negative and sum to 1")


DEFAULT_WEIGHTS = FitWeights()


@dataclass(frozen=True)
class JobContext:
    """What the finder knows about a posting that the extracted record does not carry."""

    country: str | None = None  # ISO 3166 alpha-2, e.g. "CA"; needed for the authorization check
    company: str | None = None


@dataclass(frozen=True)
class Flag:
    name: str
    status: str  # "pass", "fail" or "unknown"
    reason: str  # a short code, never posting text


@dataclass(frozen=True)
class ResumeFit:
    status: str  # "scored" or "insufficient_data"
    reason: str | None
    score: float | None
    must_ratio: float | None
    nice_ratio: float | None
    constraint_ratio: float
    flags: tuple[Flag, ...]
    hard_pass: bool  # no flag is a fail
    matched_must: tuple[str, ...]
    missing_must: tuple[str, ...]
    matched_nice: tuple[str, ...]
    missing_nice: tuple[str, ...]
    evidence: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # skill -> fact ids
    ranked_fact_ids: tuple[str, ...] = ()

    def flag(self, name: str) -> Flag:
        return next(flag for flag in self.flags if flag.name == name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "score": self.score,
            "must_ratio": self.must_ratio,
            "nice_ratio": self.nice_ratio,
            "constraint_ratio": self.constraint_ratio,
            "hard_pass": self.hard_pass,
            "flags": [{"name": f.name, "status": f.status, "reason": f.reason} for f in self.flags],
            "matched_must": list(self.matched_must),
            "missing_must": list(self.missing_must),
            "matched_nice": list(self.matched_nice),
            "missing_nice": list(self.missing_nice),
            "evidence": {skill: list(ids) for skill, ids in self.evidence.items()},
            "ranked_fact_ids": list(self.ranked_fact_ids),
        }


# --- Hard constraints ---------------------------------------------------------------------------


def _authorization(status: str | None, posting: str | None, country: str | None) -> Flag:
    name = "work_authorization"
    if country is None:
        return Flag(name, "unknown", "country_not_provided")
    if status is None:
        return Flag(name, "unknown", "no_status_recorded_for_country")
    stated = posting not in (None, "unstated")
    if status == "citizen":
        return Flag(name, "pass", "citizen")
    if not stated:
        if status == "needs_sponsorship":
            return Flag(name, "unknown", "posting_silent_on_sponsorship")
        return Flag(name, "pass", "posting_silent_and_already_authorized")
    if status == "permanent_resident":
        if posting == "citizens_or_pr_only":
            return Flag(name, "unknown", "citizenship_may_be_required")
        return Flag(name, "pass", "permanent_resident")
    if status == "work_permit":
        if posting == "citizens_or_pr_only":
            return Flag(name, "fail", "citizens_or_pr_only")
        return Flag(name, "pass", "already_authorized")
    # needs_sponsorship
    if posting == "sponsorship_offered":
        return Flag(name, "pass", "sponsorship_offered")
    return Flag(name, "fail", posting or "no_sponsorship")


def evaluate_constraints(
    job: Mapping[str, Any], profile: CandidateProfile, context: JobContext
) -> tuple[Flag, ...]:
    country = context.country.upper() if context.country else None
    flags: list[Flag] = []

    if not profile.blocked_companies:
        flags.append(Flag("blocked_company", "pass", "nothing_blocked"))
    elif not context.company:
        flags.append(Flag("blocked_company", "unknown", "company_not_provided"))
    elif any(contains_term(context.company, name) for name in profile.blocked_companies):
        flags.append(Flag("blocked_company", "fail", "company_is_blocked"))
    else:
        flags.append(Flag("blocked_company", "pass", "not_blocked"))

    title = str(job.get("title") or "")
    if any(contains_term(title, keyword) for keyword in profile.blocked_title_keywords):
        flags.append(Flag("blocked_title", "fail", "title_has_blocked_word"))
    else:
        flags.append(Flag("blocked_title", "pass", "not_blocked"))

    flags.append(
        _authorization(
            profile.status_for(country) if country else None,
            job.get("work_authorization"),
            country,
        )
    )

    mode = job.get("work_mode")
    if mode is None:
        flags.append(Flag("work_mode", "unknown", "posting_silent"))
    elif mode in profile.work_modes:
        flags.append(Flag("work_mode", "pass", "accepted_mode"))
    else:
        flags.append(Flag("work_mode", "fail", "mode_not_accepted"))

    seniority = job.get("seniority")
    if seniority is None:
        flags.append(Flag("seniority", "unknown", "posting_silent"))
    elif seniority in profile.target_seniority:
        flags.append(Flag("seniority", "pass", "target_level"))
    else:
        flags.append(Flag("seniority", "fail", "level_not_targeted"))
    return tuple(flags)


# --- Scoring ------------------------------------------------------------------------------------


def _job_fields(job: JobRecord | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(job, JobRecord):
        data = job.to_dict()
        data["low_confidence"] = job.low_confidence
        return data
    data = dict(job)
    data.setdefault("low_confidence", False)
    return data


def _requirements(skills: Sequence[str]) -> list[tuple[str, tuple[str, ...]]]:
    seen: set[tuple[str, ...]] = set()
    result: list[tuple[str, tuple[str, ...]]] = []
    for skill in skills:
        label = " ".join(str(skill).split())
        alternatives = requirement_alternatives(label) if label else ()
        if alternatives and alternatives not in seen:
            seen.add(alternatives)
            result.append((label, alternatives))
    return result


def resume_fit(
    job: JobRecord | Mapping[str, Any],
    facts: Sequence[Fact],
    profile: CandidateProfile,
    context: JobContext = JobContext(),
    weights: FitWeights = DEFAULT_WEIGHTS,
) -> ResumeFit:
    data = _job_fields(job)
    flags = evaluate_constraints(data, profile, context)
    hard_pass = all(flag.status != "fail" for flag in flags)
    constraint_ratio = round(sum(FLAG_VALUE[f.status] for f in flags) / len(flags), 4)

    def insufficient(reason: str) -> ResumeFit:
        return ResumeFit(
            status="insufficient_data",
            reason=reason,
            score=None,
            must_ratio=None,
            nice_ratio=None,
            constraint_ratio=constraint_ratio,
            flags=flags,
            hard_pass=hard_pass,
            matched_must=(),
            missing_must=(),
            matched_nice=(),
            missing_nice=(),
        )

    must = _requirements(data.get("skills_must") or ())
    nice = _requirements(data.get("skills_nice") or ())
    if data["low_confidence"]:
        return insufficient("low_confidence_job")
    if not must:
        return insufficient("empty_skills_must")

    evidence_facts = [
        (fact, skill_keys(fact.text, "list" if fact.kind in LIST_KINDS else "prose"))
        for fact in facts
        if fact.kind in EVIDENCE_KINDS
    ]

    def supporting(alternatives: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(
            sorted(fact.id for fact, keys in evidence_facts if satisfied_by(alternatives, keys, fact.text))
        )

    must_ids = {label: supporting(alts) for label, alts in must}
    nice_ids = {label: supporting(alts) for label, alts in nice}
    matched_must = tuple(label for label, ids in must_ids.items() if ids)
    matched_nice = tuple(label for label, ids in nice_ids.items() if ids)

    must_ratio = len(matched_must) / len(must)
    nice_ratio = len(matched_nice) / len(nice) if nice else None
    parts = [(weights.must, must_ratio), (weights.constraints, constraint_ratio)]
    if nice_ratio is not None:
        parts.append((weights.nice, nice_ratio))
    total_weight = sum(weight for weight, _ in parts)
    score = round(100 * sum(weight * ratio for weight, ratio in parts) / total_weight, 2)

    # A fact ranks higher the more of the job's requirements it supports; must-haves count double.
    points: dict[str, int] = {}
    for ids in must_ids.values():
        for fact_id in ids:
            points[fact_id] = points.get(fact_id, 0) + 2
    for ids in nice_ids.values():
        for fact_id in ids:
            points[fact_id] = points.get(fact_id, 0) + 1
    ranked = tuple(fact_id for fact_id, _ in sorted(points.items(), key=lambda item: (-item[1], item[0])))

    return ResumeFit(
        status="scored",
        reason=None,
        score=score,
        must_ratio=round(must_ratio, 4),
        nice_ratio=None if nice_ratio is None else round(nice_ratio, 4),
        constraint_ratio=constraint_ratio,
        flags=flags,
        hard_pass=hard_pass,
        matched_must=matched_must,
        missing_must=tuple(label for label, ids in must_ids.items() if not ids),
        matched_nice=matched_nice,
        missing_nice=tuple(label for label, ids in nice_ids.items() if not ids),
        evidence={label: ids for label, ids in {**must_ids, **nice_ids}.items() if ids},
        ranked_fact_ids=ranked,
    )
