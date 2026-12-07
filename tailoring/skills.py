"""Skill-level matching: aliases, slash expansion and the ambiguous-word policy.

A skill is compared as a canonical key, never as a substring, so `java` does not match
`javascript`, `go` does not match `Google`, and `c` does not match `C#`. Nothing here uses phrase
n-grams: a fixed list of known phrases ("Spring Boot", "Google Cloud") is recognised, and anything
else is compared token by token.

Two contexts decide how much to trust a word:

* "list": a skills line, a technologies line, or a job's skill list. Whatever appears there was
  put there as a skill, so every word counts, including `Go`, `R` and `C`.
* "prose": a bullet or summary. A word that is also ordinary English counts only with evidence
  (see `_accepts_in_prose`), so "react to incidents" and "go live" are not skills but
  "built services in Go and React" is.

The policy looks at the word as written, before aliasing. Aliasing first would hide it: `node`
maps to `nodejs`, and a check made on `nodejs` would never see the English word.
"""

from __future__ import annotations

import re
from typing import Sequence

from .text_match import contains_term
from .tokens import SurfaceToken, surface_tokens

# Words that are both ordinary English and a technology name.
AMBIGUOUS_WORDS = frozenset({"go", "react", "spark", "node", "swift", "ruby", "r", "c"})

# Single-token aliases: different spellings of one technology map to one key.
ALIASES: dict[str, str] = {
    "golang": "go",
    "postgres": "postgresql",
    "psql": "postgresql",
    "k8s": "kubernetes",
    "node": "nodejs",
    "node.js": "nodejs",
    "nodejs": "nodejs",
    "react.js": "react",
    "reactjs": "react",
    "next.js": "nextjs",
    "vue.js": "vue",
    "vuejs": "vue",
    "mongo": "mongodb",
    "csharp": "c#",
    "cpp": "c++",
    "dotnet": ".net",
    "asp.net": ".net",
    "pyspark": "spark",
    "sklearn": "scikit-learn",
    "cicd": "ci/cd",
    "ci-cd": "ci/cd",
    "ci/cd": "ci/cd",
}
# Short forms that are only trusted inside a skill list ("JS" in prose could be anything).
LIST_ONLY_ALIASES: dict[str, str] = {"js": "javascript", "ts": "typescript", "py": "python"}
# Known multi-word skills and their keys.
PHRASE_ALIASES: dict[str, str] = {
    "google cloud platform": "gcp",
    "google cloud": "gcp",
    "amazon web services": "aws",
    "apache spark": "spark",
    "apache kafka": "kafka",
    "apache airflow": "airflow",
    "ruby on rails": "rails",
    "spring boot": "spring boot",
    "react native": "react native",
    "machine learning": "machine learning",
    "deep learning": "deep learning",
    "github actions": "github actions",
    "c sharp": "c#",
    "ci cd": "ci/cd",
}
# Slash-joined terms that are one thing, not two alternatives.
NO_SPLIT = frozenset({"ci/cd", "tcp/ip", "i/o", "a/b", "and/or", "n/a", "client/server", "24/7"})

# Unambiguous technologies, used only as neighbouring evidence for an ambiguous word.
KNOWN_TECH = (
    frozenset(
        {
            "python", "java", "javascript", "typescript", "rust", "kotlin", "scala", "php", "sql",
            "c#", "c++", "f#", ".net", "postgresql", "mysql", "mongodb", "redis", "kafka",
            "rabbitmq", "docker", "kubernetes", "terraform", "aws", "gcp", "azure", "linux", "git",
            "graphql", "grpc", "fastapi", "django", "flask", "airflow", "snowflake", "dbt",
            "pytorch", "tensorflow", "nodejs", "nextjs", "vue", "angular", "rails",
        }
    )
    | frozenset(ALIASES.values())
    | frozenset(LIST_ONLY_ALIASES.values())
) - AMBIGUOUS_WORDS

