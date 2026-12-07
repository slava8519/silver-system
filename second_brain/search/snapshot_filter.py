"""Classify imported card snapshots vs raw originals in the SQLite search index."""

from __future__ import annotations

import os
import re
import sqlite3
import unicodedata
from urllib.parse import unquote

_SOURCE_ORIGINAL_RE = re.compile(
    r"^---\s*\n(?:[^\n]*\n){0,40}?source_original:\s*['\"]?(?:\[\[([^\]|#]+)|([^'\"\n#]+))",
    re.M,
)
_ORIG_FM_TYPE_RE = re.compile(
    r"^---\s*\n(?:[^\n]*\n){0,25}?type:\s*['\"]?([^\s'\"]+)",
    re.M,
)
_LIVE_NON_ORIGINAL_TYPES = frozenset({
    "direction",
    "project",
    "note",
    "unmanaged",
    "person",
    "team",
    "task",
    "plan",
    "objective",
    "key_result",
    "gantt_group",
    "report_issue",
    "weekly_review",
    "project_history",
    "direction_history",
    "task_history",
})


def _nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def extract_source_original(raw_text: str) -> str | None:
    """Extract normalized Sources/Originals/... path from YAML source_original, if present."""
    if not raw_text or not raw_text.startswith("---"):
        return None
    head = raw_text[:3000]
    match = _SOURCE_ORIGINAL_RE.match(head)
    if not match:
        return None
    target = (match.group(1) or match.group(2) or "").strip()
    if not target:
        return None
    target = _nfc(unquote(target))
    if not target.startswith("Sources/Originals/"):
        return None
    return target


def extract_original_fm_type(raw_text: str) -> str | None:
    """Return lowercased YAML frontmatter 'type:' value of an original file, or None."""
    if not raw_text or not raw_text.startswith("---"):
        return None
    match = _ORIG_FM_TYPE_RE.match(raw_text[:1500])
    if not match:
        return None
    return match.group(1).strip().lower() or None


def refresh_snapshot_flags(db: sqlite3.Connection) -> None:
    """Update documents.is_snapshot for all indexed originals without extra disk reads.

    Marks an original as a migration/card snapshot (is_snapshot=1) when:
    1. Any live vault document links to it via frontmatter ``source_original:``.
    2. It lives under ``Sources/Originals/Import/`` with non-raw YAML ``type:`` and its
       cleaned basename matches a live working document in the vault.
    3. Its SHA-256 ``revision`` matches another original already classified as a snapshot.
    """
    so_targets: set[str] = set()
    live_basenames: set[str] = set()
    originals: list[tuple[int, str, str | None, str | None, int]] = []

    for row in db.execute(
        "SELECT key, path, type, revision, source_original, orig_fm_type, is_snapshot FROM documents"
    ).fetchall():
        dtype = row["type"]
        if dtype == "original":
            originals.append((
                int(row["key"]),
                row["path"],
                row["revision"],
                row["orig_fm_type"],
                int(row["is_snapshot"]),
            ))
            continue
        if dtype in _LIVE_NON_ORIGINAL_TYPES:
            live_basenames.add(_nfc(os.path.basename(row["path"])))
            so = row["source_original"]
            if so:
                so_targets.add(_nfc(so))

    if not originals:
        return

    snap_keys: set[int] = set()
    snap_revs: set[str] = set()
    for key, path, rev, fm_type, _ in originals:
        is_snap = _nfc(path) in so_targets
        if not is_snap and path.startswith("Sources/Originals/Import/") and fm_type and fm_type != "raw":
            bn = _nfc(os.path.basename(path))
            clean = bn.split(" · ", 1)[1] if " · " in bn else bn
            if clean in live_basenames:
                is_snap = True
        if is_snap:
            snap_keys.add(key)
            if rev:
                snap_revs.add(rev)

    if snap_revs:
        for key, _, rev, _, _ in originals:
            if rev and rev in snap_revs:
                snap_keys.add(key)

    updates: list[tuple[int, int]] = []
    for key, _, _, _, old_flag in originals:
        desired = 1 if key in snap_keys else 0
        if desired != old_flag:
            updates.append((desired, key))
    if updates:
        db.executemany("UPDATE documents SET is_snapshot=? WHERE key=?", updates)
