"""Versioned read transactions and lookups shared by search and domain readers."""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
import json
from pathlib import Path
import sqlite3
from typing import Any, Collection, Iterator

from ..core import storage
from ..core.text_utils import normalize
from .manifest import Manifest, manifest


SCHEMA_VERSION = 21  # Rebuild old postings and heading context with receipt visibility.


def database_path(root: Path, filename: str = "search.sqlite3") -> Path:
    if not root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {root}")
    return storage.inside_vault(root, Path(".second-brain") / filename)


def connect(path: Path, *, read_only: bool = True) -> closing[sqlite3.Connection]:
    db = sqlite3.connect(path.as_uri() + ("?mode=ro" if read_only else ""), uri=True, timeout=15)
    db.create_function("fold", 1, normalize)
    db.row_factory = sqlite3.Row
    return closing(db)


def signature(db: sqlite3.Connection, snapshot: Manifest, *, version: int = SCHEMA_VERSION) -> str | None:
    if db.execute("PRAGMA user_version").fetchone()[0] != version:
        return None
    # A partially lost database can retain metadata and its matching signature.
    db.execute("""SELECT documents.key,documents.is_snapshot,lines.key,fragments.rowid FROM documents,lines,fragments LIMIT 0""")
    db.execute("""SELECT path FROM org_entities LIMIT 0""")
    db.execute("""SELECT source_id FROM private_source_refs LIMIT 0""")
    row = db.execute("SELECT signature FROM metadata").fetchone()
    # Each input has one document row, even an unreadable card. Check counts
    # only on a matching digest: additions and deletions normally differ.
    if row and row[0] == snapshot.signature:
        if db.execute("SELECT count(*) FROM documents").fetchone()[0] != len(snapshot.files):
            return None
    return str(row[0]) if row else None


@contextmanager
def fresh(root: Path, database: Path, *, version: int = SCHEMA_VERSION) -> Iterator[sqlite3.Connection | None]:
    """Pin one read transaction if all source stamps and the schema match.

    A read never creates, migrates or invalidates a file. Close stale handles
    before returning control to a caller that may replace the catalogue.
    """
    if database.is_file():
        snapshot = manifest(root)
        with connect(database) as db:
            db.execute("BEGIN")
            try:
                current = signature(db, snapshot, version=version) == snapshot.signature
            except sqlite3.DatabaseError:
                current = False
            if current:
                yield db
                return
    yield None


@contextmanager
def optional(root: Path, *, version: int = SCHEMA_VERSION) -> Iterator[sqlite3.Connection | None]:
    """Use Markdown when the disposable index is missing, stale or unreadable."""
    if (root / storage.PENDING_JOURNAL).exists():
        yield None
        return
    with ExitStack() as stack:
        try:
            db = stack.enter_context(fresh(root, database_path(root), version=version))
        except (OSError, ValueError, sqlite3.Error):
            db = None
        yield db


def organization_rows(db: sqlite3.Connection) -> list[sqlite3.Row] | None:
    """Return shared org fields only if every candidate has exactly one projection."""
    docs, entities = db.execute(
        """SELECT (SELECT count(*) FROM documents WHERE path GLOB 'People/*'),
                  (SELECT count(*) FROM org_entities)"""
    ).fetchone()
    if docs != entities:
        return None
    rows = db.execute(
        """SELECT e.entity_type, e.id, e.path, e.title, e.aliases, e.role, e.focus, e.contacts,
                  e.status, e.placement, e.group_kind, e.summary, e.external_id,
                  e.parent_id, e.manager_id, e.lead_ids, e.member_ids
             FROM org_entities e JOIN documents d ON d.path=e.path
            WHERE e.path GLOB 'People/*' AND d.person_warning=0
              AND e.entity_type IN ('person','team') AND d.type=e.entity_type AND d.id=e.id"""
    ).fetchall()
    return rows if len(rows) == docs else None


