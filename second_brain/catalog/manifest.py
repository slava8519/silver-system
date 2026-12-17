"""Freshness checks for all files contributing to the shared SQLite catalogue."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
from typing import Iterator, NamedTuple

from ..core import archive_reader, state_store, storage
from ..core.originals import PendingArrivals

StateStamps = dict[tuple[str, str], str]
_MD = frozenset({".md"})
_TEXT = frozenset({".md", ".txt"})


class Manifest(NamedTuple):
    files: dict[str, str]
    states: StateStamps
    archived: StateStamps
    signature: str


def stamp(info: os.stat_result) -> str:
    return f"{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}:{info.st_ino}"


def _walk(directory: Path, extensions: frozenset[str]) -> Iterator[tuple[Path, str]]:
    """One no-follow stat per candidate. Preserve the files-first traversal order."""
    with os.scandir(directory) as stream:
        entries = sorted(stream, key=lambda e: e.name)
    children = []
    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.is_dir(follow_symlinks=False):
            children.append(Path(entry.path))
        elif os.path.splitext(entry.name)[1].lower() in extensions:
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                yield Path(entry.path), stamp(info)
    for child in children:
        yield from _walk(child, extensions)


def people_files(root: Path) -> Iterator[tuple[Path, str]]:
    """Enumerate public file metadata only. The people domain owns all card parsing."""
    directory = storage.inside_vault(root, "People")
    if directory.is_dir():
        yield from _walk(directory, _MD)


def _vault_files(root: Path) -> Iterator[tuple[Path, str]]:
    for folder in (*storage.KINDS.values(), "Tasks", "Plans", "Reports", "Archive/Tasks"):
        directory = storage.inside_vault(root, folder)
        if directory.is_dir():
            yield from _walk(directory, _MD)
    for folder in ("Inbox", "Sources/Originals", "Sources/Extracted"):
        directory = storage.inside_vault(root, folder)
        if directory.is_dir():
            yield from _walk(directory, _TEXT)
    yield from people_files(root)
    for base in archive_reader.ARCHIVE_BASES:
        directory = storage.inside_vault(root, base)
        if directory.is_dir():
            for owner in sorted(directory.iterdir()):
                if owner.name.startswith(".") or owner.is_symlink() or not owner.is_dir():
                    continue
                for path in sorted(owner.iterdir()):
                    if archive_reader.archive_path(path.relative_to(root)) and not path.is_symlink() and path.is_file():
                        yield path, stamp(path.stat())


def _states(root: Path, base: str, buckets: dict[str, str]) -> StateStamps:
    result: StateStamps = {}
    directory = storage.inside_vault(root, base)
    if not directory.is_dir():
        return result
    for kind, bucket in buckets.items():
        # Receipts are not indexed, but determine the visibility of source lines.
        if kind in {"owner", "preference", "capture"}:
            continue
        folder = directory / bucket
        if folder.is_symlink() or not folder.is_dir():
            continue
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.startswith(".") or not entry.name.lower().endswith(".json"):
                    continue
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) or kind == "receipt":
                    result[(kind, entry.name)] = stamp(info)
    return result


def _receipt_stamps(root: Path, states: StateStamps) -> None:
    directory = storage.inside_vault(root, "Sources/Processed")
    if directory.is_dir():
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.endswith(".md") and len(entry.name) == 67:
                    states["processed", entry.name] = stamp(entry.stat(follow_symlinks=False))


def combined_stamp(base: str, states: StateStamps, doc_type: str | None, doc_id: str | None,
                   archived: StateStamps, *, revision: str | None = None) -> str:
    if doc_type in ("inbox", "original") and revision:
        journal = states.get(("receipt", revision + ".json"), "")
        receipt = states.get(("processed", revision + ".md"), "")
        return f"{base}|{journal}|{receipt}" if journal or receipt else base
    if not doc_id or not doc_type:
        return base
    try:
        fname = state_store.filename_for(doc_id)
    except ValueError:
        return base
    extra = archived.get(("task", fname)) if doc_type == "task_history" else states.get((doc_type, fname))
    return f"{base}|{extra}" if extra else base


def manifest(root: Path) -> Manifest:
    """Return file stamps and one deterministic signature for a complete catalogue."""
    digest = hashlib.sha256()
    states = _states(root, state_store.STATE_DIR, state_store.BUCKETS)
    _receipt_stamps(root, states)
    archived = _states(root, state_store.ARCHIVE_STATE_DIR, state_store.ARCHIVE_BUCKETS)
    files: dict[str, str] = {}
    pending = PendingArrivals(root)
    for path, current in _vault_files(root):
        if path in pending:
            continue
        relative = path.relative_to(root).as_posix()
        if archive_reader.archive_path(relative):
            key = state_store.filename_for(archive_reader.archive_state_key(relative))
            if ("history", key) in archived:
                current += "|" + archived["history", key]
        files[relative] = current
        digest.update(os.fsencode(relative) + b"\0" + current.encode() + b"\0")
    for prefix, mapping in ((b"state", states), (b"arcstate", archived)):
        for (kind, name), current in sorted(mapping.items()):
            digest.update(b"\0".join((prefix, kind.encode(), os.fsencode(name), current.encode(), b"")))
    return Manifest(files, states, archived, digest.hexdigest())
