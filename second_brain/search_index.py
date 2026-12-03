"""Disposable SQLite catalogue and line index derived from the searchable Markdown files."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from urllib.parse import unquote

from . import storage
from .markdown_sections import prose_lines
from .people import People


_VERSION = 13  # Index Tasks, Plans/OKR, Reports, Inbox, Sources/Originals, and unmanaged Markdown.
MAX_PLAIN_BYTES = 2 * 1024 * 1024
_MD_ONLY = frozenset({".md"})
_TEXT_EXTENSIONS = frozenset({".md", ".txt"})
_TASK_EVIDENCE_FIELDS = ("status", "due", "next_step", "start", "baseline", "forecast", "completed", "task_kind")
_KR_EVIDENCE_FIELDS = ("objective", "unit", "target")
_NON_ASCII_BREAK = re.compile(r"[^\w\s\x00-\x7f](?=[^\W_])")
_SCHEMA = """
CREATE TABLE metadata(signature TEXT NOT NULL);
CREATE TABLE documents(
    key INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, stamp TEXT NOT NULL,
    id TEXT, type TEXT, title TEXT, aliases TEXT, alias_terms TEXT, direction TEXT,
    revision TEXT, brief_names TEXT, project_id TEXT, archive_signature TEXT, person_warning INTEGER NOT NULL);
CREATE INDEX documents_id ON documents(id);
CREATE TABLE lines(
    key INTEGER PRIMARY KEY, document INTEGER NOT NULL, line INTEGER NOT NULL, text TEXT NOT NULL,
    terms_suffix TEXT NOT NULL, brief INTEGER NOT NULL, fact_id TEXT, kind TEXT, direction TEXT,
    history INTEGER NOT NULL);
CREATE INDEX lines_document ON lines(document);
CREATE INDEX lines_unicode ON lines(key) WHERE kind='unicode-break';
CREATE VIEW fragment_terms AS
    SELECT l.key AS rowid, fold(d.title) AS title_terms, d.alias_terms,
           fold(l.text) || l.terms_suffix AS body_terms
    FROM lines l JOIN documents d ON d.key=l.document;
CREATE VIRTUAL TABLE fragments USING fts5(
    title_terms, alias_terms, body_terms, content='fragment_terms', content_rowid='rowid', tokenize='unicode61');
