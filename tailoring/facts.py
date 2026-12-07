"""Turn the private master resume and project inventory into immutable, citable facts.

Everything downstream (fit scoring, tailoring, the fact checker) cites facts by id, so this
module is deliberately strict:

* A line becomes a fact only when its shape is recognised. Unknown sections, unknown labels and
  unlabelled lines are skipped and reported by line number, never guessed at.
* The inventory's "Use when JD asks for" lists are matching hints, not evidence. They are kept
  on the entry and never become facts, so their words never count as supported claims.
* Contact details are never emitted: the block under the resume's title is skipped, and any
  fact containing an email address or phone number is dropped and reported.
* Ids come from a hash of the source, section, entry and text, so reordering or inserting lines
  does not renumber the other facts. Tokens and numbers are derived by `tokens.py`.

Reports and issues name line numbers and codes only, never source text.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from .tokens import TOKEN_DERIVATION, derive_numbers, tokenize

SCHEMA = "facts-v1"

SECTION_CODES = {
    "summary": "sum",
    "skills": "ski",
    "experience": "exp",
    "projects": "prj",
    "education": "edu",
    "inventory": "inv",
}
_SECTION_TITLES = {
    "summary": "summary",
    "professional summary": "summary",
    "profile": "summary",
    "technical skills": "skills",
    "skills": "skills",
    "core skills": "skills",
    "work experience": "experience",
    "professional experience": "experience",
    "experience": "experience",
    "employment": "experience",
    "employment history": "experience",
    "academic projects": "projects",
    "projects": "projects",
    "personal projects": "projects",
    "selected projects": "projects",
    "technical projects": "projects",
    "education": "education",
}
_ENTRY_SECTIONS = ("experience", "projects", "education")
_ENTRY_FACT_KIND = {"experience": "employment", "projects": "project", "education": "education"}

# --- Line shapes --------------------------------------------------------------------------------

_HEADING = re.compile(r"^(#{1,6})\s+(\S.*)$")
_RULE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")
_BULLET = re.compile(r"^[-*+]\s+(\S.*)$")
_BOLD_LABEL = re.compile(r"^\*\*(.+?)(?::\*\*|\*\*:)\s*(.*)$")
_PLAIN_LABEL = re.compile(r"^([A-Za-z][A-Za-z /&-]{0,40}):\s+(\S.*)$")
_NUMBERING = re.compile(r"^\d+[.)]\s*")

# \x40 is the at-sign, spelled out so these patterns do not read as an address to the
# public-data scan. Same shapes as scripts/check_public_data.py.
# The quantifiers are bounded: unbounded ones took 1.4 s on a 30,000-character line.
_EMAIL = re.compile(r"[^\s<>\x40]{1,64}\x40[^\s<>\x40]{1,255}\.[^\s<>\x40]{1,63}")
_PHONE = re.compile(
    r"(?<![\w+])(?:\+?1[-.\s]?)?(?:\(?[2-9]\d{2}\)?[-.\s]?)\d{3}[-.\s]\d{4}(?!\w)"
)

_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
_TERM = r"(?:Spring|Summer|Fall|Autumn|Winter)"
_POINT = rf"(?:{_MONTH}\s+\d{{4}}|{_TERM}\s+\d{{4}}|\d{{4}})"
_PRESENT = r"(?:Present|Current|Now|Ongoing)"
_RANGE = re.compile(
    rf"^(?P<start>{_POINT})\s*(?:-|\u2013|\u2014|to)\s*(?P<end>{_POINT}|{_PRESENT})$", re.I
)
_SINGLE = re.compile(rf"^(?P<start>{_POINT})$", re.I)
_MONTH_NUMBER = {
    name: number
    for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
    )
}
_HEADER_SPLIT = re.compile(r"\s+[\u2014\u2013]\s+")


def _clean(raw: str) -> str:
    """Collapse whitespace runs (including non-breaking spaces) and trim. Nothing else changes."""
    return " ".join(raw.split())


# Personal profile links identify the owner, so they count as contact details too.
_PROFILE_URL = re.compile(r"(?:linkedin\.com/in|github\.com)/[\w.-]+", re.I)


def _has_contact_detail(text: str) -> bool:
    return bool(_EMAIL.search(text) or _PHONE.search(text) or _PROFILE_URL.search(text))


def _point_to_iso(point: str) -> str:
    """"Mon YYYY" -> "YYYY-MM". A bare year, or an academic term such as "Fall 2024", gives "YYYY":
    a term is not a month, and the term stays in the entry's `dates_raw`."""
    word = re.match(r"[A-Za-z]+", point)
    year = re.search(r"\d{4}", point).group()
    month = _MONTH_NUMBER.get(word.group().lower()[:3]) if word else None
    return year if month is None else f"{year}-{month:02d}"


