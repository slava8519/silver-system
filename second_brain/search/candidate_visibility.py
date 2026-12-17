"""Filter FTS hits against current source permissions before ranking and pagination."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any

from ..core import archive_reader, state_store
from .line_reader import document_text


def _hidden(root: Path, path: str, records: dict[Path, Any]) -> set[int] | None:
    if archive_reader.archive_path(path):
        # A cold part without managed entries needs no Markdown or owner lookup.
        state = state_store.read_archive_state(root, "history", archive_reader.archive_state_key(path))
        if state and state.get("archivePath") == path:
            origin = state.get("origin")
            if isinstance(origin, dict) and not origin.get("entries"):
                return set()
    raw, shared = document_text(root, path, records=records)
    if raw == shared:
        return set()
    before, after = raw.splitlines(), shared.splitlines()
    if len(before) != len(after):
        return None
    return {n for n, (old, current) in enumerate(zip(before, after), 1) if old != current}


def register_line_filter(root: Path, db: sqlite3.Connection) -> None:
    """One view per matching document, scoped to this query and both FTS passes."""
    blocked: dict[str, set[int] | None] = {}
    records: dict[Path, Any] = {}

    def shared_line(path: str, number: int) -> bool:
        if path not in blocked:
            try:
                with state_store.read_snapshot():
                    blocked[path] = _hidden(root, path, records)
            except (OSError, ValueError):
                blocked[path] = None
        hidden = blocked[path]
        return hidden is not None and number not in hidden

    db.create_function("shared_line", 2, shared_line)
