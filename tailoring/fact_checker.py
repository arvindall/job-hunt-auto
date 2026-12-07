"""Check tailored resume output against the owner's verified facts.

The model rewrites; this module decides whether a rewrite may be used. Every rule is plain code
and every failure is a `Violation` with a stable code, ready to feed the next retry.

Per experience bullet (the strictest scope, so a figure cannot travel between jobs):

* It cites facts by id, all from exactly one job. Facts with no employer link (the project
  inventory, the summary, the skills lines) cannot back a job bullet.
* Its employer, role and date range equal that job's.
* Every number comes from the cited facts, never from elsewhere in the resume. `10K`,
  `10,000` and `4.5 million` are the same figure and `4.5M` is not `4.5B`. Years are checked
  against the job's dates instead, and version or label numbers ("Python 3", "HTTP 200",
  "Phase 2") are not metrics.
* Technologies it names exist somewhere in the facts. Ambiguous words follow the policy in
  `skills.py`, so "react to incidents" passes and an unsupported React does not.
* An employer-like name that is not in the facts is flagged.

The summary and the skills line are checked against the whole inventory, because they draw on
everything. Violation messages name the offending value and, where useful, what the facts allow.
They go back to the model, never to the ledger (the toolkit records codes only).

Known limits: a bare year-like number such as "2000 users" is read as a year; a number directly
after a technology name ("Redis 10") is read as a version; technologies the checker has never
heard of are caught only when they look like technology names (CamelCase, letters with digits).
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Mapping, Sequence

from job_hunt_llm import ContractViolation, FieldSpec, JSONContract, Violation

from .facts import Entry, Fact, parse_dates, split_items
from .resume_fit import EVIDENCE_KINDS, LIST_KINDS
from .skills import (
    ALIASES,
    AMBIGUOUS_WORDS,
    KNOWN_TECH,
    LIST_ONLY_ALIASES,
    PHRASE_ALIASES,
    requirement_alternatives,
    satisfied_by,
    skill_keys,
)
from .text_match import numbers_in_text
from .tokens import surface_tokens

TAILORED_CONTRACT = JSONContract(
    name="tailored_resume",
    fields={
        "summary": FieldSpec("string"),
        "experience_bullets": FieldSpec(
            "array",
            items=FieldSpec(
                "object",
                properties={
                    "employer": FieldSpec("string"),
                    "role": FieldSpec("string"),
                    "date_range": FieldSpec("string"),
                    "bullet_text": FieldSpec("string"),
                    "cited_fact_ids": FieldSpec("array", items=FieldSpec("string")),
                },
            ),
        ),
        "skills_line": FieldSpec("string"),
    },
)

# Technologies the checker recognises by name, beyond the ones in the facts and the job posting.
# Words that are also ordinary English (express, spring, shell, vault, lambda, jest, helm...) are
# left out on purpose: "express interest" must not read as an unsupported technology. The
# ambiguous words that are in skills.AMBIGUOUS_WORDS are handled by that policy instead.
COMMON_TECH = frozenset(
    """python java javascript typescript c# c++ f# go rust kotlin scala php ruby swift r matlab perl
    bash sql plsql haskell elixir erlang clojure dart lua cobol fortran
    postgresql mysql mariadb mongodb redis elasticsearch cassandra dynamodb snowflake bigquery
    oracle sqlite neo4j couchbase kafka rabbitmq activemq spark hadoop airflow dbt flink
    pandas numpy aws azure gcp s3 ec2 kubernetes docker terraform ansible jenkins
    git github gitlab bitbucket linux nginx tomcat react angular vue svelte nextjs nodejs
    django flask fastapi rails laravel .net graphql grpc jquery redux webpack
    pytorch tensorflow keras scikit-learn langchain prometheus grafana datadog splunk
    pytest junit selenium cypress jira confluence tableau powerbi hibernate
    mybatis istio openshift cloudformation ios android""".split()
) | KNOWN_TECH | frozenset(ALIASES.values()) | frozenset(LIST_ONLY_ALIASES.values()) | frozenset(PHRASE_ALIASES.values())
_VETTED_AMBIGUOUS = frozenset({"go", "react", "spark", "nodejs", "swift", "ruby", "r", "c"})
assert {ALIASES.get(w, w) for w in AMBIGUOUS_WORDS} == _VETTED_AMBIGUOUS

# Ordinary capitalised words that are not an organisation, in "worked with Product Managers".
COMMON_CAPS = frozenset(
    """product design engineering marketing sales support operations finance data security platform
    infrastructure management managers manager engineers engineer teams team stakeholders developers
    developer designers analysts leadership executive customers customer business technical
    cross-functional senior junior staff principal lead""".split()
)
STRICT_ORG_SUFFIXES = frozenset(
    "inc corp corporation llc ltd limited gmbh labs technologies analytics solutions holdings "
    "industries university college institute bank partners".split()
)

# A four-digit year: not part of a longer number, a comma-grouped number (2,019) or a decimal. A
# comma or full stop AFTER it is ordinary punctuation ("Since 2019, cut ...").
_YEAR = re.compile(r"(?<!\d)(?<!\d,)(?<!\.)(19[5-9]\d|20\d\d)(?!\d)(?!,\d)(?!\.\d)")
_LABEL = re.compile(
    r"\b(?:phase|tier|level|stage|step|sprint|release|version|http|https|iso|rfc|grade)\s*v?\d+(?:\.\d+)*\b",
    re.IGNORECASE,
)
_CAP = r"[A-Z][A-Za-z0-9&'\u2019.-]{0,40}"
_RUN = rf"{_CAP}(?:[ \t]{{1,3}}{_CAP}){{0,3}}"
# The cue is matched in any case (a sentence may start "Joined Initech"); the name must be capitalised.
_AFTER_CUE = re.compile(rf"\b(?i:(at|for|with|joined|left|from|via|through|by))[ \t]+({_RUN})")
_ANY_RUN = re.compile(rf"(?<![A-Za-z0-9]){_RUN}")
_EMPLOYMENT_CUES = frozenset({"at", "joined", "left"})
_DASH = re.compile(r"\s+[\u2014\u2013]\s+")


def _norm(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def _fmt(value: float) -> str:
    return f"{int(value):,}" if float(value).is_integer() else f"{value:g}"


def _words(phrase: str) -> tuple[str, ...]:
    return tuple(w.strip(".,;:!?()'\u2019\"").casefold() for w in phrase.split() if w.strip(".,;:!?()'\u2019\""))


class Inventory:
    """Everything the facts say, indexed once so retries do not repeat the work."""

    def __init__(self, source: Any, allowed_names: Iterable[str] = ()) -> None:
        self.facts: tuple[Fact, ...] = tuple(source.facts)
        self.by_id = {fact.id: fact for fact in self.facts}
        self.entries: dict[str, Entry] = {entry.id: entry for entry in source.entries}
        evidence = [f for f in self.facts if f.kind in EVIDENCE_KINDS]
        self.keys: frozenset[str] = frozenset().union(
            *(skill_keys(f.text, "list" if f.kind in LIST_KINDS else "prose") for f in evidence)
        ) if evidence else frozenset()
        self.evidence_text = "\n".join(f.text for f in evidence)
        self.numbers = frozenset(round(n, 6) for f in self.facts for n in f.numbers)
        self.years = {int(y) for y in _YEAR.findall("\n".join(f.text for f in self.facts))}
        for entry in self.entries.values():
            for point in (entry.start, entry.end):
                if point and point[:4].isdigit():
                    self.years.add(int(point[:4]))
        # Words used in ordinary statements, as opposed to names of employers and schools.
        self.generic_words = frozenset(token for fact in evidence for token in fact.tokens)
        names = [list(allowed_names)]
        for entry in self.entries.values():
            names.append([entry.employer or "", _DASH.split(entry.name)[0], *entry.meta])
        self.org_names = [w for group in names for n in group if (w := _words(n))]

    def knows_organisation(self, words: tuple[str, ...]) -> bool:
        candidate = set(words)
        return any(candidate <= set(known) or set(known) <= candidate for known in self.org_names)


def _label_free(text: str, tech_names: Sequence[str]) -> str:
    """Remove version and label numbers ("Phase 2", "HTTP 200", "Python 3") before reading numbers."""
    text = _LABEL.sub(" ", text)
    if tech_names:
        pattern = r"(?<![\w+#])(?:" + "|".join(re.escape(n) for n in tech_names) + r")\s+v?\d{1,2}(?:\.\d+)*(?![\w%])"
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    return text


_SIMPLE_TECH = sorted((n for n in COMMON_TECH if re.fullmatch(r"[a-z][a-z0-9]*", n) and len(n) > 1), key=len, reverse=True)


def claimed_numbers(text: str) -> set[float]:
    """The figures a text states: scales expanded, years and version or label numbers left out."""
    years = {float(y) for y in _YEAR.findall(text)}
    return {round(n, 6) for n in numbers_in_text(_label_free(text, _SIMPLE_TECH))} - years


def _years_allowed(entry: Entry) -> set[int]:
    if not entry.start or not entry.start[:4].isdigit():
        return set()
    first = int(entry.start[:4])
    if entry.end == "present":
        return set(range(first, 2101))
    if entry.end and entry.end[:4].isdigit():
        return set(range(first, int(entry.end[:4]) + 1))
    return {first}


def _strong_shape(surface: str) -> bool:
    """Looks like a technology name even if nobody has listed it: PostgreSQL, k8s, ScyllaDB."""
    if len(surface) < 3 or surface.isupper() or re.fullmatch(r"[pPvVqQ]\d+(?:\.\d+)*", surface) or surface[0].isdigit():
        return False
    if re.search(r"[a-z][A-Z]", surface):
        return True
    return bool(re.search(r"[A-Za-z]", surface) and re.search(r"\d", surface))


class _Checker:
    def __init__(self, inventory: Inventory, job_skills: Sequence[str]) -> None:
        self.inventory = inventory
        job_keys = frozenset(alt for skill in job_skills for alt in requirement_alternatives(skill))
        self.vocabulary = COMMON_TECH | job_keys
        self.violations: list[Violation] = []

    def add(self, code: str, where: str, message: str) -> None:
        self.violations.append(Violation(code, f"{where}: {message}"))

    # --- shared checks, used by bullets and by the summary --------------------------------------

    def technologies(self, text: str, where: str) -> None:
        keys = skill_keys(text, "prose")
        claimed = (keys & self.vocabulary) | (keys & _VETTED_AMBIGUOUS)
        missing = sorted(claimed - self.inventory.keys)
        if missing:
            self.add("technology_not_in_facts", where, f"{missing} not found in the facts; remove them.")
        known_tokens = self.inventory.generic_words | self.inventory.keys | COMMON_TECH
        odd = sorted(
            {
                t.surface
                for t in surface_tokens(text)
                if _strong_shape(t.surface)
                and t.surface.casefold() not in known_tokens
                and not self.inventory.knows_organisation((t.surface.casefold(),))
            }
        )
        if odd:
            self.add("unverified_term", where, f"{odd} look like technology names but are not in the facts.")

    def organisations(self, text: str, where: str) -> None:
        inventory = self.inventory
        generic = inventory.generic_words | COMMON_CAPS | self.vocabulary | inventory.keys
        flagged: list[str] = []

        def unknown(words: tuple[str, ...], phrase: str) -> bool:
            if phrase.casefold() in PHRASE_ALIASES or inventory.knows_organisation(words):
                return False
            return any(w not in generic for w in words)

        for match in _AFTER_CUE.finditer(text):
            cue, run = match.group(1), match.group(2)
            words = _words(run)
            if (len(words) >= 2 or cue.casefold() in _EMPLOYMENT_CUES) and unknown(words, " ".join(words)):
                flagged.append(run.strip(".,;:!?"))
        for match in _ANY_RUN.finditer(text):
            words = _words(match.group())
            if words and words[-1] in STRICT_ORG_SUFFIXES and unknown(words, " ".join(words)):
                flagged.append(match.group().strip(".,;:!?"))
        if flagged:
            names = sorted(set(flagged))
            self.add("unknown_organization", where, f"{names} is not an employer or school in the facts; remove it.")

    def numbers(self, text: str, allowed: set[float], where: str, scope: str) -> None:
        extra = sorted(claimed_numbers(text) - allowed)
        if extra:
            shown = ", ".join(_fmt(n) for n in extra)
            self.add(
                "number_not_in_cited_facts" if scope == "cited" else "number_not_in_facts",
                where,
                f"{shown} not stated in {'the cited facts' if scope == 'cited' else 'the facts'}; use only stated figures.",
            )

    def years(self, text: str, allowed: set[int], where: str, scope_hint: str) -> None:
        stray = sorted({int(y) for y in _YEAR.findall(text)} - allowed)
        if stray:
            self.add("date_not_in_entry", where, f"year(s) {stray} outside {scope_hint}.")

    # --- sections ---------------------------------------------------------------------------------

    def summary(self, text: str) -> None:
        where = "summary"
        if not text.strip():
            self.add("empty_section", where, "the summary is empty.")
            return
        self.numbers(text, set(self.inventory.numbers), where, "inventory")
        self.years(text, self.inventory.years, where, "the facts")
        self.technologies(text, where)
        self.organisations(text, where)

    def skills_line(self, text: str) -> None:
        where = "skills_line"
        if not text.strip():
            self.add("empty_section", where, "the skills line is empty.")
            return
        unverified = []
        for line in text.splitlines():
            line = re.sub(r"^\s*[A-Za-z][A-Za-z /&-]{0,40}:\s*", "", line)
            for item in split_items(line):
                if not satisfied_by(requirement_alternatives(item), self.inventory.keys, self.inventory.evidence_text):
                    unverified.append(item)
        if unverified:
            self.add("skill_not_in_facts", where, f"{unverified} not found in the facts; remove them.")

    def bullet(self, index: int, bullet: Mapping[str, Any]) -> None:
        where = f"bullet {index}"
        inventory = self.inventory
        text = str(bullet["bullet_text"])
        if not text.strip():
            self.add("empty_bullet", where, "the bullet text is empty.")
        ids = list(bullet["cited_fact_ids"])
        if not ids:
            self.add("no_citation", where, "cite the fact ids that support this bullet.")
            return
        unknown = [i for i in ids if i not in inventory.by_id]
        if unknown:
            self.add("unknown_fact_id", where, f"{unknown} are not fact ids; cite only ids from the facts.")
            return
        cited = [inventory.by_id[i] for i in ids]
        not_jobs = [
            f for f in cited if f.entry is None or inventory.entries[f.entry].section != "experience"
        ]
        if not_jobs:
            self.add(
                "citation_not_experience",
                where,
                f"{[f.id for f in not_jobs]} do not belong to a job, so they cannot back a job bullet "
                "(projects and the summary have no employer link); cite the job's own facts.",
            )
            return
        entries = sorted({f.entry for f in cited})
        if len(entries) > 1:
            self.add("citations_span_entries", where, "cites facts from more than one job; one bullet, one job.")
            return
        entry = inventory.entries[entries[0]]

        if _norm(bullet["employer"]) != _norm(entry.employer):
            self.add("employer_mismatch", where, f'employer "{bullet["employer"]}" is not "{entry.employer}", the cited job.')
        if _norm(bullet["role"]) != _norm(entry.role):
            self.add("role_mismatch", where, f'role "{bullet["role"]}" is not "{entry.role}", the cited role.')
        parsed = parse_dates(str(bullet["date_range"]))
        if parsed is None:
            self.add("date_range_unreadable", where, f'date range "{bullet["date_range"]}" is unreadable; write it as "{entry.dates_raw}".')
        elif parsed != (entry.start, entry.end):
            self.add("date_range_mismatch", where, f'date range "{bullet["date_range"]}" is not "{entry.dates_raw}", the cited job\'s.')

        allowed_numbers = {round(n, 6) for f in cited for n in f.numbers}
        self.numbers(text, allowed_numbers, where, "cited")
        self.years(text, _years_allowed(entry), where, f'the job\'s dates ({entry.dates_raw})')
        self.technologies(text, where)
        self.organisations(text, where)


def check_tailored(
    output: Mapping[str, Any],
    source: Any,
    *,
    job_skills: Sequence[str] = (),
    allowed_names: Sequence[str] = (),
    inventory: Inventory | None = None,
) -> list[Violation]:
    """Violations in `output` (an empty list means it may be used).

    `source` is anything with `.facts` and `.entries` (a FactStore or a ParseResult).
    `job_skills` are the job's skill names: a technology the posting asks for and the facts do
    not have is exactly what a model is tempted to add. `allowed_names` are names the text may
    mention, such as the target company.
    """
    try:
        TAILORED_CONTRACT.validate_value(dict(output))
    except ContractViolation as error:
        return [Violation("malformed_output", f"output does not match the required structure: {error}")]
    checker = _Checker(inventory or Inventory(source, allowed_names), job_skills)
    checker.summary(str(output["summary"]))
    bullets = output["experience_bullets"]
    if not bullets:
        checker.add("empty_section", "experience_bullets", "include at least one bullet.")
    for index, bullet in enumerate(bullets, 1):
        checker.bullet(index, bullet)
    checker.skills_line(str(output["skills_line"]))
    return checker.violations


def make_validator(
    source: Any, *, job_skills: Sequence[str] = (), allowed_names: Sequence[str] = ()
) -> Callable[[dict[str, Any], str], Sequence[Violation]]:
    """A validator for `LLMToolkit.extract(validators=[...])`, bound to one facts inventory.

    The inventory is indexed once, so every retry reuses it. The second argument (the guarded
    job text) is not needed: everything is checked against the facts.
    """
    inventory = Inventory(source, allowed_names)

    def validate(data: dict[str, Any], _source_text: str) -> Sequence[Violation]:
        return check_tailored(data, source, job_skills=job_skills, inventory=inventory)

    return validate