def parse_dates(part: str) -> tuple[str, str | None] | None:
    """Parse "Mon YYYY - Mon YYYY", "Mon YYYY - Present", "YYYY - YYYY" or one point in time.

    Returns (start, end) as "YYYY-MM" or "YYYY"; end is "present" for an open range, None for a
    single point. Returns None when the text is not a date expression.
    """
    text = part.strip()
    match = _RANGE.match(text)
    if match:
        end = match["end"]
        return (
            _point_to_iso(match["start"]),
            "present" if re.fullmatch(_PRESENT, end, re.I) else _point_to_iso(end),
        )
    match = _SINGLE.match(text)
    if match:
        return _point_to_iso(match["start"]), None
    return None


def split_items(text: str) -> tuple[str, ...]:
    """Split a list on commas and semicolons outside brackets: "SQL (Postgres, MySQL), Go"."""
    items: list[str] = []
    depth = 0
    current: list[str] = []
    for char in text:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        if char in ",;" and depth == 0:
            items.append("".join(current))
            current = []
        else:
            current.append(char)
    items.append("".join(current))
    return tuple(item.strip().rstrip(".").strip() for item in items if item.strip().rstrip("."))


# --- Data ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    """A job, project or degree: the context its facts inherit. Its own claim is an entry fact."""

    id: str
    source: str
    section: str
    group: str | None
    name: str
    employer: str | None
    role: str | None
    start: str | None
    end: str | None
    dates_raw: str | None
    meta: tuple[str, ...]
    line: int
    # Matching hints from the inventory ("Use when JD asks for"). Never evidence.
    use_when: tuple[str, ...] = ()


@dataclass(frozen=True)
class Fact:
    id: str
    source: str
    lines: tuple[int, ...]
    section: str
    kind: str
    text: str
    label: str | None
    entry: str | None
    employer: str | None
    role: str | None
    start: str | None
    end: str | None
    items: tuple[str, ...]
    tokens: tuple[str, ...]
    numbers: tuple[float, ...]


@dataclass(frozen=True)
class Issue:
    source: str
    line: int
    code: str
    detail: str  # content-free
    severity: str = "warning"  # "info" or "warning"


@dataclass(frozen=True)
class ParseResult:
    facts: tuple[Fact, ...]
    entries: tuple[Entry, ...]
    issues: tuple[Issue, ...]


