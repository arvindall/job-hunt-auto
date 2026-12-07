"""Where personal data may be written, and how.

The facts file, the review report and tailored resumes all hold the owner's real career history,
and this repository is public. Anything that writes such a file goes through these two helpers:
`is_private_location` says whether git would ignore the path (or it lies outside the repository),
and `write_private` creates the file readable by its owner only.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess


def is_private_location(path: Path, repo_root: Path) -> bool:
    """True when `path` is outside the repository or git ignores it, so it cannot be committed
    by accident. Pass a file path: directory-only patterns such as `private/` match files in it."""
    resolved, root = path.resolve(), repo_root.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        return True
    result = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", "--", str(resolved)], capture_output=True
    )
    return result.returncode == 0


def write_private(path: Path, text: str) -> None:
    """Write owner-only: the file is created with mode 600, so it is never briefly readable by
    others. A pre-existing file keeps its old mode until the chmod below tightens it."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o600)
