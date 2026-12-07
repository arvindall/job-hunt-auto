"""Content-addressed local cache kept under the ignored logs directory."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from typing import Any


def content_hash(value: dict[str, Any]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class CachedResponse:
    response_text: str
    created_at: str

    def is_fresh(self, ttl_seconds: int) -> bool:
        created = datetime.fromisoformat(self.created_at)
        return created + timedelta(seconds=ttl_seconds) > datetime.now(timezone.utc)


class ContentHashCache:
    def __init__(self, path: Path, ttl_seconds: int = 86_400) -> None:
        self.path = path
        self.ttl_seconds = ttl_seconds

    def get(self, key: str) -> CachedResponse | None:
        entries = self._read()
        raw = entries.get(key)
        if not isinstance(raw, dict):
            return None
        try:
            entry = CachedResponse(**raw)
        except TypeError:
            return None
        try:
            return entry if entry.is_fresh(self.ttl_seconds) else None
        except ValueError:
            return None

    def put(self, key: str, response_text: str) -> None:
        entries = self._read()
        entries[key] = asdict(
            CachedResponse(
                response_text=response_text,
                created_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.path.with_suffix(".tmp")
        temporary_path.write_text(
            json.dumps(entries, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        temporary_path.replace(self.path)

    def _read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}
