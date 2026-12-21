"""Narrow target lookup for people and teams without reading profiles or facts."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from ..core import state_store, storage
from ..core.types import Record
from .people_facts import is_single_line


def resolve_context_target(root: Path | str, kind: str, identifier: str) -> dict[str, str] | None:
    """Resolve a person or team target under caller's lock, returning only (kind, id, revision)."""
    if kind not in ("person", "team"):
        raise ValueError("Проверьте тип цели.")
    if not is_single_line(identifier):
        raise ValueError("Укажите корректный ID цели.")
    vault_root = Path(root).resolve()
    pending = storage.previous_versions(vault_root)
    matches: list[Record] = []
    for path in storage.versioned_paths(vault_root, ("People",), pending):
        if any(part.startswith(".") for part in path.relative_to(vault_root).parts):
            continue
        data = storage.read_version(path, pending)
        header = storage.read_header_from(BytesIO(data))
        if not storage.header_has(header, b"id:", identifier):
            continue
        try:
            record, _ = storage.parse_record(path, data, kinds=("person", "team"))
        except storage.UnmanagedMarkdown:
            continue
        if record["id"] == identifier:
            matches.append(record)
    if len(matches) > 1:
        raise storage.ConflictError("invalid_scope")
    if not matches or matches[0]["type"] != kind:
        return None
    record = matches[0]
    state_store.apply_revision(vault_root, record)
    return {"kind": kind, "id": identifier, "revision": record["revision"]}
