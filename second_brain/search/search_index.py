"""Disposable SQLite catalogue and line index derived from the searchable Markdown files."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import AbstractContextManager, ExitStack, contextmanager
from pathlib import Path
from typing import Any, Iterator, Literal, overload
from urllib.parse import unquote

from . import org_index, snapshot_filter
from .source_visibility import original_matches
from ..people.visibility_api import indexed_private_refs
from ..catalog import api as catalog
from ..catalog.api import (
    Manifest, StateStamps, catalogue_paths as catalogue_paths, combined_stamp,
    find as find, manifest, record_path as record_path, records as records, stamp as file_stamp,
)
from .index_sources import ArchiveOwners, MAX_PLAIN_BYTES as MAX_PLAIN_BYTES, index_lines, load_record
from ..core import archive_reader, state_store, storage
from ..core.text_utils import normalize, word_stems
from ..inbox.api import private_receipt_lines
from ..people.index_api import link_dependents


_VERSION = catalog.SCHEMA_VERSION
_SCHEMA = """
CREATE TABLE metadata(signature TEXT NOT NULL);
CREATE TABLE documents(
    key INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, stamp TEXT NOT NULL,
    id TEXT, type TEXT, title TEXT, aliases TEXT, alias_terms TEXT, direction TEXT,
    revision TEXT, brief_names TEXT, project_id TEXT, archive_signature TEXT, person_warning INTEGER NOT NULL,
    source_original TEXT, orig_fm_type TEXT, is_snapshot INTEGER NOT NULL DEFAULT 0);
CREATE INDEX documents_id ON documents(id);
CREATE INDEX documents_type_id ON documents(type, id);
CREATE TABLE org_entities(
    path TEXT PRIMARY KEY, entity_type TEXT NOT NULL, id TEXT NOT NULL,
    title TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',
    role TEXT, focus TEXT, contacts TEXT, status TEXT NOT NULL DEFAULT 'active',
    placement TEXT, group_kind TEXT, summary TEXT, external_id TEXT,
    parent_id TEXT, manager_id TEXT,
    lead_ids TEXT NOT NULL DEFAULT '[]', member_ids TEXT NOT NULL DEFAULT '[]');
CREATE INDEX org_entities_type_id ON org_entities(entity_type, id);
CREATE INDEX org_entities_parent ON org_entities(parent_id);
CREATE TABLE private_source_refs(
    person_path TEXT NOT NULL, source_id TEXT NOT NULL, line INTEGER NOT NULL,
    PRIMARY KEY(person_path, source_id, line));
CREATE INDEX private_source_refs_source ON private_source_refs(source_id);
CREATE TABLE lines(
    key INTEGER PRIMARY KEY, document INTEGER NOT NULL, line INTEGER NOT NULL, text TEXT NOT NULL,
    heading TEXT NOT NULL DEFAULT '',
    terms_suffix TEXT NOT NULL, brief INTEGER NOT NULL, fact_id TEXT, kind TEXT, direction TEXT,
    history INTEGER NOT NULL);
CREATE INDEX lines_document ON lines(document);
CREATE VIEW fragment_terms AS
    SELECT l.key AS rowid, fold(d.title) AS title_terms, d.alias_terms,
           fold(l.heading) AS heading_terms,
           fold(l.text) || l.terms_suffix AS body_terms
    FROM lines l JOIN documents d ON d.key=l.document;
CREATE VIRTUAL TABLE fragments USING fts5(
    title_terms, alias_terms, heading_terms, body_terms,
    content='fragment_terms', content_rowid='rowid', tokenize='unicode61');
