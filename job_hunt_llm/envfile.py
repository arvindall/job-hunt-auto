"""Minimal, dependency-free .env parsing for local configuration.

Values are only ever held in memory and handed to the settings and factory code. Nothing here
prints or logs a value; warnings name variables only.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Iterable, Mapping

logger = logging.getLogger(__name__)


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not key.isidentifier():
            continue
        values[key] = _clean_value(value.strip())
    return values


def _clean_value(value: str) -> str:
    if value[:1] in ("'", '"'):
        closing = value.find(value[0], 1)
        if closing != -1:
            return value[1:closing]
    comment = value.find(" #")
    return value[:comment].rstrip() if comment != -1 else value


def default_env_paths(project_root: Path) -> list[Path]:
    """Repo-root `.env` first, then the legacy `resume-tailoring/.env`."""
    return [project_root / ".env", project_root / "resume-tailoring" / ".env"]


def load_env(
    paths: Iterable[Path],
    base_environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Merge env files. Precedence: non-empty process environment, then earlier files.

    A variable that is set in the process environment and differs from a non-empty value in
    a file is shadowed by the process environment. That is easy to miss (for example a stale
    key exported from a shell profile), so it is logged by name, never by value.
    """
    file_values: dict[str, str] = {}
    for path in reversed(list(paths)):
        if path.is_file():
            file_values.update(parse_env_text(path.read_text(encoding="utf-8")))

    source = os.environ if base_environ is None else base_environ
    process = {key: value for key, value in source.items() if value != ""}

    shadowed = sorted(
        name
        for name, value in file_values.items()
        if value != "" and name in process and process[name] != value
    )
    if shadowed:
        logger.warning(
            "The process environment overrides different values in .env for: %s. "
            "Unset them in your shell (or run `env -u NAME ...`) to use the .env values.",
            ", ".join(shadowed),
        )
    return {**file_values, **process}
