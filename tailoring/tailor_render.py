"""Turn validated model output into the Markdown resume. No model call, no judgement.

If a resume has a wrong employer, role, project name or date, the model is not the cause: it
never writes them. This module copies each heading from the entry the bullets cite:

* a job's heading and its "location | dates" line come from the cited `experience` entry,
* a project's heading comes from the cited `projects` or `inventory` entry,
* education is copied as written from the education entries,
* jobs and projects appear in source order, whatever order the model chose, while the bullets
  inside one entry keep the model's order (that is the relevance ranking),
* a `## Projects` section exists only when there is at least one project bullet.

The model's own text is flattened to single lines and stripped of leading heading, quote and
list markers, so it cannot start a new heading or list. (`fact_checker.py` already rejects links,
addresses and HTML in that text.) It assumes the output passed the checker; if a bullet cites
something that makes no sense it raises `RenderError` instead of guessing.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping, Sequence

from .facts import Entry, Fact

ENTRY_KINDS = frozenset({"employment", "project", "education"})
_LEADING_MARKERS = re.compile(r"^(?:(?:#{1,6}|>|[-*+\u2022])\s+)+")


class RenderError(ValueError):
    """Output that cannot be placed (it should have failed the checker). Never echoes text."""


@dataclass(frozen=True)
class PlacedBullet:
    text: str
    fact_ids: tuple[str, ...]


@dataclass(frozen=True)
class Section:
    """One job or project and the bullets that cite it."""

    entry: Entry
    bullets: tuple[PlacedBullet, ...]


@dataclass(frozen=True)
class Layout:
    jobs: tuple[Section, ...]
    projects: tuple[Section, ...]
    omitted_jobs: tuple[str, ...]  # experience entries that got no bullet, for the owner's information


def clean_line(text: str) -> str:
    """One line: whitespace collapsed, and no leading heading, quote or list marker."""
    return _LEADING_MARKERS.sub("", " ".join(str(text).split()))


def _place(
    bullets: Sequence[Mapping[str, Any]],
    by_id: Mapping[str, Fact],
    entries: Mapping[str, Entry],
    order: Any,
) -> tuple[Section, ...]:
    placed: dict[str, list[PlacedBullet]] = {}
    for bullet in bullets:
        ids = tuple(bullet["cited_fact_ids"])
        owners = {by_id[i].entry for i in ids if i in by_id}
        if not ids or len(owners) != 1 or any(i not in by_id for i in ids):
            raise RenderError("a bullet does not cite exactly one known entry")
        entry_id = next(iter(owners))
        if entry_id not in entries:  # also true for the summary and skills facts, which have no entry
            raise RenderError("a bullet cites a fact that belongs to no known entry")
        text = clean_line(bullet["bullet_text"])
        if text:
            placed.setdefault(entry_id, []).append(PlacedBullet(text, ids))
    sections = [Section(entries[entry_id], tuple(items)) for entry_id, items in placed.items()]
    return tuple(sorted(sections, key=lambda section: order(section.entry)))


def build_layout(output: Mapping[str, Any], source: Any) -> Layout:
    """Which entries get bullets, in which order. Shared by the renderer and the provenance record."""
    by_id = {fact.id: fact for fact in source.facts}
    entries = {entry.id: entry for entry in source.entries}
    jobs = _place(output["experience_bullets"], by_id, entries, lambda e: e.line)
    projects = _place(
        output["project_bullets"], by_id, entries, lambda e: (0 if e.section == "projects" else 1, e.line)
    )
    used = {section.entry.id for section in jobs}
    omitted = tuple(
        entry.id for entry in sorted(entries.values(), key=lambda e: e.line)
        if entry.section == "experience" and entry.id not in used
    )
    return Layout(jobs=jobs, projects=projects, omitted_jobs=omitted)


def _heading(entry: Entry, own_facts: Sequence[Fact]) -> list[str]:
    """The entry's heading and its detail line, exactly as the source wrote them."""
    lines = [f"### {entry.name}"]
    own = next((fact for fact in own_facts if fact.kind in ENTRY_KINDS), None)
    detail = own.text.partition("\n")[2] if own is not None else (entry.dates_raw or "")
    if detail.strip():
        lines.append(detail.strip())
    return lines


def _facts_by_entry(source: Any) -> dict[str, list[Fact]]:
    grouped: dict[str, list[Fact]] = {}
    for fact in source.facts:
        if fact.entry is not None:
            grouped.setdefault(fact.entry, []).append(fact)
    return grouped


def _skill_lines(text: str) -> list[str]:
    return [line for line in (clean_line(raw) for raw in str(text).splitlines()) if line]


def resume_header(master_resume_text: str) -> tuple[str, ...]:
    """The name and contact block at the top of the master resume, copied as written.

    It never goes to the model: it is read here, locally, and printed at the top of the output.
    """
    lines: list[str] = []
    for raw in master_resume_text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("## "):
            break
        if stripped and not re.fullmatch(r"-{3,}|\*{3,}|_{3,}", stripped):
            lines.append(stripped)
    return tuple(lines)


def render_markdown(
    output: Mapping[str, Any], source: Any, *, header_lines: Sequence[str] = ()
) -> str:
    layout = build_layout(output, source)
    own_facts = _facts_by_entry(source)
    out: list[str] = []
    if header_lines:
        out += [*header_lines, ""]

    out += ["## Summary", clean_line(output["summary"]), ""]
    out += ["## Technical Skills", *_skill_lines(output["skills_line"]), ""]

    out.append("## Experience")
    for section in layout.jobs:
        out += ["", *_heading(section.entry, own_facts.get(section.entry.id, ()))]
        out += [f"- {bullet.text}" for bullet in section.bullets]
    out.append("")

    if layout.projects:
        out.append("## Projects")
        for section in layout.projects:
            out += ["", *_heading(section.entry, own_facts.get(section.entry.id, ()))]
            out += [f"- {bullet.text}" for bullet in section.bullets]
        out.append("")

    degrees = sorted((e for e in source.entries if e.section == "education"), key=lambda e: e.line)
    if degrees:
        out.append("## Education")
        for entry in degrees:
            facts = own_facts.get(entry.id, [])
            out += ["", *_heading(entry, facts)]
            for fact in sorted((f for f in facts if f.kind not in ENTRY_KINDS), key=lambda f: f.lines[0]):
                out.append(f"- {fact.text}" if fact.kind == "bullet" else fact.text)
        out.append("")

    return "\n".join(out).rstrip() + "\n"