class _Builder:
    def __init__(self, source: str, prefix: str) -> None:
        self.source = source
        self.prefix = prefix
        self.facts: list[Fact] = []
        self.entries: list[Entry] = []
        self.issues: list[Issue] = []
        self.hints: dict[str, list[str]] = {}
        self._owners: dict[str, tuple[str, ...]] = {}

    def issue(self, line: int, code: str, detail: str, severity: str = "warning") -> None:
        self.issues.append(Issue(self.source, line, code, detail, severity))

    def _identifier(self, section: str, key: tuple[str, ...], line: int) -> str:
        digest = hashlib.sha256("\x1f".join((self.source, *key)).encode("utf-8")).hexdigest()
        code = SECTION_CODES[section]
        length = 8
        while True:
            candidate = f"{self.prefix}-{code}-{digest[:length]}"
            owner = self._owners.get(candidate)
            if owner is None:
                break
            if owner != key:  # a different fact shares the short hash: use a longer one
                length += 4
                continue
            ordinal = 2  # the same content appears again in the same place
            while f"{candidate}-{ordinal}" in self._owners:
                ordinal += 1
            self.issue(line, "duplicate_fact", "identical text appears twice in one entry")
            candidate = f"{candidate}-{ordinal}"
            break
        self._owners[candidate] = key
        return candidate

    def add_fact(
        self,
        section: str,
        kind: str,
        text: str,
        lines: Sequence[int],
        *,
        entry: Entry | None = None,
        label: str | None = None,
        items: Sequence[str] = (),
    ) -> Fact | None:
        if _has_contact_detail(text):
            self.issue(lines[0], "contact_detail", "omitted: contains an email, phone number or profile link")
            return None
        entry_key = "" if entry is None else f"{entry.group}|{entry.name}|{'|'.join(entry.meta)}"
        key = (section, entry_key, kind, label or "", text)
        fact = Fact(
            id=self._identifier(section, key, lines[0]),
            source=self.source,
            lines=tuple(lines),
            section=section,
            kind=kind,
            text=text,
            label=label,
            entry=None if entry is None else entry.id,
            employer=None if entry is None else entry.employer,
            role=None if entry is None else entry.role,
            start=None if entry is None else entry.start,
            end=None if entry is None else entry.end,
            items=tuple(items),
            tokens=tokenize(text),
            numbers=derive_numbers(text),
        )
        self.facts.append(fact)
        return fact

    def start_entry(
        self,
        section: str,
        header: str,
        line: int,
        meta_line: str | None = None,
        meta_number: int | None = None,
        *,
        group: str | None = None,
        entry_fact_kind: str | None = None,
    ) -> Entry:
        name = _NUMBERING.sub("", header)
        employer = role = None
        if section == "experience":
            parts = _HEADER_SPLIT.split(name, maxsplit=1)
            if len(parts) == 2:
                employer, role = parts[0].strip(), parts[1].strip()
            else:
                self.issue(line, "header_not_employer_role", "experience heading has no dash")

        start = end = dates_raw = None
        meta: list[str] = []
        if meta_line is not None:
            dated = False
            for part in (piece.strip() for piece in meta_line.split("|")):
                parsed = parse_dates(part)
                if parsed and not dated:
                    start, end = parsed
                    dates_raw = part
                    dated = True
                elif part:
                    meta.append(part)
            if not dated and re.search(r"\d{4}", meta_line):
                self.issue(meta_number or line, "unparsed_dates", "a year appears but no date range was read")

        identity = f"{section}|{group}|{name}|{'|'.join(meta)}|{dates_raw}"
        digest = hashlib.sha256(f"{self.source}\x1f{identity}".encode("utf-8")).hexdigest()
        entry_id = f"{self.prefix}-{SECTION_CODES[section]}-e{digest[:8]}"
        if any(existing.id == entry_id for existing in self.entries):
            self.issue(line, "duplicate_entry", "two entries share heading, details and dates")
            entry_id = f"{entry_id}-{sum(e.id.startswith(entry_id) for e in self.entries) + 1}"
        entry = Entry(
            id=entry_id,
            source=self.source,
            section=section,
            group=group,
            name=name,
            employer=employer,
            role=role,
            start=start,
            end=end,
            dates_raw=dates_raw,
            meta=tuple(meta),
            line=line,
        )
        self.entries.append(entry)
        if entry_fact_kind is not None:
            lines = (line,) if meta_line is None else (line, meta_number)
            text = name if meta_line is None else f"{name}\n{meta_line}"
            self.add_fact(section, entry_fact_kind, text, lines, entry=entry)
        return entry

    def result(self) -> ParseResult:
        entries = tuple(
            replace(entry, use_when=tuple(self.hints.get(entry.id, ()))) for entry in self.entries
        )
        return ParseResult(tuple(self.facts), entries, tuple(self.issues))


def _numbered(text: str) -> list[tuple[int, str]]:
    """Cleaned non-blank lines with their 1-based line numbers; horizontal rules are dropped."""
    cleaned = ((number, _clean(raw)) for number, raw in enumerate(text.splitlines(), 1))
    return [(number, line) for number, line in cleaned if line and not _RULE.match(line)]


def _label(line: str) -> tuple[str, str] | None:
    match = _BOLD_LABEL.match(line)
    return (match.group(1).strip(), match.group(2).strip()) if match else None


def _is_structural(line: str) -> bool:
    return bool(_HEADING.match(line) or _BULLET.match(line) or _label(line))


def _skill_label(line: str, content: str, is_bullet: bool) -> tuple[str, str] | None:
    """Recognise `**Label:** a, b`, `- **Label:** a, b` and `- Label: a, b`."""
    labelled = _label(line) or (_label(content) if is_bullet else None)
    if labelled:
        return labelled
    if is_bullet:
        match = _PLAIN_LABEL.match(content)
        if match:
            return match.group(1).strip(), match.group(2).strip()
    return None