# After the ambiguous word, these make it ordinary English ("go live", "react to", "spark interest").
COLLOCATIONS: dict[str, frozenset[str]] = {
    "go": frozenset(
        "to live through into ahead back forward beyond wrong over out up down off away".split()
    ),
    "react": frozenset("to quickly fast well poorly against differently positively appropriately".split()),
    "spark": frozenset("interest ideas discussion innovation curiosity growth change joy conversations".split()),
    "node": frozenset("in of tree graph count level".split()),
    "swift": frozenset("action response resolution delivery recovery decision progress".split()),
    "ruby": frozenset("red".split()),
}
# After the ambiguous word, these show it is a technology ("Go services", "React components").
TECH_NOUNS = frozenset(
    """services service microservices api apis backend frontend runtime sdk cli jobs pipelines pipeline
    streaming components hooks apps app application applications ecosystem packages library libraries
    framework tooling migration rewrite codebase code language programming developer developers
    engineer engineers ios""".split()
)
_LANGUAGE_NOUNS = frozenset("programming language compiler code packages script scripts library libraries".split())
_PREPOSITIONS = frozenset("in using with via on for".split())
_STRONG_PREPOSITIONS = frozenset("in using with via".split())
_CONJUNCTIONS = frozenset("and or".split())


def _known(word: str | None) -> bool:
    return word is not None and ALIASES.get(word, word) in KNOWN_TECH


def _word(tokens: Sequence[SurfaceToken], index: int) -> str | None:
    return tokens[index].surface.casefold() if 0 <= index < len(tokens) else None


def _starts_sentence(text: str, start: int) -> bool:
    # Scan back over spaces and bullet marks without copying the prefix: this runs once per
    # ambiguous word, so slicing would be quadratic on a long text.
    index = start - 1
    while index >= 0 and text[index] in " \t-*\u2022":
        index -= 1
    return index < 0 or text[index] in ".!?:;\n"


def _accepts_in_prose(tokens: Sequence[SurfaceToken], index: int, text: str) -> bool:
    """Whether an ambiguous word, in a sentence, is being used as a technology name."""
    token = tokens[index]
    surface, word = token.surface, token.surface.casefold()
    previous, following = _word(tokens, index - 1), _word(tokens, index + 1)
    gap_before = text[tokens[index - 1].end : token.start] if index else ""
    gap_after = text[token.end : tokens[index + 1].start] if index + 1 < len(tokens) else ""
    sentence_start = _starts_sentence(text, token.start)

    if word in ("c", "r"):
        # Single letters need the capital and a programming cue: "in R", "Embedded C and C++".
        if surface != word.upper() or sentence_start or "&" in gap_before + gap_after:
            return False  # lower case, sentence-initial, or R&D
        if previous in _PREPOSITIONS or following in _LANGUAGE_NOUNS:
            return True
        if _known(following) and ("," in gap_after or "/" in gap_after):
            return True
        if following in _CONJUNCTIONS and _known(_word(tokens, index + 2)):
            return True
        if previous in _CONJUNCTIONS and _known(_word(tokens, index - 2)):
            return True
        return _known(previous) and ("," in gap_before or "/" in gap_before)

    if following in COLLOCATIONS.get(word, frozenset()):
        return False
    capitalised = surface[:1].isupper()
    tech_noun_next = following in TECH_NOUNS
    if sentence_start:
        return capitalised and tech_noun_next
    if not capitalised:
        return previous in _STRONG_PREPOSITIONS
    return (
        previous in _PREPOSITIONS
        or previous in _CONJUNCTIONS
        or "," in gap_before
        or "/" in gap_before
        or tech_noun_next
        or (_known(following) and "," in gap_after)
        or (following in _CONJUNCTIONS and _known(_word(tokens, index + 2)))
        or (previous in _CONJUNCTIONS and _known(_word(tokens, index - 2)))
    )