def record_path(root: Path, relative: str) -> Path:
    parts = Path(relative).parts
    if not parts or parts[0] not in storage.KINDS.values() or ".." in parts or Path(relative).suffix.lower() != ".md":
        raise ValueError("Недопустимый путь карточки в каталоге. Пересоберите индекс.")
    return storage.inside_vault(root, relative)


def find(db: sqlite3.Connection, identifier: str) -> sqlite3.Row:
    rows = list(db.execute("SELECT path,type FROM documents WHERE id=? AND type IN ('direction','note','project')",
                           (identifier,)))
    if len(rows) > 1:
        raise storage.ConflictError(storage.duplicate_message([row["path"] for row in rows]))
    if not rows:
        raise FileNotFoundError(f"Запись не найдена: {identifier}")
    row: sqlite3.Row = rows[0]
    return row


def catalogue_paths(root: Path, kind: str, folder: str, identifiers: Collection[str]) -> list[Path] | None:
    """Resolve specific managed IDs via the warm unified SQLite catalogue, or None to fall back."""
    if not identifiers:
        return []
    prefix = folder.rstrip("/") + "/"
    with optional(root) as db:
        if db is None:
            return None
        try:
            # An unindexed or misplaced card needs the normal Markdown reader's
            # validation. Never use a cached path outside the requested folder.
            if db.execute(
                """SELECT 1 FROM documents
                   WHERE (instr(path, ?) = 1 AND type IS NULL)
                      OR (type=? AND (id IS NULL OR instr(path, ?) != 1))
                   LIMIT 1""", (prefix, kind, prefix),
            ).fetchone():
                return None
            dup = db.execute(
                "SELECT id FROM documents WHERE type=? AND id IS NOT NULL GROUP BY id HAVING count(*)>1 LIMIT 1",
                (kind,),
            ).fetchone()
            if dup is not None:
                raise ValueError(f"Один ID найден в нескольких файлах: {dup[0]}")
            wanted = list(identifiers)
            placeholders = ",".join("?" for _ in wanted)
            rows = db.execute(
                f"SELECT path FROM documents WHERE type=? AND id IN ({placeholders}) ORDER BY path", (kind, *wanted),
            ).fetchall()
            paths = [Path(row["path"]) for row in rows]
            if any(path.is_absolute() or ".." in path.parts or path.suffix.lower() != ".md" for path in paths):
                return None
            return [storage.inside_vault(root, path) for path in paths]
        except sqlite3.DatabaseError:
            return None


def _scope_filter(db: sqlite3.Connection, scope: Collection[str] | None, column: str) -> str:
    if scope is None:
        return "1"
    # Keep arbitrary-sized selections in the connection instead of interpolating IDs.
    db.create_function("in_scope", 1, scope.__contains__)
    return f"in_scope({column})"


def records(root: Path, db: sqlite3.Connection, *, kind: str | None = None, direction: str | None = None,
            scope: Collection[str] | None = None) -> Iterator[tuple[Path, dict[str, Any]]]:
    # Match the established folder and os.walk order, including cards moved to subfolders.
    folders = {folder: pos for pos, folder in enumerate(storage.KINDS.values())}
    def order(row: sqlite3.Row) -> tuple[int, list[str], str]:
        parts = row["path"].split("/")
        return folders[parts[0]], parts[1:-1], parts[-1]
    permitted = _scope_filter(db, scope, "CASE WHEN type='direction' THEN id ELSE direction END")
    rows = db.execute(f"""SELECT path,id,type,title,aliases,direction,revision FROM documents
                         WHERE type IN ('direction','note','project') AND (? IS NULL OR type=?)
                         AND (? IS NULL OR direction=?) AND {permitted}""", (kind, kind, direction, direction))
    for row in sorted(rows, key=order):
        record = dict(row)
        path = record_path(root, record.pop("path"))
        record["aliases"] = json.loads(record["aliases"])
        yield path, record