# --- Master resume --------------------------------------------------------------------------------


def parse_master_resume(text: str, *, source: str = "master_resume.md") -> ParseResult:
    builder = _Builder(source, "mr")
    lines = _numbered(text)
    section: str | None = "header"  # until the first H2: the name and the contact block
    section_line = 0
    entry: Entry | None = None
    skipped = 0

    def finish_section() -> None:
        nonlocal skipped
        if skipped and section in (None, "header"):
            code, detail = (
                ("contact_block_skipped", f"{skipped} line(s) under the title were skipped on purpose")
                if section == "header"
                else ("unknown_section", f"{skipped} line(s) skipped")
            )
            builder.issue(section_line, code, detail, "info" if section == "header" else "warning")
        skipped = 0

    index = 0
    while index < len(lines):
        number, line = lines[index]
        index += 1
        heading = _HEADING.match(line)
        level = len(heading.group(1)) if heading else 0

        if level == 1:
            finish_section()
            section, section_line, entry = "header", number, None
            continue
        if level == 2:
            finish_section()
            title = _NUMBERING.sub("", heading.group(2)).strip().casefold()
            section, section_line, entry = _SECTION_TITLES.get(title), number, None
            continue
        if section in (None, "header"):
            skipped += 1
            continue

        if level == 3 and section in _ENTRY_SECTIONS:
            meta_line = meta_number = None
            if index < len(lines) and not _is_structural(lines[index][1]):
                meta_number, meta_line = lines[index]
                index += 1
            entry = builder.start_entry(
                section,
                heading.group(2).strip(),
                number,
                meta_line,
                meta_number,
                entry_fact_kind=_ENTRY_FACT_KIND[section],
            )
            continue
        if heading:
            builder.issue(number, "unexpected_heading", f"level {level} heading in the {section} section")
            continue

        bullet = _BULLET.match(line)
        content = bullet.group(1).strip() if bullet else line

        if section == "summary":
            builder.add_fact("summary", "summary", content, (number,))
        elif section == "skills":
            labelled = _skill_label(line, content, bool(bullet))
            if labelled:
                label, value = labelled
                builder.add_fact("skills", "skills", value, (number,), label=label, items=split_items(value))
            else:
                builder.add_fact("skills", "skills", content, (number,), items=split_items(content))
        else:  # experience, projects or education entries
            if entry is None:
                builder.issue(number, "orphan_line", "content before the first entry heading was skipped")
            else:
                builder.add_fact(section, "bullet" if bullet else "text", content, (number,), entry=entry)
    finish_section()
    return builder.result()


# --- Project inventory ------------------------------------------------------------------------------

_INVENTORY_LABELS = {
    "domain": "domain",
    "role shape": "role_shape",
    "technologies": "technologies",
    "core facts": "core_fact",
}
_USE_WHEN = re.compile(r"^use when\b", re.I)


def parse_project_inventory(text: str, *, source: str = "project_inventory.md") -> ParseResult:
    builder = _Builder(source, "pi")
    lines = _numbered(text)
    group: str | None = None
    entry: Entry | None = None
    mode: str | None = None  # label currently owning the bullets: a fact kind, "use_when" or "skip"

    for number, line in lines:
        heading = _HEADING.match(line)
        level = len(heading.group(1)) if heading else 0
        if level == 1:
            group, entry, mode = None, None, None
            continue
        if level == 2:
            group, entry, mode = _NUMBERING.sub("", heading.group(2)).strip(), None, None
            continue
        if level == 3:
            entry = builder.start_entry(
                "inventory",
                heading.group(2).strip(),
                number,
                group=group,
                entry_fact_kind="project",
            )
            mode = None
            continue
        if heading:
            builder.issue(number, "unexpected_heading", f"level {level} heading in the inventory")
            continue

        labelled = _label(line)
        if labelled:
            name, value = labelled
            normalised = " ".join(name.casefold().split())
            if entry is None:
                builder.issue(number, "label_outside_project", "a labelled line appears before any project heading")
                mode = "skip"
            elif normalised in _INVENTORY_LABELS:
                mode = _INVENTORY_LABELS[normalised]
                if value:
                    builder.add_fact(
                        "inventory",
                        mode,
                        value,
                        (number,),
                        entry=entry,
                        label=name,
                        items=split_items(value) if mode == "technologies" else (),
                    )
            elif _USE_WHEN.match(normalised):
                mode = "use_when"
                if value:
                    builder.hints.setdefault(entry.id, []).extend(split_items(value))
            else:
                builder.issue(number, "unknown_label", "label is not recognised; its lines are skipped")
                mode = "skip"
            continue

        bullet = _BULLET.match(line)
        if bullet is None:
            builder.issue(number, "unlabelled_text", "plain text outside a label was skipped")
            continue
        content = bullet.group(1).strip()
        if entry is None or mode in (None, "skip"):
            builder.issue(number, "unlabelled_bullet", "a bullet outside any recognised label was skipped")
        elif mode == "use_when":
            builder.hints.setdefault(entry.id, []).append(content)
        else:
            builder.add_fact(
                "inventory",
                mode,
                content,
                (number,),
                entry=entry,
                label=next(k for k, v in _INVENTORY_LABELS.items() if v == mode).capitalize(),
                items=split_items(content) if mode == "technologies" else (),
            )
    return builder.result()