def _key(folded: str, context: str) -> str:
    if context == "list" and folded in LIST_ONLY_ALIASES:
        return LIST_ONLY_ALIASES[folded]
    return ALIASES.get(folded, folded)


def _single_keys(
    tokens: Sequence[SurfaceToken],
    index: int,
    text: str,
    context: str,
    surface: str,
    *,
    sibling_known: bool = False,
) -> list[str]:
    folded = surface.casefold()
    if not any(ch.isalpha() for ch in folded):
        return []
    if folded in AMBIGUOUS_WORDS:
        if context == "list" or sibling_known or _accepts_in_prose(tokens, index, text):
            return [_key(folded, context)]
        return []
    return [_key(folded, context)]


def skill_keys(text: str, context: str = "prose") -> frozenset[str]:
    """Canonical skill keys present in `text`. `context` is "list" or "prose" (see the module doc).

    Every token becomes a key (unknown words simply map to themselves), so matching a job's skill
    is a set lookup. Ambiguous English words are filtered by the policy in prose.
    """
    if context not in ("list", "prose"):
        raise ValueError("context must be 'list' or 'prose'")
    keys: set[str] = set()
    for phrase, key in PHRASE_ALIASES.items():
        if contains_term(text, phrase):
            keys.add(key)
    tokens = surface_tokens(text)
    for index, token in enumerate(tokens):
        surface = token.surface
        folded = surface.casefold()
        if "/" in surface and folded not in NO_SPLIT and folded not in ALIASES:
            parts = [part for part in surface.split("/") if part]
            # "C/C++" and "Go/Rust": a sibling that is clearly a technology vouches for the rest.
            sibling_known = any(_known(ALIASES.get(p.casefold(), p.casefold())) for p in parts)
            for part in parts:
                keys.update(
                    _single_keys(tokens, index, text, context, part, sibling_known=sibling_known)
                )
        else:
            keys.update(_single_keys(tokens, index, text, context, surface))
    return frozenset(keys)


def _canonical_phrase(part: str) -> str:
    # Trailing punctuation goes ("Go."), but a leading dot is part of the name (".NET", which
    # skill_keys reads as ".net"): stripping it made every .NET requirement unmatchable.
    folded = " ".join(part.casefold().split()).strip(" ,;:").rstrip(".").strip()
    if folded in PHRASE_ALIASES:
        return PHRASE_ALIASES[folded]
    if folded in LIST_ONLY_ALIASES:
        return LIST_ONLY_ALIASES[folded]
    return ALIASES.get(folded, folded)


def requirement_alternatives(skill: str) -> tuple[str, ...]:
    """The keys that satisfy one skill a job asks for. Any one of them is enough.

    "AWS/GCP" and "Go or Rust" are alternatives. A bracketed list is examples, not extra
    requirements: "SQL (Postgres, MySQL)" asks for SQL. A slash inside a known term ("CI/CD") is
    not a split. Multi-word phrases stay whole and are matched as phrases.
    """
    text = " ".join(skill.split())
    outside = " ".join(re.sub(r"\([^)]*\)", " ", text).split()) or text
    folded = outside.casefold()
    if folded in NO_SPLIT or folded in ALIASES or folded in PHRASE_ALIASES:
        parts = [outside]
    else:
        parts = re.split(r"\s+or\s+|\s*/\s*", outside, flags=re.IGNORECASE)
    alternatives: list[str] = []
    for part in parts:
        key = _canonical_phrase(part)
        if key and key not in alternatives:
            alternatives.append(key)
    return tuple(alternatives)


def satisfied_by(alternatives: Sequence[str], keys: frozenset[str], text: str) -> bool:
    """Whether a fact, described by its skill keys and its text, satisfies a requirement."""
    for alternative in alternatives:
        if alternative in keys:
            return True
        if " " in alternative and contains_term(text, alternative):
            return True
    return False
