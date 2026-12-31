"""Publish related vault edits atomically under the vault lock.

While a transaction is pending, readers see the previous generation.
After a process interruption the next writer restores that generation. The
journal exists only until every replacement has succeeded.

Delegates directly to storage's Layer-1 transaction primitives (one-way import:
plan_transaction -> storage).
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import storage

_PENDING = storage.PENDING_JOURNAL
_journal = storage.tx_journal
_allowed_path = storage.tx_allowed_path
_read_journal = storage.tx_read_journal
previous_versions = storage.previous_versions
recover = storage.recover_transaction
publish = storage.publish_transaction


def build_tx_entry(
    root: Path,
    path: Path,
    before: bytes | None,
    after: bytes | None,
    *,
    record_kind: str | None,
    record_id: str | None,
    paired_path: Path | None = None,
    private: bool | None = None,
) -> dict[str, Any]:
    """Build a canonical snake_case operation-journal entry dict for a file mutation."""
    action = "create" if before is None else ("delete" if after is None else "update")
    entry: dict[str, Any] = {
        "rel_path": path.relative_to(root).as_posix(),
        "record_kind": record_kind,
        "record_id": record_id,
        "action": action,
        "before_bytes": before,
        "after_bytes": after,
        "paired_path": paired_path.relative_to(root).as_posix() if paired_path is not None else None,
    }
    if private is not None:
        entry["private"] = bool(private)
    return entry


def build_camel_tx_entry(
    root: Path,
    op: Sequence[Any],
    *,
    record_kind: str | None,
    record_id: str | None,
) -> dict[str, Any]:
    """Build a camelCase transaction entry dict from a (path, before, after[, paired]) tuple."""
    path: Path = op[0]
    before: bytes | None = op[1]
    after: bytes | None = op[2]
    paired: Path | None = op[3] if len(op) == 4 else None
    action = "create" if before is None else ("delete" if after is None else "update")
    return {
        "relPath": path.relative_to(root).as_posix(),
        "recordKind": record_kind,
        "recordId": record_id,
        "action": action,
        "beforeBytes": before,
        "afterBytes": after,
        "pairedPath": paired.relative_to(root).as_posix() if paired is not None else None,
    }


def build_file_guards(
    entries: Sequence[Mapping[str, Any]],
    *,
    include_absent: bool = True,
) -> list[dict[str, Any]]:
    """Build file_sha256 / file_absent guards from snake_case or camelCase tx entries."""
    guards: list[dict[str, Any]] = []
    for entry in entries:
        after_bytes = entry["after_bytes"] if "after_bytes" in entry else entry.get("afterBytes")
        rel_path = entry["rel_path"] if "rel_path" in entry else entry["relPath"]
        record_kind = entry["record_kind"] if "record_kind" in entry else entry.get("recordKind")
        record_id = entry["record_id"] if "record_id" in entry else entry.get("recordId")
        if after_bytes is None:
            if include_absent:
                guards.append({
                    "guard_type": "file_absent",
                    "target_kind": record_kind,
                    "target_id": record_id,
                    "rel_path": rel_path,
                    "expected": {"absent": True},
                })
        else:
            guards.append({
                "guard_type": "file_sha256",
                "target_kind": record_kind,
                "target_id": record_id,
                "rel_path": rel_path,
                "expected": {
                    "sha256": hashlib.sha256(after_bytes).hexdigest(),
                    "byteLen": len(after_bytes),
                },
            })
    return guards