# --- Combined document: dump, load and verify ----------------------------------------------------------


class FactsFileError(ValueError):
    """The stored facts file is malformed, hand-edited or out of date. Never echoes fact text."""


def combine(*results: ParseResult) -> ParseResult:
    return ParseResult(
        tuple(fact for result in results for fact in result.facts),
        tuple(entry for result in results for entry in result.entries),
        tuple(issue for result in results for issue in result.issues),
    )


def to_document(result: ParseResult, sources: Mapping[str, str]) -> dict[str, Any]:
    """The JSON-ready document. `sources` maps each source file name to its text."""
    return {
        "schema": SCHEMA,
        "derivation": TOKEN_DERIVATION,
        "sources": {
            name: {
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "lines": len(text.splitlines()),
            }
            for name, text in sources.items()
        },
        "entries": [
            {
                "id": e.id,
                "source": e.source,
                "section": e.section,
                "group": e.group,
                "name": e.name,
                "employer": e.employer,
                "role": e.role,
                "start": e.start,
                "end": e.end,
                "dates_raw": e.dates_raw,
                "meta": list(e.meta),
                "line": e.line,
                "use_when": list(e.use_when),
            }
            for e in result.entries
        ],
        "facts": [
            {
                "id": f.id,
                "source": f.source,
                "lines": list(f.lines),
                "section": f.section,
                "kind": f.kind,
                "label": f.label,
                "entry": f.entry,
                "employer": f.employer,
                "role": f.role,
                "start": f.start,
                "end": f.end,
                "text": f.text,
                "items": list(f.items),
                "tokens": list(f.tokens),
                "numbers": list(f.numbers),
            }
            for f in result.facts
        ],
    }


def dumps(document: Mapping[str, Any]) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


@dataclass(frozen=True)
class FactStore:
    facts: tuple[Fact, ...]
    entries: tuple[Entry, ...]
    sources: Mapping[str, Mapping[str, Any]]

    @property
    def by_id(self) -> dict[str, Fact]:
        return {fact.id: fact for fact in self.facts}

    @property
    def entries_by_id(self) -> dict[str, Entry]:
        return {entry.id: entry for entry in self.entries}


