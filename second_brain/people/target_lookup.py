"""Narrow target lookup for people and teams without reading profiles or facts."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from io import BytesIO
from pathlib import Path

from ..core import state_store, storage
from ..core.types import Record
from .people_facts import is_single_line

_HASH_CHUNK_SIZE = 65536


@dataclass(frozen=True)
class PeopleTargetIndex:
    """In-memory header index of People/ records keyed by scalar id for one operation."""

    vault_root: Path
    by_id: dict[str, tuple[tuple[Path, bytes, bytes | None], ...]]
    pending: storage.PreviousVersions


def _stream_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(_HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _extract_header_ids(header: bytes) -> list[str]:
    lines = header.splitlines()
    if not lines or not storage.frontmatter_start(lines[0]):
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for line in lines[1:]:
        if line in (b"---", b"..."):
            break
        if line.startswith(b"id:"):
            try:
                value = storage.parse_scalar(line[3:].decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if value and value not in seen:
                seen.add(value)
                ids.append(value)
    return ids


def _read_header_bytes(path: Path, pending: storage.PreviousVersions) -> tuple[bytes, bytes | None]:
    if path in pending:
        data = storage.read_version(path, pending)
        return storage.read_header_from(BytesIO(data)), data
    return storage.read_header(path), None


def _read_person_header(
    path: Path,
    pending: storage.PreviousVersions,
    *,
    expected_id: str | None = None,
) -> tuple[Record, bytes | None] | None:
    header, pending_data = _read_header_bytes(path, pending)
    if expected_id is not None and not storage.header_has(header, b"id:", expected_id):
        return None
    try:
        record, _ = storage.parse_record(path, header, kinds=("person", "team"))
    except storage.UnmanagedMarkdown:
        return None
    return record, pending_data


def _finalize_target(
    vault_root: Path,
    kind: str,
    identifier: str,
    matches: list[tuple[Path, Record, bytes | None]],
) -> dict[str, str] | None:
    if len(matches) > 1:
        raise storage.ConflictError("invalid_scope")
    if not matches or matches[0][1]["type"] != kind:
        return None
    match_path, _, pending_data = matches[0]
    md_rev = hashlib.sha256(pending_data).hexdigest() if pending_data is not None else _stream_sha256(match_path)
    revision = state_store.effective_revision(vault_root, kind, identifier, md_rev)
    return {"kind": kind, "id": identifier, "revision": revision}


def index_people_targets(
    root: Path | str,
    *,
    pending: storage.PreviousVersions | None = None,
) -> PeopleTargetIndex:
    """Build a single-pass header-only index over People/ under caller's lock."""
    vault_root = Path(root).resolve()
    effective_pending = storage.previous_versions(vault_root) if pending is None else pending
    grouped: dict[str, list[tuple[Path, bytes, bytes | None]]] = {}
    for path in storage.versioned_paths(vault_root, ("People",), effective_pending):
        if any(part.startswith(".") for part in path.relative_to(vault_root).parts):
            continue
        header, pending_data = _read_header_bytes(path, effective_pending)
        for identifier in _extract_header_ids(header):
            grouped.setdefault(identifier, []).append((path, header, pending_data))
    by_id = {identifier: tuple(entries) for identifier, entries in grouped.items()}
    return PeopleTargetIndex(vault_root=vault_root, by_id=by_id, pending=effective_pending)


def resolve_indexed_context_target(
    index: PeopleTargetIndex,
    kind: str,
    identifier: str,
) -> dict[str, str] | None:
    """Resolve a person or team target from a prebuilt PeopleTargetIndex."""
    if kind not in ("person", "team"):
        raise ValueError("Проверьте тип цели.")
    if not is_single_line(identifier):
        raise ValueError("Укажите корректный ID цели.")
    candidates = index.by_id.get(identifier, ())
    if not candidates:
        return None
    matches: list[tuple[Path, Record, bytes | None]] = []
    for path, header, pending_data in candidates:
        try:
            record, _ = storage.parse_record(path, header, kinds=("person", "team"))
        except storage.UnmanagedMarkdown:
            continue
        if record["id"] == identifier:
            matches.append((path, record, pending_data))
    return _finalize_target(index.vault_root, kind, identifier, matches)


def resolve_context_target_title(
    index: PeopleTargetIndex,
    kind: str,
    identifier: str,
) -> str | None:
    """Resolve a person or team title from a prebuilt PeopleTargetIndex header-only."""
    if kind not in ("person", "team") or not is_single_line(identifier):
        return None
    candidates = index.by_id.get(identifier, ())
    if not candidates:
        return None
    matches: list[Record] = []
    for path, header, _ in candidates:
        try:
            record, _ = storage.parse_record(path, header, kinds=("person", "team"))
        except (storage.UnmanagedMarkdown, storage.UnsupportedSchema, ValueError):
            continue
        if record["id"] == identifier:
            matches.append(record)
    if len(matches) != 1 or matches[0]["type"] != kind:
        return None
    title = matches[0].get("title")
    return str(title) if isinstance(title, str) and title.strip() else None


def resolve_context_target(root: Path | str, kind: str, identifier: str) -> dict[str, str] | None:
    """Resolve a person or team target under caller's lock, returning only (kind, id, revision)."""
    if kind not in ("person", "team"):
        raise ValueError("Проверьте тип цели.")
    if not is_single_line(identifier):
        raise ValueError("Укажите корректный ID цели.")
    vault_root = Path(root).resolve()
    pending = storage.previous_versions(vault_root)
    matches: list[tuple[Path, Record, bytes | None]] = []
    for path in storage.versioned_paths(vault_root, ("People",), pending):
        if any(part.startswith(".") for part in path.relative_to(vault_root).parts):
            continue
        parsed = _read_person_header(path, pending, expected_id=identifier)
        if parsed is None:
            continue
        record, pending_data = parsed
        if record["id"] == identifier:
            matches.append((path, record, pending_data))
    return _finalize_target(vault_root, kind, identifier, matches)