"""


def _index_file(
    db: sqlite3.Connection, root: Path, relative: str, stamp: str, archive_owners: ArchiveOwners,
    state_map: StateStamps, arc_map: StateStamps, private_sources: dict[str, set[int]] | None,
) -> None:
    path = storage.inside_vault(root, relative)
    md_stamp = stamp.split("|", 1)[0]
    skipped: list[Path] = []
    record, facts = load_record(db, root, path, relative, archive_owners, skipped)
    stored_stamp = stamp if record is None else combined_stamp(
        stamp, state_map, record["type"], record["id"], arc_map, revision=record["revision"])
    row = db.execute("INSERT INTO documents(path,stamp,person_warning) VALUES (?,?,?)", (relative, stored_stamp, bool(skipped)))
    if record is not None:
        key = row.lastrowid
        aliases = record["aliases"]
        names = "\x1f" + "\x1f".join(" ".join(word_stems(n)) for n in [record["title"], *aliases]) + "\x1f"
        archive_signature = None
        if record["type"] in ("project", "direction"):
            pointers = {
                name: [marker["sha256"], marker.get("originSha256")]
                for name, marker in archive_reader.pointers(record, root=root).items()
            }
            archive_signature = hashlib.sha256(json.dumps(pointers, sort_keys=True).encode()).hexdigest()
        raw_text = record.get("raw") or record.get("text") or ""
        source_original = (
            None
            if record["type"] in ("original", "inbox", "project_history", "direction_history", "task_history")
            else snapshot_filter.extract_source_original(raw_text)
        )
        orig_fm_type = (
            snapshot_filter.extract_original_fm_type(raw_text)
            if record["type"] == "original"
            else None
        )
        db.execute("""UPDATE documents SET id=?,type=?,title=?,aliases=?,alias_terms=?,direction=?,
                      revision=?,brief_names=?,project_id=?,archive_signature=?,
                      source_original=?,orig_fm_type=? WHERE key=?""",
                   (record["id"], record["type"], record["title"], json.dumps(aliases, ensure_ascii=False),
                    normalize(" ".join(aliases)), record.get("direction"), record["revision"], names,
                    record.get("project_id"), archive_signature, source_original, orig_fm_type, key))
        if record["type"] in ("person", "team"):
            org_index.upsert_org_entity(db, relative, record)
        if record["type"] == "person" and facts:
            pers_rows = [
                (relative, fact["sourceId"], fact["line"])
                for fact in facts
                if fact["visibility"] == "personal"
            ]
            if pers_rows:
                db.executemany(
                    "INSERT OR IGNORE INTO private_source_refs(person_path,source_id,line) VALUES (?,?,?)",
                    pers_rows,
                )
        masked_lines = None
        if record["type"] in ("inbox", "original"):
            try:
                if not original_matches(relative, record["revision"]):
                    raise ValueError("Архивный оригинал изменился.")
                masked_lines = private_receipt_lines(root, record["revision"])
            except (OSError, ValueError):
                # Keep the digest and stamps, but no searchable content until repaired.
                record["text"] = ""
            if private_sources is not None and masked_lines is not None:
                masked_lines.update(private_sources.get(record["revision"], ()))
        db.executemany("""INSERT INTO lines(document,line,text,heading,terms_suffix,brief,fact_id,kind,direction,history)
                          VALUES (?,?,?,?,?,?,?,?,?,?)""",
                       ((key, *line) for line in index_lines(path, record, facts, private_lines=masked_lines, root=root)))
    if file_stamp(path.stat()) != md_stamp:
        raise storage.ConflictError("Карточка изменилась во время индексирования. Повторите запрос.")


def _update_documents(
    db: sqlite3.Connection, root: Path, files: dict[str, str], previous: dict[str, sqlite3.Row],
    changed: set[str], state_map: StateStamps, *, arc_map: StateStamps,
    private_sources: dict[str, set[int]] | None = None,
) -> None:
    # Delete using the original indexed terms before replacing the source rows.
    for relative in changed & previous.keys():
        key = previous[relative]["key"]
        db.execute("""INSERT INTO fragments(fragments,rowid,title_terms,alias_terms,heading_terms,body_terms)
                      SELECT 'delete',rowid,title_terms,alias_terms,heading_terms,body_terms FROM fragment_terms
                      WHERE rowid IN (SELECT key FROM lines WHERE document=?)""", (key,))
        db.execute("DELETE FROM lines WHERE document=?", (key,))
        db.execute("DELETE FROM documents WHERE key=?", (key,))
        if relative.startswith("People/") or previous[relative]["type"] in ("person", "team"):
            db.execute("DELETE FROM org_entities WHERE path=?", (relative,))
            db.execute("DELETE FROM private_source_refs WHERE person_path=?", (relative,))
    archive_owners: ArchiveOwners = {}
    # SQLite assigns increasing INTEGER PRIMARY KEY values to all inserted lines
    # after the deletions above. Populate the FTS index in one ordered operation.
    last_key = db.execute("SELECT COALESCE(MAX(key),0) FROM lines").fetchone()[0]
    for relative, stamp in files.items():
        if relative in changed:
            if private_sources is None and relative.startswith(("Inbox/", "Sources/Originals/", "Sources/Extracted/")):
                private_sources = indexed_private_refs(db)
            with state_store.read_snapshot():
                _index_file(db, root, relative, stamp, archive_owners, state_map, arc_map, private_sources)
    db.execute("""INSERT INTO fragments(rowid,title_terms,alias_terms,heading_terms,body_terms)
                  SELECT rowid,title_terms,alias_terms,heading_terms,body_terms FROM fragment_terms
                  WHERE rowid > ? ORDER BY rowid""", (last_key,))


def _owner_states(db: sqlite3.Connection) -> dict[tuple[str, str], tuple[str | None, ...]]:
    return {(row[0], row[1]): tuple(row[2:]) for row in db.execute(
        "SELECT type,id,path,title,aliases,direction,archive_signature FROM documents WHERE type IN ('project','direction') ORDER BY path")}


def _sync(db: sqlite3.Connection, root: Path, snapshot: Manifest) -> None:
    files, state_map, arc_map, signature = snapshot
    previous = {row["path"]: row for row in db.execute("SELECT key,path,stamp,type,id,revision FROM documents")}
    names = files.keys() | previous.keys()
    changed = set()
    for name in names:
        if name not in previous or name not in files:
            changed.add(name)
            continue
        prev = previous[name]
        cur = combined_stamp(files[name], state_map, prev["type"], prev["id"], arc_map, revision=prev["revision"])
        if cur != prev["stamp"]:
            changed.add(name)
    archives = {name for name in names if name.startswith(("Archive/ProjectHistory/", "Archive/DirectionHistory/"))}
    non_archive_changed = changed - archives
    people_changed = {
        name for name in non_archive_changed
        if name.startswith("People/") or (name in previous and previous[name]["type"] in ("person", "team"))
    }
    other_changed = non_archive_changed - people_changed

    had_person_facts_deleted = False
    if people_changed:
        if previous:
            changed_targets = (
                (name, previous[name]["type"], previous[name]["id"]) if name in previous else (name, None, None)
                for name in people_changed
                if name not in previous or files.get(name) != previous[name]["stamp"].split("|", 1)[0]
            )
            candidates = (
                (name, row["type"]) for name, row in previous.items()
                if name.startswith("People/") and name in files and name not in people_changed
            )
            people_changed |= set(link_dependents(root, changed_targets, candidates))
        prev_person_keys = [
            previous[name]["key"]
            for name in people_changed & previous.keys()
            if previous[name]["type"] == "person"
        ]
        if prev_person_keys:
            placeholders = ",".join("?" for _ in prev_person_keys)
            had_person_facts_deleted = db.execute(
                f"SELECT 1 FROM lines WHERE document IN ({placeholders}) AND fact_id IS NOT NULL LIMIT 1",
                prev_person_keys,
            ).fetchone() is not None

    old_private = indexed_private_refs(db) if people_changed else {}
    owners_before = _owner_states(db) if archives else {}

    if people_changed:
        _update_documents(db, root, files, previous, people_changed, state_map, arc_map=arc_map)
        org_index.refresh_team_fts_suffixes(db)

    private_sources = None
    changed_sids: set[str] = set()
    if people_changed:
        new_private = indexed_private_refs(db)
        changed_sids = {
            sid for sid in (old_private.keys() | new_private.keys())
            if old_private.get(sid) != new_private.get(sid)
        }
        private_sources = new_private
        if changed_sids:
            # Re-index ONLY the Inbox/Originals/Extracted files whose personal-line masking actually changed.
            other_changed |= {
                name for name in names
                if name.startswith(("Inbox/", "Sources/Originals/", "Sources/Extracted/"))
                and (name not in previous or previous[name]["revision"] in changed_sids)
            }

    if other_changed:
        _update_documents(db, root, files, previous, other_changed, state_map, arc_map=arc_map, private_sources=private_sources)

    if people_changed or other_changed:
        snapshot_filter.refresh_snapshot_flags(db)

    if archives:
        # Routine edits of a card's active journal leave its cold parts indexed.
        owners_after = _owner_states(db)
        affected = {k for k in owners_before.keys() | owners_after.keys() if owners_before.get(k) != owners_after.get(k)}
        changed_archives = {
            name for name in archives
            if name in changed
            or ("project" if name.startswith("Archive/ProjectHistory/") else "direction",
                unquote(Path(name).parent.name)) in affected
        }
        _update_documents(db, root, files, previous, changed_archives, state_map, arc_map=arc_map)
    if db.execute("""SELECT 1 FROM documents WHERE type='person' GROUP BY id HAVING count(*)>1""").fetchone():
        raise ValueError("Один ID человека найден в нескольких карточках.")
    if had_person_facts_deleted or changed_sids or any(
        previous[name]["type"] in ("original", "inbox") for name in other_changed & previous.keys()
    ):
        # An owner can make a previously shared fact private. Merge FTS tombstones
        # while secure_delete is on so the old terms leave the on-disk cache too.
        db.execute("INSERT INTO fragments(fragments) VALUES ('optimize')")
    db.execute("DELETE FROM metadata")
    db.execute("INSERT INTO metadata VALUES (?)", (signature,))


def _replace(root: Path, database: Path, snapshot: Manifest) -> None:
    fd, name = tempfile.mkstemp(dir=database.parent, suffix=".sqlite3")
    os.close(fd)
    temporary = Path(name)
    try:
        with catalog.connect(temporary, read_only=False) as db, db:
            db.executescript(_SCHEMA)
            db.execute(f"PRAGMA user_version={_VERSION}")
            _sync(db, root, snapshot)
        os.replace(temporary, database)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _stable_generation(root: Path) -> Iterator[None]:
    """Keep Markdown, state and their manifest in the same committed generation."""
    with storage.vault_lock(root, write=False):
        if (root / storage.PENDING_JOURNAL).exists():
            raise storage.ConflictError("Дождитесь восстановления незавершённой записи перед поиском.")
        yield


def _update(root: Path, database: Path, *, force: bool = False) -> bool:
    database.parent.mkdir(exist_ok=True)
    with _stable_generation(root), storage.vault_lock(database.parent, write=True):
        snapshot = manifest(root)
        if not force and database.is_file():
            try:
                with catalog.connect(database, read_only=False) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    stored = catalog.signature(db, snapshot, version=_VERSION)
                    if stored == snapshot.signature:
                        return False
                    if stored is not None:
                        db.execute("PRAGMA secure_delete=ON")
                        _sync(db, root, snapshot)
                        return True
            except sqlite3.DatabaseError as error:
                if isinstance(error, sqlite3.OperationalError) and "locked" in str(error).lower():
                    raise
        _replace(root, database, snapshot)
        return True


def rebuild(root: Path) -> None:
    root = Path(root).resolve()
    _update(root, catalog.database_path(root), force=True)
    # Remove retired legacy unified.sqlite3 cache when upgrading to the single unified index.
    legacy = catalog.database_path(root, "unified.sqlite3")
    try:
        if legacy.is_file() and not legacy.is_symlink():
            legacy.unlink()
    except OSError:
        pass


def unified_rebuild(root: Path) -> None:
    """Force-rebuild the unified multi-scope FTS5 index from vault files."""
    rebuild(root)


@contextmanager
def _current(root: Path, database: Path, *, allow_sync: bool) -> Iterator[tuple[sqlite3.Connection | None, bool]]:
    with _stable_generation(root):
        with catalog.fresh(root, database, version=_VERSION) as db:
            if db is not None or not allow_sync:
                yield db, False
                return
        changed = _update(root, database)
        with catalog.connect(database) as db:
            db.execute("BEGIN")
            yield db, changed


@overload
def current(root: Path, *, allow_sync: Literal[True] = True) -> AbstractContextManager[tuple[sqlite3.Connection, bool]]: ...


@overload
def current(root: Path, *, allow_sync: bool) -> AbstractContextManager[tuple[sqlite3.Connection | None, bool]]: ...


def current(root: Path, *, allow_sync: bool = True) -> AbstractContextManager[tuple[sqlite3.Connection | None, bool]]:
    """Pin one SQLite read transaction on the unified catalogue and FTS5 index."""
    return _current(root, catalog.database_path(root), allow_sync=allow_sync)


unified_current = current


@contextmanager
def optional(root: Path, *, allow_sync: bool = True) -> Iterator[sqlite3.Connection | None]:
    """Read-only vaults and a scoped question with an outdated global cache can use Markdown."""
    if not allow_sync:
        with catalog.optional(root, version=_VERSION) as db:
            yield db
        return
    with ExitStack() as stack:
        try:
            db, _ = stack.enter_context(current(root))
        except (OSError, ValueError, sqlite3.Error):
            db = None
        yield db


def skipped_people(db: sqlite3.Connection) -> list[str]:
    return [row[0] for row in db.execute("SELECT path FROM documents WHERE person_warning=1 ORDER BY path LIMIT 3")]