"""


def _stamp(path):
    info = path.stat()
    return f"{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}:{info.st_ino}"


def _walk_files(root, folder, extensions):
    start = storage._inside(root, folder)
    if not start.is_dir():
        return
    for current, directories, files in os.walk(start):
        parent = Path(current)
        directories[:] = sorted(
            name for name in directories
            if not name.startswith(".") and not (parent / name).is_symlink()
        )
        for name in sorted(files):
            if name.startswith("."):
                continue
            path = parent / name
            if path.suffix.lower() not in extensions or path.is_symlink() or not path.is_file():
                continue
            yield path


def _vault_paths(root, *, include_extended=False):
    for folder in storage.KINDS.values():
        yield from _walk_files(root, folder, _MD_ONLY)
    if include_extended:
        for folder in ("Tasks", "Plans", "Reports"):
            yield from _walk_files(root, folder, _MD_ONLY)
        for folder in ("Inbox", "Sources/Originals"):
            yield from _walk_files(root, folder, _TEXT_EXTENSIONS)
    yield from People(root).paths()
    yield from _archive_paths(root)


def _manifest(root, *, include_extended=False):
    digest = hashlib.sha256()
    files = {}
    for path in _vault_paths(root, include_extended=include_extended):
        relative = path.relative_to(root).as_posix()
        stamp = _stamp(path)
        files[relative] = stamp
        digest.update(os.fsencode(relative) + b"\0" + stamp.encode() + b"\0")
    return files, digest.hexdigest()


def _archive_paths(root):
    from . import archive_reader
    directory = storage._inside(root, archive_reader.BASE)
    if directory.is_dir():
        for owner in sorted(directory.iterdir()):
            if owner.name.startswith(".") or owner.is_symlink() or not owner.is_dir():
                continue
            for path in sorted(owner.iterdir()):
                if archive_reader.archive_path(path.relative_to(root)) and not path.is_symlink() and path.is_file():
                    yield path


def _database(root, filename="search.sqlite3"):
    if not root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {root}")
    return storage._inside(root, Path(".second-brain") / filename)


def _unified_database(root):
    return _database(root, "unified.sqlite3")


def _connect(path, *, read_only=False):
    from .search import _normalize
    db = sqlite3.connect(path.as_uri() + ("?mode=ro" if read_only else ""), uri=True, timeout=15)
    db.create_function("fold", 1, _normalize)
    db.row_factory = sqlite3.Row
    return closing(db)


def _signature(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != _VERSION:
        return None
    # A partially lost database can retain metadata and its matching signature.
    db.execute("""SELECT documents.key,lines.key,fragments.rowid FROM documents,lines,fragments LIMIT 0""")
    row = db.execute("SELECT signature FROM metadata").fetchone()
    return row[0] if row else None


def _read_plain_text(path):
    """Return (decoded_text, sha256_hex) for a non-binary UTF-8 file within size bounds, or None."""
    try:
        if path.stat().st_size > MAX_PLAIN_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > MAX_PLAIN_BYTES or b"\x00" in data:
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if "\0" in text:
        return None
    return text, hashlib.sha256(data).hexdigest()


def _yaml_frontmatter_end(lines):
    """Return the 0-based index right after a leading YAML property block, or 0 if none."""
    if not lines or lines[0].rstrip() != "---":
        return 0
    has_property = False
    for index, line in enumerate(lines[1:], 1):
        if line.rstrip() in ("---", "..."):
            return index + 1 if has_property else 0
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0].isspace() or line.startswith("- "):
            if not has_property:
                return 0
            continue
        if not re.fullmatch(r"[^:#]+:(?:[ \t]+.*)?", line):
            return 0
        has_property = True
    return 0


def _unicode_break_kind(line):
    from .search import _normalize
    if not line.isascii() and any(
            unicodedata.category(m[0]) in ("Mn", "Mc", "Me", "Co", "Cn")
            for m in _NON_ASCII_BREAK.finditer(_normalize(line))):
        # Python can split at marks/private characters that SQLite unicode61
        # keeps inside a token, e.g. casefolded capital İ. Verify these rare
        # lines in ask even when FTS reports no hit. Lexical ranking stays intact.
        return "unicode-break"
    return None


def _visible_prose(body_lines, start_line, *, skip_headings=()):
    for index, text in prose_lines(body_lines):
        stripped = text.strip()
        if not stripped or stripped in skip_headings:
            continue
        if text != body_lines[index]:
            text = text.rstrip()
        yield start_line + index, text, _unicode_break_kind(text)


def _plain_lines(record):
    raw_lines = record["text"].splitlines()
    if not raw_lines:
        return
    if not record.get("is_markdown"):
        for number, line in enumerate(raw_lines, 1):
            if line.strip():
                yield number, line, _unicode_break_kind(line)
        return
    body_start = _yaml_frontmatter_end(raw_lines)
    found = False
    for item in _visible_prose(raw_lines[body_start:], body_start + 1):
        found = True
        yield item
    if not found and body_start > 0:
        for number, line in enumerate(raw_lines[:body_start], 1):
            if line.startswith("title:") and line[6:].strip():
                yield number, line, "title"
                return


def _card_body_lines(record):
    skip = ("# " + record["title"], "# " + storage.markdown_label(record["title"]))
    found = False
    for item in _visible_prose(record["body"].splitlines(), record["body_start"], skip_headings=skip):
        found = True
        yield item
    if not found:
        for number, line in enumerate(record["raw"].splitlines(), 1):
            if line.startswith("title:") or line.strip() in skip:
                yield number, line, "title"
                return


def _lines(path, record, facts=()):
    from .search import _source_lines
    from .project_updates import projection
    kind_type = record["type"]
    if kind_type == "person":
        for fact in facts:
            if fact["visibility"] == "shared":
                yield (fact["cardLine"], fact["text"], "", False, fact["id"], fact["kind"], fact["direction"], False)
        return
    if kind_type in ("unmanaged", "inbox", "original"):
        for number, text, kind in _plain_lines(record):
            yield number, text, "", False, None, kind, None, False
        return
    if kind_type in ("task", "plan", "objective", "key_result", "report_issue", "weekly_review"):
        field_names = (_TASK_EVIDENCE_FIELDS if kind_type == "task"
                       else (_KR_EVIDENCE_FIELDS if kind_type == "key_result" else ()))
        if field_names:
            raw = record["raw"].splitlines()
            for key in field_names:
                if record.get(key) is not None and key in record["field_lines"]:
                    number = record["field_lines"][key]
                    yield number, raw[number - 1], "", False, None, "field", None, False
        for number, text, kind in _card_body_lines(record):
            yield number, text, "", False, None, kind, None, False
        return
    projected, hidden = projection(record) if kind_type == "project" else ([], set())
    fields = {entry["line"]: entry for entry in projected}
    if kind_type == "project":
        raw = record["raw"].splitlines()
        for key in storage.PROJECT_EVIDENCE_FIELDS:
            if record.get(key):
                number = record["field_lines"][key]
                yield number, raw[number-1], "", False, None, "field", None, False
    for number, line, history in _source_lines(path, record, hidden):
        entry = fields.get(number)
        brief = bool(entry and entry["field"] == "brief")
        suffix = ""
        if brief:
            suffix = " коротко сводка"
        elif entry:
            suffix = " событие история " + (entry.get("date") or "")
        kind = "title" if number < record["body_start"] else _unicode_break_kind(line)
        yield number, line, suffix, brief, None, kind, None, history


def _read_managed(path, kinds, optional_scalars):
    data = path.read_bytes()
    try:
        record, _ = storage._parse_record(path, data, kinds=kinds, optional_scalars=optional_scalars)
    except storage.UnmanagedMarkdown:
        return None
    record["raw"] = data.decode("utf-8")
    return record


def _load_record(db, root, path, relative, archive_owners, skipped, *, include_extended=False):
    parts = Path(relative).parts
    top = parts[0]
    if parts[:2] == ("Archive", "ProjectHistory"):
        from .archive_reader import read_path
        project_id = unquote(path.parent.name)
        if project_id not in archive_owners:
            parents = list(db.execute("SELECT path FROM documents WHERE type='project' AND id=?", (project_id,)))
            if len(parents) > 1:
                raise ValueError("Один ID архива относится к нескольким проектам.")
            owner = None
            if parents:
                owner_path = storage._inside(root, parents[0]["path"])
                owner = (owner_path, storage.read_record(owner_path))
            archive_owners[project_id] = owner
        owner = archive_owners[project_id]
        try:
            return (read_path(root, path, owner=owner) if owner is not None else None), ()
        except FileNotFoundError:
            return None, ()  # A staged or unreferenced part is outside search.
    if top == "People":
        _, record, facts = next(People(root).fact_cards((path,), skipped=skipped.append), (path, None, ()))
        return record, facts
    if top in storage.KINDS.values():
        try:
            return storage.read_record(path, include_raw=True), ()
        except storage.UnmanagedMarkdown:
            if not include_extended:
                return None, ()
            loaded = _read_plain_text(path)
            if loaded is None:
                return None, ()
            text, digest = loaded
            return {"id": None, "type": "unmanaged", "title": path.stem, "aliases": [],
                    "direction": None, "revision": digest, "text": text, "is_markdown": True}, ()
    if not include_extended:
        return None, ()
    if top == "Tasks":
        from . import planning
        record = _read_managed(path, ("task",), planning.TASK_SCALARS)
        if record is not None:
            record["project_id"] = record.get("project")
        return record, ()
    if top == "Plans":
        from . import cycles, okr
        return _read_managed(path, ("plan", "objective", "key_result"), (cycles.CYCLE_SEAL, "plan_id", *okr._FIELDS)), ()
    if top == "Reports":
        from . import reports, weekly_report
        report_fields = tuple(dict.fromkeys((*reports._ISSUE_FIELDS, *weekly_report._REPORT_FIELDS, "closed_at")))
        return _read_managed(path, ("report_issue", "weekly_review"), report_fields), ()
    if top == "Inbox" or parts[:2] == ("Sources", "Originals"):
        loaded = _read_plain_text(path)
        if loaded is None:
            return None, ()
        text, digest = loaded
        doc_type = "inbox" if top == "Inbox" else "original"
        return {"id": None, "type": doc_type, "title": path.stem, "aliases": [], "direction": None,
                "revision": digest, "text": text, "is_markdown": path.suffix.lower() == ".md"}, ()
    return None, ()


def _index_file(db, root, relative, stamp, archive_owners, *, include_extended=False):
    from .search import _normalize, word_stems
    path = storage._inside(root, relative)
    skipped = []
    record, facts = _load_record(db, root, path, relative, archive_owners, skipped,
                                 include_extended=include_extended)
    row = db.execute("INSERT INTO documents(path,stamp,person_warning) VALUES (?,?,?)", (relative, stamp, bool(skipped)))
    if record is not None:
        key = row.lastrowid
        aliases = record["aliases"]
        names = "\x1f" + "\x1f".join(" ".join(word_stems(n)) for n in [record["title"], *aliases]) + "\x1f"
        archive_signature = None
        if record["type"] == "project":
            from .archive_reader import pointers
            manifest = {name: marker["sha256"] for name, marker in pointers(record).items()}
            archive_signature = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        db.execute("""UPDATE documents SET id=?,type=?,title=?,aliases=?,alias_terms=?,direction=?,
                      revision=?,brief_names=?,project_id=?,archive_signature=? WHERE key=?""",
                   (record["id"], record["type"], record["title"], json.dumps(aliases, ensure_ascii=False),
                    _normalize(" ".join(aliases)), record.get("direction"), record["revision"], names,
                    record.get("project_id"), archive_signature, key))
        db.executemany("""INSERT INTO lines(document,line,text,terms_suffix,brief,fact_id,kind,direction,history)
                          VALUES (?,?,?,?,?,?,?,?,?)""", ((key, *line) for line in _lines(path, record, facts)))
        db.execute("""INSERT INTO fragments(rowid,title_terms,alias_terms,body_terms)
                      SELECT rowid,title_terms,alias_terms,body_terms FROM fragment_terms
                      WHERE rowid IN (SELECT key FROM lines WHERE document=?)""", (key,))
    if _stamp(path) != stamp:
        raise storage.ConflictError("Карточка изменилась во время индексирования. Повторите запрос.")


def _update_documents(db, root, files, previous, changed, *, include_extended=False):
    # Delete using the original indexed terms before replacing the source rows.
    for relative in changed & previous.keys():
        key = previous[relative]["key"]
        db.execute("""INSERT INTO fragments(fragments,rowid,title_terms,alias_terms,body_terms)
                      SELECT 'delete',rowid,title_terms,alias_terms,body_terms FROM fragment_terms
                      WHERE rowid IN (SELECT key FROM lines WHERE document=?)""", (key,))
        db.execute("DELETE FROM lines WHERE document=?", (key,))
        db.execute("DELETE FROM documents WHERE key=?", (key,))
    archive_owners = {}
    for relative, stamp in files.items():
        if relative in changed:
            _index_file(db, root, relative, stamp, archive_owners, include_extended=include_extended)


def _owner_states(db):
    return {row[0]: tuple(row[1:]) for row in db.execute(
        "SELECT id,path,title,aliases,direction,archive_signature FROM documents WHERE type='project' ORDER BY path")}


def _sync(db, root, files, signature, *, include_extended=False):
    previous = {row["path"]: row for row in db.execute("SELECT key,path,stamp,type FROM documents")}
    names = files.keys() | previous.keys()
    changed = {name for name in names if name not in previous or files.get(name) != previous[name]["stamp"]}
    archives = {name for name in names if name.startswith("Archive/ProjectHistory/")}
    removed_person_facts = any(previous[name]["type"] == "person" for name in changed & previous.keys())
    owners_before = _owner_states(db) if archives else {}
    _update_documents(db, root, files, previous, changed - archives, include_extended=include_extended)
    if archives:
        # Routine edits of a project's active journal leave its cold parts indexed.
        owners_after = _owner_states(db)
        affected = {p for p in owners_before.keys() | owners_after.keys() if owners_before.get(p) != owners_after.get(p)}
        changed_archives = {name for name in archives if name in changed or unquote(Path(name).parent.name) in affected}
        _update_documents(db, root, files, previous, changed_archives, include_extended=include_extended)
    if db.execute("""SELECT 1 FROM documents WHERE type='person' GROUP BY id HAVING count(*)>1""").fetchone():
        raise ValueError("Один ID человека найден в нескольких карточках.")
    if removed_person_facts:
        # An owner can make a previously shared fact private. Merge FTS tombstones
        # while secure_delete is on so the old terms leave the on-disk cache too.
        db.execute("INSERT INTO fragments(fragments) VALUES ('optimize')")
    db.execute("DELETE FROM metadata")
    db.execute("INSERT INTO metadata VALUES (?)", (signature,))


def _replace(root, database, files, signature, *, include_extended=False):
    fd, name = tempfile.mkstemp(dir=database.parent, suffix=".sqlite3")
    os.close(fd)
    temporary = Path(name)
    try:
        with _connect(temporary) as db, db:
            db.executescript(_SCHEMA)
            db.execute(f"PRAGMA user_version={_VERSION}")
            _sync(db, root, files, signature, include_extended=include_extended)
        os.replace(temporary, database)
    finally:
        temporary.unlink(missing_ok=True)


def _update(root, database, *, force=False, include_extended=False):
    database.parent.mkdir(exist_ok=True)
    with storage._vault_lock(database.parent, write=True):
        files, signature = _manifest(root, include_extended=include_extended)
        if not force and database.is_file():
            try:
                with _connect(database) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    stored = _signature(db)
                    if stored == signature:
                        return False
                    if stored is not None:
                        db.execute("PRAGMA secure_delete=ON")
                        _sync(db, root, files, signature, include_extended=include_extended)
                        return True
            except sqlite3.DatabaseError as error:
                if isinstance(error, sqlite3.OperationalError) and "locked" in str(error).lower():
                    raise
        _replace(root, database, files, signature, include_extended=include_extended)
        return True


def rebuild(root):
    root = Path(root).resolve()
    _update(root, _database(root), force=True, include_extended=False)
    _update(root, _unified_database(root), force=True, include_extended=True)


def unified_rebuild(root):
    """Force-rebuild the unified multi-scope FTS5 index from vault files."""
    root = Path(root).resolve()
    _update(root, _unified_database(root), force=True, include_extended=True)


@contextmanager
def _current(root, database, *, allow_sync=True, include_extended=False):
    if database.is_file():
        _, signature = _manifest(root, include_extended=include_extended)
        with _connect(database, read_only=True) as db:
            db.execute("BEGIN")
            try:
                fresh = _signature(db) == signature
            except sqlite3.DatabaseError:
                fresh = False
            if fresh:
                yield db, False
                return
    if not allow_sync:
        yield None, False
        return
    changed = _update(root, database, include_extended=include_extended)
    with _connect(database, read_only=True) as db:
        db.execute("BEGIN")
        yield db, changed


@contextmanager
def current(root, *, allow_sync=True):
    """Pin one SQLite read transaction so catalogue and passages agree across writers."""
    with _current(root, _database(root), allow_sync=allow_sync, include_extended=False) as result:
        yield result


@contextmanager
def unified_current(root, *, allow_sync=True):
    """Pin one SQLite read transaction on the unified multi-scope search index."""
    with _current(root, _unified_database(root), allow_sync=allow_sync, include_extended=True) as result:
        yield result


@contextmanager
def optional(root, *, allow_sync=True):
    """Read-only vaults and a scoped question with an outdated global cache can use Markdown."""
    with ExitStack() as stack:
        try:
            db, _ = stack.enter_context(current(root, allow_sync=allow_sync))
        except (OSError, ValueError, sqlite3.Error):
            db = None
        yield db


def record_path(root, relative):
    parts = Path(relative).parts
    if not parts or parts[0] not in storage.KINDS.values() or ".." in parts or Path(relative).suffix.lower() != ".md":
        raise ValueError("Недопустимый путь карточки в каталоге. Пересоберите индекс.")
    return root / relative


def find(db, identifier):
    rows = list(db.execute("SELECT path,type FROM documents WHERE id=? AND type IN ('direction','note','project')",
                           (identifier,)))
    if len(rows) > 1:
        raise storage.ConflictError(storage.duplicate_message([row["path"] for row in rows]))
    if not rows:
        raise FileNotFoundError(f"Запись не найдена: {identifier}")
    return rows[0]


def _scope_filter(db, scope, column):
    if scope is None:
        return "1"
    # Keep arbitrary-sized selections in the connection instead of interpolating IDs.
    db.create_function("in_scope", 1, scope.__contains__)
    return f"in_scope({column})"


def records(root, db, *, kind=None, direction=None, scope=None):
    # Match the established folder and os.walk order, including cards moved to subfolders.
    folders = {folder: pos for pos, folder in enumerate(storage.KINDS.values())}
    def order(row):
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


def skipped_people(db):
    return [row[0] for row in db.execute("SELECT path FROM documents WHERE person_warning=1 ORDER BY path LIMIT 3")]


def shared_facts(db, scope):
    permitted = _scope_filter(db, scope, "l.direction")
    for row in db.execute(f"""SELECT d.path,d.id AS personId,d.title AS personName,d.aliases,l.line AS cardLine,
                             l.text,l.fact_id AS id,l.kind,l.direction FROM lines l
                             JOIN documents d ON d.key=l.document WHERE l.fact_id IS NOT NULL AND {permitted}
                             ORDER BY d.path,l.line"""):
        yield {**row, "aliases": json.loads(row["aliases"])}


def archive_records(root, db, scope):
    permitted = _scope_filter(db, scope, "direction")
    for row in db.execute(f"""SELECT path,id,type,title,aliases,direction,revision,project_id FROM documents
                              WHERE type='project_history' AND {permitted} ORDER BY path"""):
        record = dict(row)
        path = storage._inside(root, record.pop("path"))
        record["aliases"] = json.loads(record["aliases"])
        yield path, record


def matching_lines(db, terms, scope, *, history=False):
    # _related permits a stem to be a prefix in either direction from four letters.
    # Shorter prefixes deliberately overselect. Markdown scoring verifies all evidence.
    prefixes = sorted({t[:4] for t in terms if t.isascii() or all('а' <= c <= 'я' for c in t)})
    if not prefixes:
        return None
    expr = "body_terms : (" + " AND ".join(f'"{term}"*' for term in prefixes[:16]) + ")"
    matched = {}
    permitted = _scope_filter(db, scope, "d.direction")
    for row in db.execute(f"""WITH candidates(key) AS (
            SELECT rowid FROM fragments WHERE fragments MATCH ?
            UNION SELECT key FROM lines WHERE kind='unicode-break')
            SELECT d.id,l.line,l.text FROM candidates c JOIN lines l ON l.key=c.key
            JOIN documents d ON d.key=l.document
            WHERE d.type IN ('project','note','project_history') AND l.kind IS NOT 'title' AND l.kind IS NOT 'field'
            AND l.history=? AND {permitted} ORDER BY d.key,l.line""", (expr, history)):
        matched.setdefault(row["id"], []).append((row["line"], row["text"]))
    return matched