def loads(text: str) -> FactStore:
    """Load and verify a facts document.

    Derived fields are recomputed from each fact's text. A mismatch means the file was edited
    by hand or written by an older tokenizer, and the fix is to regenerate it, not to patch it.
    """
    try:
        document = json.loads(text)
        if document["schema"] != SCHEMA:
            raise FactsFileError(f"unsupported schema; expected {SCHEMA}")
        if document["derivation"] != TOKEN_DERIVATION:
            raise FactsFileError(
                f"tokens were derived with a different tokenizer than {TOKEN_DERIVATION}; regenerate the file"
            )
        facts = tuple(
            Fact(
                id=item["id"],
                source=item["source"],
                lines=tuple(item["lines"]),
                section=item["section"],
                kind=item["kind"],
                text=item["text"],
                label=item["label"],
                entry=item["entry"],
                employer=item["employer"],
                role=item["role"],
                start=item["start"],
                end=item["end"],
                items=tuple(item["items"]),
                tokens=tuple(item["tokens"]),
                numbers=tuple(float(n) for n in item["numbers"]),
            )
            for item in document["facts"]
        )
        entries = tuple(
            Entry(
                id=item["id"],
                source=item["source"],
                section=item["section"],
                group=item["group"],
                name=item["name"],
                employer=item["employer"],
                role=item["role"],
                start=item["start"],
                end=item["end"],
                dates_raw=item["dates_raw"],
                meta=tuple(item["meta"]),
                line=item["line"],
                use_when=tuple(item["use_when"]),
            )
            for item in document["entries"]
        )
        sources = document["sources"]
    except FactsFileError:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise FactsFileError(f"facts file is malformed ({type(error).__name__})") from None

    seen: set[str] = set()
    for fact in facts:
        if fact.id in seen:
            raise FactsFileError(f"duplicate fact id {fact.id}")
        seen.add(fact.id)
        if fact.tokens != tokenize(fact.text) or fact.numbers != derive_numbers(fact.text):
            raise FactsFileError(
                f"derived tokens or numbers of {fact.id} do not match its text; regenerate the file"
            )
        if _has_contact_detail(fact.text):
            raise FactsFileError(f"{fact.id} contains an email, phone number or profile link")
    entry_ids = {entry.id for entry in entries}
    for fact in facts:
        if fact.entry is not None and fact.entry not in entry_ids:
            raise FactsFileError(f"{fact.id} refers to an unknown entry")
    return FactStore(facts, entries, sources)


def load(path: Path) -> FactStore:
    return loads(path.read_text(encoding="utf-8"))


def build(
    resume_text: str,
    inventory_text: str,
    *,
    resume_name: str = "master_resume.md",
    inventory_name: str = "project_inventory.md",
) -> tuple[ParseResult, dict[str, Any]]:
    """Parse both sources and return the combined result with its JSON-ready document."""
    result = combine(
        parse_master_resume(resume_text, source=resume_name),
        parse_project_inventory(inventory_text, source=inventory_name),
    )
    document = to_document(result, {resume_name: resume_text, inventory_name: inventory_text})
    return result, document


# --- Review report -------------------------------------------------------------------------------------


def summarise(result: ParseResult) -> list[str]:
    """Counts and issues as plain lines. Contains no source text."""
    kinds: dict[str, int] = {}
    for fact in result.facts:
        kinds[f"{fact.source} {fact.kind}"] = kinds.get(f"{fact.source} {fact.kind}", 0) + 1
    lines = [f"{len(result.facts)} facts, {len(result.entries)} entries, {len(result.issues)} issue(s)."]
    lines += [f"  {name}: {count}" for name, count in sorted(kinds.items())]
    lines += [
        f"  [{issue.severity}] {issue.source}:{issue.line} {issue.code}: {issue.detail}"
        for issue in result.issues
    ]
    return lines


def render_review(result: ParseResult) -> str:
    """Markdown for the owner's one-time review. Contains the full fact text: keep it private."""
    out = ["# Fact inventory review", "", *summarise(result), ""]
    entries = {entry.id: entry for entry in result.entries}
    by_entry: dict[str | None, list[Fact]] = {}
    for fact in result.facts:
        by_entry.setdefault(fact.entry, []).append(fact)
    for fact in by_entry.get(None, []):
        out.append(f"- `{fact.id}` ({fact.source}:{fact.lines[0]}, {fact.kind}) {fact.label + ': ' if fact.label else ''}{fact.text}")
    for entry_id, facts in by_entry.items():
        if entry_id is None:
            continue
        entry = entries[entry_id]
        dates = "" if entry.dates_raw is None else f" ({entry.start} to {entry.end or entry.start})"
        out += ["", f"## {entry.name}{dates}", f"entry `{entry.id}`, {entry.source}:{entry.line}"]
        if entry.employer or entry.role:
            out.append(f"employer: {entry.employer}; role: {entry.role}")
        if entry.use_when:
            out.append("matching hints (not evidence): " + "; ".join(entry.use_when))
        for fact in facts:
            out.append(f"- `{fact.id}` ({fact.kind}) {fact.label + ': ' if fact.label else ''}{fact.text}")
    return "\n".join(out) + "\n"
