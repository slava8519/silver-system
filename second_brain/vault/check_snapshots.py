"""Bounded, per-vault diagnostic snapshots in the current user's OS cache."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
import uuid


_KEEP = 8
_CONNECT_TIMEOUT = 15.0
_BUSY_TIMEOUT_MS = 15000
_MISSING = "Сохранённая проверка недоступна. Запустите новую проверку."
_READ_ERROR = "Не удалось прочитать сохранённый снимок проверки."


def _database(root: Path) -> Path:
    configured = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME")
    if configured and Path(configured).is_absolute():
        base = Path(configured)
    elif os.name == "nt":
        base = Path.home() / "AppData/Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Caches"
    else:
        base = Path.home() / ".cache"
    vault_key = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
    folder = (base / "second-brain" / "checks" / vault_key).resolve()
    if folder == root or root in folder.parents:
        raise ValueError("Для сохранённой проверки укажите каталог кеша вне хранилища.")
    return folder / "results.sqlite3"


def _encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _connect(path: Path, *, readonly: bool) -> sqlite3.Connection:
    if readonly:
        if path.is_symlink() or not path.exists() or not path.is_file():
            raise OSError("Snapshot database is unavailable.")
    db = sqlite3.connect(path, timeout=_CONNECT_TIMEOUT)
    try:
        db.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        if readonly:
            db.execute("PRAGMA query_only = ON")
    except Exception:
        db.close()
        raise
    return db


def save(root: Path, summary: Mapping[str, Any], issues: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    path = _database(root)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    identifier = uuid.uuid4().hex
    metadata: dict[str, Any] = {**summary, "snapshot": identifier}
    try:
        db = _connect(path, readonly=False)
        try:
            with db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute("CREATE TABLE IF NOT EXISTS checks (id TEXT PRIMARY KEY, metadata TEXT, total INTEGER)")
                db.execute("CREATE TABLE IF NOT EXISTS issues (check_id TEXT REFERENCES checks(id) ON DELETE CASCADE,"
                           " position INTEGER, finding TEXT, PRIMARY KEY(check_id, position))")
                db.execute("INSERT INTO checks VALUES (?, ?, ?)", (identifier, _encode(metadata), len(issues)))
                db.executemany("INSERT INTO issues VALUES (?, ?, ?)",
                               ((identifier, n, _encode(issue)) for n, issue in enumerate(issues)))
                db.execute("DELETE FROM checks WHERE rowid NOT IN (SELECT rowid FROM checks ORDER BY rowid DESC LIMIT ?)",
                           (_KEEP,))
        finally:
            db.close()
    except sqlite3.Error as error:
        raise ValueError("Не удалось сохранить результат проверки в локальном кеше.") from error
    return metadata


def read(root: Path, identifier: str, limit: int, offset: int) -> dict[str, Any]:
    if not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{32}", identifier):
        raise ValueError("Укажите ID сохранённой проверки или new для нового прохода.")
    path = _database(root)
    if path.is_symlink() or not path.exists() or not path.is_file():
        raise ValueError(_MISSING)
    try:
        db = _connect(path, readonly=True)
        try:
            with db:
                db.execute("BEGIN")
                row = db.execute("SELECT metadata,total FROM checks WHERE id=?", (identifier,)).fetchone()
                if row is None:
                    raise ValueError(_MISSING)
                metadata_raw, total = row
                rows = db.execute("SELECT finding FROM issues WHERE check_id=? AND position>=? ORDER BY position LIMIT ?",
                                  (identifier, min(offset, total), limit))
                items = [json.loads(finding) for finding, in rows]
        finally:
            db.close()
        metadata = json.loads(metadata_raw)
        if not isinstance(metadata, dict):
            raise ValueError(_MISSING)
    except (sqlite3.Error, OSError, ValueError, TypeError) as error:
        raise ValueError(_MISSING) from error
    return {**metadata, "issues": {"items": items, "total": total, "truncated": offset + len(items) < total}}


def latest_status(root: Path | str) -> tuple[dict[str, Any] | None, str | None]:
    """Return (latest snapshot metadata, safe diagnostic read error) without creating a DB."""
    vault_root = Path(root)
    try:
        path = _database(vault_root)
    except ValueError as error:
        return None, str(error)
    except OSError:
        return None, _READ_ERROR
    try:
        if path.is_symlink():
            return None, _READ_ERROR
        if not path.exists():
            return None, None
        if not path.is_file():
            return None, _READ_ERROR
    except OSError:
        return None, _READ_ERROR
    try:
        db = _connect(path, readonly=True)
        try:
            row = db.execute("SELECT metadata, total FROM checks ORDER BY rowid DESC LIMIT 1").fetchone()
        finally:
            db.close()
    except (sqlite3.Error, OSError):
        return None, _READ_ERROR
    if row is None:
        return None, None
    try:
        metadata_raw, issues_total = row
        if not isinstance(metadata_raw, str):
            return None, _READ_ERROR
        metadata = json.loads(metadata_raw)
        if not isinstance(metadata, dict):
            return None, _READ_ERROR
        if not isinstance(issues_total, int) or isinstance(issues_total, bool):
            return None, _READ_ERROR
        sync = metadata.get("sync")
        if sync is not None and not isinstance(sync, dict):
            return None, _READ_ERROR
    except (ValueError, TypeError):
        return None, _READ_ERROR
    return {
        "snapshot": metadata.get("snapshot"),
        "status": metadata.get("status"),
        "checkedAt": metadata.get("checkedAt"),
        "checked": metadata.get("checked"),
        "issuesTotal": issues_total,
        "scope": metadata.get("scope"),
        "sync": sync,
    }, None


def latest(root: Path | str) -> dict[str, Any] | None:
    """Return metadata for the most recent cached vault check, or None when unavailable."""
    snapshot, _ = latest_status(root)
    return snapshot
