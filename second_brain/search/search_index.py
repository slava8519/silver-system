"""Disposable SQLite catalogue and line index derived from the searchable Markdown files."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from urllib.parse import unquote

from . import search_sections
from ..core import archive_reader, state_store, storage
from ..planning import cycle_snapshots, plan_core
from ..projects import project_layout
from ..okr import okr_core
from ..core.markdown_sections import headings as markdown_headings, prose_lines
from ..people import teams
from ..people.people import People, person_placement, read_person_manager
from ..core.text_utils import normalize, word_stems
_VERSION = 19  # Org structure: team & shared person profile indexing, org_entities cache, privacy-delta sync.
MAX_PLAIN_BYTES = 2 * 1024 * 1024
_THEMATIC_BREAK = re.compile(r"[-*_](?:\s*[-*_]){2,}")
_MD_ONLY = frozenset({".md"})
_TEXT_EXTENSIONS = frozenset({".md", ".txt"})
_TASK_EVIDENCE_FIELDS = ("status", "due", "next_step", "start", "baseline", "forecast", "completed", "task_kind")
_KR_EVIDENCE_FIELDS = ("objective", "unit", "target")
_PERSON_PROFILE_FIELDS = ("title", "aliases", "role", "focus", "contacts", "status")
_TEAM_HEADER_FIELDS = ("title", "aliases", "group_kind", "status")
_SCHEMA = """
CREATE TABLE metadata(signature TEXT NOT NULL);
CREATE TABLE documents(
    key INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, stamp TEXT NOT NULL,
    id TEXT, type TEXT, title TEXT, aliases TEXT, alias_terms TEXT, direction TEXT,
    revision TEXT, brief_names TEXT, project_id TEXT, archive_signature TEXT, person_warning INTEGER NOT NULL);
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

def _stamp(path):
    info = path.stat()
    return f"{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}:{info.st_ino}"


def _walk_files(root, folder, extensions):
    start = storage.inside_vault(root, folder)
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
        for folder in ("Tasks", "Plans", "Reports", "Archive/Tasks"):
            yield from _walk_files(root, folder, _MD_ONLY)
        for folder in ("Inbox", "Sources/Originals", "Sources/Extracted"):
            yield from _walk_files(root, folder, _TEXT_EXTENSIONS)
    yield from People(root).paths()
    yield from _archive_paths(root)


def _state_stamps(root):
    state_map = {}
    for kind, path in state_store.iter_state_files(root):
        try:
            state_map[(kind, path.name)] = _stamp(path)
        except OSError:
            continue
    arc_map = {}
    for kind, path in state_store.iter_archive_state_files(root):
        try:
            arc_map[(kind, path.name)] = _stamp(path)
        except OSError:
            continue
    return state_map, arc_map


def _combined_stamp(base_stamp, state_map, doc_type, doc_id, *, arc_map=None):
    if isinstance(doc_id, str) and doc_id:
        try:
            fname = state_store.filename_for(doc_id)
        except ValueError:
            return base_stamp
        if doc_type == "task_history" and arc_map is not None:
            st = arc_map.get(("task", fname))
            if st:
                return f"{base_stamp}|{st}"
        elif doc_type in state_store.BUCKETS:
            st = state_map.get((doc_type, fname))
            if st:
                return f"{base_stamp}|{st}"
    return base_stamp


def _manifest(root, *, include_extended=False):
    digest = hashlib.sha256()
    state_map, arc_map = _state_stamps(root)
    files = {}
    for path in _vault_paths(root, include_extended=include_extended):
        relative = path.relative_to(root).as_posix()
        md_stamp = _stamp(path)
        if archive_reader.archive_path(relative):
            arc_st = arc_map.get(("history", state_store.filename_for(archive_reader.archive_state_key(relative))))
            stamp = f"{md_stamp}|{arc_st}" if arc_st else md_stamp
        else:
            stamp = md_stamp
        files[relative] = stamp
        digest.update(os.fsencode(relative) + b"\0" + stamp.encode() + b"\0")
    for (kind, name), st in sorted(state_map.items()):
        digest.update(b"state\0" + kind.encode() + b"\0" + os.fsencode(name) + b"\0" + st.encode() + b"\0")
    for (kind, name), st in sorted(arc_map.items()):
        digest.update(b"arcstate\0" + kind.encode() + b"\0" + os.fsencode(name) + b"\0" + st.encode() + b"\0")
    return files, state_map, arc_map, digest.hexdigest()


def _archive_paths(root):
    for base in archive_reader.ARCHIVE_BASES:
        directory = storage.inside_vault(root, base)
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
    return storage.inside_vault(root, Path(".second-brain") / filename)


def _unified_database(root):
    # Unified single SQLite catalogue and FTS5 index (replaces separate unified.sqlite3).
    return _database(root, "search.sqlite3")


def _connect(path, *, read_only=False):
    db = sqlite3.connect(path.as_uri() + ("?mode=ro" if read_only else ""), uri=True, timeout=15)
    db.create_function("fold", 1, normalize)
    db.row_factory = sqlite3.Row
    return closing(db)


def _signature(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != _VERSION:
        return None
    # A partially lost database can retain metadata and its matching signature.
    db.execute("""SELECT documents.key,lines.key,fragments.rowid FROM documents,lines,fragments LIMIT 0""")
    db.execute("""SELECT path FROM org_entities LIMIT 0""")
    db.execute("""SELECT source_id FROM private_source_refs LIMIT 0""")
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


def _visible_prose(body_lines, start_line, *, skip_headings=()):
    for index, text in prose_lines(body_lines):
        stripped = text.strip()
        if not stripped or stripped in skip_headings or _THEMATIC_BREAK.fullmatch(stripped):
            continue
        if text != body_lines[index]:
            text = text.rstrip()
        yield start_line + index, text, None


def _plain_lines(record):
    raw_lines = record["text"].splitlines()
    if not raw_lines:
        return
    if not record.get("is_markdown"):
        for number, line in enumerate(raw_lines, 1):
            if line.strip():
                yield number, line, None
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


def _heading_context(body_lines, start_line, *, doc_title=None):
    """Map 1-based line numbers to their enclosing Markdown section heading chain."""
    heads = markdown_headings(body_lines)
    if not heads:
        return {}
    stack = []
    mapping = {}
    skip_title = doc_title.casefold() if isinstance(doc_title, str) and doc_title else None
    for index in range(len(body_lines)):
        entry = heads.get(index)
        if entry is not None:
            level, title, _ = entry
            while stack and stack[-1][0] >= level:
                stack.pop()
            if not (level == 1 and skip_title and title.casefold() == skip_title):
                stack.append((level, title))
            # A heading line already has its own title in body_terms; attach only parent headings.
            if len(stack) > 1:
                mapping[start_line + index] = " ".join(part for _, part in stack[:-1])
        elif stack:
            mapping[start_line + index] = " ".join(part for _, part in stack)
    return mapping


def _lines(path, record, facts=(), *, private_lines=None, root=None):
    _source_lines = search_sections.source_lines
    kind_type = record["type"]
    if kind_type == "person":
        if record.get("_skipped"):
            return
        for fact in facts:
            if fact["visibility"] == "shared":
                yield (fact["cardLine"], fact["text"], "", "", False, fact["id"], fact["kind"], fact["direction"], False)
        raw = record.get("raw")
        if raw:
            raw_lines = raw.splitlines()
            field_lines = record.get("field_lines") or {}
            for key in _PERSON_PROFILE_FIELDS:
                line_no = field_lines.get(key)
                if not line_no or not 1 <= line_no <= len(raw_lines):
                    continue
                if key == "aliases" and not record.get("aliases"):
                    continue
                if key in ("role", "focus", "contacts") and record.get(key) is None:
                    continue
                if key == "status" and not record.get("status"):
                    continue
                yield (line_no, raw_lines[line_no - 1].rstrip(), "", "", False, None, "profile" if key != "title" else "title", None, False)
        return
    if kind_type == "team":
        raw_lines = record["raw"].splitlines()
        field_lines = record.get("field_lines") or {}
        for key in _TEAM_HEADER_FIELDS:
            line_no = field_lines.get(key)
            if not line_no or not 1 <= line_no <= len(raw_lines):
                continue
            if key == "aliases" and not record.get("aliases"):
                continue
            if key == "group_kind" and not record.get("group_kind"):
                continue
            if key == "status" and not record.get("status"):
                continue
            yield (line_no, raw_lines[line_no - 1].rstrip(), "", "", False, None, "title" if key == "title" else "field", None, False)
        body_lines = record["body"].splitlines()
        base = record["body_start"]
        org_meta = record.get("_org_meta") or {}
        for line_no, text in org_meta.get("summaryLines", ()):
            yield (line_no, text, "О подразделении", "", True, None, "summary", None, False)
        for heading_label, line_no in org_meta.get("linkLines", ()):
            idx = line_no - base
            if 0 <= idx < len(body_lines) and body_lines[idx].strip():
                yield (line_no, body_lines[idx].rstrip(), heading_label, "", False, None, "link", None, False)
        return
    if kind_type in ("unmanaged", "inbox", "original"):
        raw_lines = record["text"].splitlines()
        body_start = _yaml_frontmatter_end(raw_lines) if record.get("is_markdown") else 0
        hmap = (_heading_context(raw_lines[body_start:], body_start + 1, doc_title=record.get("title"))
                if record.get("is_markdown") else {})
        for number, text, kind in _plain_lines(record):
            if private_lines and number in private_lines:
                continue
            yield number, text, hmap.get(number, ""), "", False, None, kind, None, False
        return
    if kind_type in ("task", "task_history", "plan", "objective", "key_result", "gantt_group", "report_issue", "weekly_review"):
        is_hist = kind_type == "task_history"
        field_names = (_TASK_EVIDENCE_FIELDS if kind_type in ("task", "task_history")
                       else (_KR_EVIDENCE_FIELDS if kind_type == "key_result" else ()))
        if field_names:
            raw = record["raw"].splitlines()
            for key in field_names:
                if record.get(key) is not None and key in record["field_lines"]:
                    number = record["field_lines"][key]
                    yield number, raw[number - 1], "", "", False, None, "field", None, is_hist
        hmap = _heading_context(record["body"].splitlines(), record["body_start"], doc_title=record.get("title"))
        for number, text, kind in _card_body_lines(record):
            yield number, text, hmap.get(number, ""), "", False, None, kind, None, is_hist
        return
    is_stream = kind_type in ("project", "direction")
    projected, hidden = project_layout.projection(record, root=root) if is_stream else ([], set())
    fields = {entry["line"]: entry for entry in projected}
    hmap = _heading_context(record["body"].splitlines(), record["body_start"], doc_title=record.get("title"))
    if kind_type == "project":
        raw = record["raw"].splitlines()
        for key in storage.PROJECT_EVIDENCE_FIELDS:
            if record.get(key):
                number = record["field_lines"][key]
                yield number, raw[number-1], "", "", False, None, "field", None, False
    elif kind_type == "direction" and record.get("next_step"):
        raw = record["raw"].splitlines()
        number = record["field_lines"]["next_step"]
        yield number, raw[number-1], "", "", False, None, "field", None, False
    for number, line, history in _source_lines(path, record, hidden, root=root):
        entry = fields.get(number)
        brief = bool(entry and entry["field"] == "brief")
        suffix = ""
        if brief:
            suffix = " коротко сводка"
        elif entry and entry["field"] == "desk":
            suffix = " на столе актуально " + (entry.get("date") or "")
        elif entry:
            suffix = " событие история " + (entry.get("date") or "")
        kind = "title" if number < record["body_start"] else None
        yield number, line, hmap.get(number, ""), suffix, brief, None, kind, None, history


def _read_managed(path, kinds, optional_scalars, *, fallback_unmanaged=False):
    try:
        data = path.read_bytes()
        record, _ = storage.parse_record(path, data, kinds=kinds, optional_scalars=optional_scalars)
    except storage.UnmanagedMarkdown:
        if not fallback_unmanaged:
            return None
        loaded = _read_plain_text(path)
        if loaded is None:
            return None
        text, digest = loaded
        return {"id": None, "type": "unmanaged", "title": path.stem, "aliases": [],
                "direction": None, "revision": digest, "text": text, "is_markdown": True}
    except (ValueError, OSError, UnicodeDecodeError):
        return None
    record["raw"] = data.decode("utf-8")
    return record


def _load_record(db, root, path, relative, archive_owners, skipped, *, include_extended=False):
    parts = Path(relative).parts
    top = parts[0]
    if parts[:2] in (("Archive", "ProjectHistory"), ("Archive", "DirectionHistory")):
        owner_kind = "project" if parts[1] == "ProjectHistory" else "direction"
        owner_id = unquote(path.parent.name)
        cache_key = (owner_kind, owner_id)
        if cache_key not in archive_owners:
            parents = list(db.execute("SELECT path FROM documents WHERE type=? AND id=?", (owner_kind, owner_id)))
            if len(parents) > 1:
                raise ValueError("Один ID архива относится к нескольким карточкам.")
            owner = None
            if parents:
                owner_path = storage.inside_vault(root, parents[0]["path"])
                owner = (owner_path, storage.read_record(owner_path))
            archive_owners[cache_key] = owner
        owner = archive_owners[cache_key]
        try:
            return (archive_reader.read_path(root, path, owner=owner) if owner is not None else None), ()
        except FileNotFoundError:
            return None, ()  # A staged or unreferenced part is outside search.
    if parts[:2] == ("Archive", "Tasks"):
        if not include_extended:
            return None, ()
        record = _read_managed(path, ("task",), plan_core.TASK_SCALARS)
        if record is not None:
            record["type"] = "task_history"
            record["project_id"] = record.get("project")
        return record, ()
    if top == "People":
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            return None, ()
        try:
            team_rec, _ = storage.parse_record(path, raw_bytes, kinds=teams.TEAM_KINDS)
        except storage.UnmanagedMarkdown:
            team_rec = None
        except ValueError:
            team_rec = None
        if team_rec is not None:
            try:
                state_store.apply_revision(root, team_rec)
                summary_text, sum_win = teams.read_group_summary(root, team_rec)
                parent_id, parent_idx, _, _ = teams.read_group_parent(root, path, team_rec)
                leads, _ = teams.read_group_leads(root, path, team_rec)
                members, _ = teams.read_group_links(root, path, team_rec)
            except (ValueError, OSError):
                return None, ()
            body_lines = team_rec["body"].splitlines()
            base = team_rec["body_start"]
            summary_lines = []
            if sum_win is not None:
                _, b_start, b_end = sum_win
                for idx in range(b_start, b_end):
                    if body_lines[idx].strip():
                        summary_lines.append((base + idx, body_lines[idx].strip()))
            link_lines = []
            if parent_id is not None and parent_idx is not None and parent_idx >= 0:
                link_lines.append(("Подчинение", base + parent_idx))
            for _, idx in leads.values():
                if idx >= 0:
                    link_lines.append(("Руководитель", base + idx))
            for _, idx in members.values():
                if idx >= 0:
                    link_lines.append(("Участники", base + idx))
            team_rec["raw"] = raw_bytes.decode("utf-8")
            team_rec["_org_meta"] = {
                "summary": summary_text,
                "parentId": parent_id,
                "leadIds": list(leads.keys()),
                "memberIds": list(members.keys()),
                "summaryLines": summary_lines,
                "linkLines": link_lines,
            }
            return team_rec, ()
        _, record, facts = next(People(root).fact_cards((path,), skipped=skipped.append), (path, None, ()))
        if record is not None:
            record["_skipped"] = bool(skipped)
            if not skipped:
                record["raw"] = raw_bytes.decode("utf-8")
                record["_placement"] = person_placement(root, path)
                try:
                    mgr_id, _, _ = read_person_manager(root, path, record)
                except ValueError:
                    mgr_id = None
                record["_manager_id"] = mgr_id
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
        record = _read_managed(path, ("task",), plan_core.TASK_SCALARS, fallback_unmanaged=True)
        if record is not None and record["type"] == "task":
            record["project_id"] = record.get("project")
        return record, ()
    if top == "Plans":
        return _read_managed(
            path,
            ("plan", "objective", "key_result", "gantt_group"),
            (cycle_snapshots.CYCLE_SEAL, "plan_id", "group_key", *okr_core.KR_FIELDS),
            fallback_unmanaged=True,
        ), ()
    if top == "Reports":
        report_fields = tuple(dict.fromkeys((*storage.REPORT_ISSUE_FIELDS, *storage.WEEKLY_REPORT_FIELDS, "closed_at")))
        return _read_managed(path, ("report_issue", "weekly_review"), report_fields, fallback_unmanaged=True), ()
    if top == "Inbox" or parts[:2] in (("Sources", "Originals"), ("Sources", "Extracted")):
        loaded = _read_plain_text(path)
        if loaded is None:
            return None, ()
        text, digest = loaded
        doc_type = "inbox" if top == "Inbox" else "original"
        return {"id": None, "type": doc_type, "title": path.stem, "aliases": [], "direction": None,
                "revision": digest, "text": text, "is_markdown": path.suffix.lower() == ".md"}, ()
    return None, ()


def _private_source_lines(root):
    """Map source SHA-256 digests to line numbers classified as personal in People/ cards."""
    masked = {}
    for _, _, facts in People(root).fact_cards(skipped=lambda _path: None):
        for fact in facts:
            if fact["visibility"] == "personal":
                masked.setdefault(fact["sourceId"], set()).add(fact["line"])
    return masked


def _load_private_refs(db):
    """Load current personal source line map directly from SQLite private_source_refs."""
    masked = {}
    for row in db.execute("SELECT source_id, line FROM private_source_refs"):
        masked.setdefault(row["source_id"], set()).add(row["line"])
    return masked


def _upsert_org_entity(db, relative, record):
    kind = record["type"]
    if kind == "person" and not record.get("_skipped"):
        contacts_json = (
            json.dumps(record["contacts"], ensure_ascii=False)
            if record.get("contacts") is not None
            else None
        )
        db.execute(
            """INSERT OR REPLACE INTO org_entities(
                   path, entity_type, id, title, aliases, role, focus, contacts,
                   status, placement, group_kind, summary, external_id,
                   parent_id, manager_id, lead_ids, member_ids
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                relative, "person", record["id"], record["title"],
                json.dumps(record.get("aliases") or [], ensure_ascii=False),
                record.get("role"), record.get("focus"), contacts_json,
                record.get("status") or "active", record.get("_placement") or "root",
                None, None, record.get("external_id"),
                None, record.get("_manager_id"), "[]", "[]",
            ),
        )
    elif kind == "team":
        meta = record.get("_org_meta") or {}
        db.execute(
            """INSERT OR REPLACE INTO org_entities(
                   path, entity_type, id, title, aliases, role, focus, contacts,
                   status, placement, group_kind, summary, external_id,
                   parent_id, manager_id, lead_ids, member_ids
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                relative, "team", record["id"], record["title"],
                json.dumps(record.get("aliases") or [], ensure_ascii=False),
                None, None, None,
                record.get("status") or "active", None,
                record.get("group_kind"), meta.get("summary"), record.get("external_id"),
                meta.get("parentId"), None,
                json.dumps(meta.get("leadIds") or [], ensure_ascii=False),
                json.dumps(meta.get("memberIds") or [], ensure_ascii=False),
            ),
        )


def _refresh_team_fts_suffixes(db):
    """Keep team title FTS terms_suffix enriched with ancestor names, leads, and members."""
    people_names = {}
    team_rows = {}
    for row in db.execute(
        "SELECT entity_type, id, title, parent_id, lead_ids, member_ids FROM org_entities"
    ):
        if row["entity_type"] == "person":
            people_names[row["id"]] = row["title"]
        elif row["entity_type"] == "team":
            team_rows[row["id"]] = {
                "title": row["title"],
                "parent_id": row["parent_id"],
                "lead_ids": json.loads(row["lead_ids"]) if row["lead_ids"] else [],
                "member_ids": json.loads(row["member_ids"]) if row["member_ids"] else [],
            }
    if not team_rows:
        return
    for row in db.execute(
        """SELECT l.key AS rowid, d.id AS team_id, l.terms_suffix
           FROM lines l JOIN documents d ON d.key=l.document
           WHERE d.type='team' AND l.kind='title'"""
    ).fetchall():
        tid = row["team_id"]
        unit = team_rows.get(tid)
        if unit is None:
            continue
        parts = []
        seen = {tid}
        cur = unit["parent_id"]
        while cur and cur not in seen and cur in team_rows:
            seen.add(cur)
            parts.append(team_rows[cur]["title"])
            cur = team_rows[cur]["parent_id"]
        for pid in (*unit["lead_ids"], *unit["member_ids"]):
            pname = people_names.get(pid)
            if pname:
                parts.append(pname)
        desired = (" " + normalize(" ".join(parts))) if parts else ""
        if desired == row["terms_suffix"]:
            continue
        rowid = row["rowid"]
        db.execute(
            """INSERT INTO fragments(fragments,rowid,title_terms,alias_terms,heading_terms,body_terms)
               SELECT 'delete',rowid,title_terms,alias_terms,heading_terms,body_terms FROM fragment_terms
               WHERE rowid=?""",
            (rowid,),
        )
        db.execute("UPDATE lines SET terms_suffix=? WHERE key=?", (desired, rowid))
        db.execute(
            """INSERT INTO fragments(rowid,title_terms,alias_terms,heading_terms,body_terms)
               SELECT rowid,title_terms,alias_terms,heading_terms,body_terms FROM fragment_terms
               WHERE rowid=?""",
            (rowid,),
        )


def _index_file(db, root, relative, stamp, archive_owners, state_map, *, arc_map=None, include_extended=False, private_sources=None):
    path = storage.inside_vault(root, relative)
    md_stamp = stamp.split("|", 1)[0]
    skipped = []
    record, facts = _load_record(db, root, path, relative, archive_owners, skipped,
                                 include_extended=include_extended)
    stored_stamp = _combined_stamp(stamp, state_map, record["type"], record["id"], arc_map=arc_map) if record is not None else stamp
    row = db.execute("INSERT INTO documents(path,stamp,person_warning) VALUES (?,?,?)", (relative, stored_stamp, bool(skipped)))
    if record is not None:
        key = row.lastrowid
        aliases = record["aliases"]
        names = "\x1f" + "\x1f".join(" ".join(word_stems(n)) for n in [record["title"], *aliases]) + "\x1f"
        archive_signature = None
        if record["type"] in ("project", "direction"):
            manifest = {
                name: [marker["sha256"], marker.get("originSha256")]
                for name, marker in archive_reader.pointers(record, root=root).items()
            }
            archive_signature = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
        db.execute("""UPDATE documents SET id=?,type=?,title=?,aliases=?,alias_terms=?,direction=?,
                      revision=?,brief_names=?,project_id=?,archive_signature=? WHERE key=?""",
                   (record["id"], record["type"], record["title"], json.dumps(aliases, ensure_ascii=False),
                    normalize(" ".join(aliases)), record.get("direction"), record["revision"], names,
                    record.get("project_id"), archive_signature, key))
        if record["type"] in ("person", "team"):
            _upsert_org_entity(db, relative, record)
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
        if record["type"] in ("inbox", "original") and private_sources is not None:
            masked_lines = private_sources.get(record["revision"])
        db.executemany("""INSERT INTO lines(document,line,text,heading,terms_suffix,brief,fact_id,kind,direction,history)
                          VALUES (?,?,?,?,?,?,?,?,?,?)""",
                       ((key, *line) for line in _lines(path, record, facts, private_lines=masked_lines, root=root)))
        db.execute("""INSERT INTO fragments(rowid,title_terms,alias_terms,heading_terms,body_terms)
                      SELECT rowid,title_terms,alias_terms,heading_terms,body_terms FROM fragment_terms
                      WHERE rowid IN (SELECT key FROM lines WHERE document=?)""", (key,))
    if _stamp(path) != md_stamp:
        raise storage.ConflictError("Карточка изменилась во время индексирования. Повторите запрос.")


def _update_documents(db, root, files, previous, changed, state_map, *, arc_map=None, include_extended=False, private_sources=None):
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
    archive_owners = {}
    for relative, stamp in files.items():
        if relative in changed:
            if private_sources is None and relative.startswith(("Inbox/", "Sources/Originals/", "Sources/Extracted/")):
                private_sources = _load_private_refs(db)
            _index_file(db, root, relative, stamp, archive_owners, state_map, arc_map=arc_map,
                        include_extended=include_extended, private_sources=private_sources)


def _owner_states(db):
    return {(row[0], row[1]): tuple(row[2:]) for row in db.execute(
        "SELECT type,id,path,title,aliases,direction,archive_signature FROM documents WHERE type IN ('project','direction') ORDER BY path")}


def _sync(db, root, files, state_map, arc_map, signature, *, include_extended=False):
    previous = {row["path"]: row for row in db.execute("SELECT key,path,stamp,type,id,revision FROM documents")}
    names = files.keys() | previous.keys()
    changed = set()
    for name in names:
        if name not in previous or name not in files:
            changed.add(name)
            continue
        prev = previous[name]
        cur = _combined_stamp(files[name], state_map, prev["type"], prev["id"], arc_map=arc_map)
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

    old_private = _load_private_refs(db) if (people_changed and include_extended) else None
    owners_before = _owner_states(db) if archives else {}

    if people_changed:
        _update_documents(db, root, files, previous, people_changed, state_map, arc_map=arc_map,
                          include_extended=include_extended)
        _refresh_team_fts_suffixes(db)

    private_sources = None
    changed_sids = set()
    if people_changed and include_extended:
        new_private = _load_private_refs(db)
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
        _update_documents(db, root, files, previous, other_changed, state_map, arc_map=arc_map,
                          include_extended=include_extended, private_sources=private_sources)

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
        _update_documents(db, root, files, previous, changed_archives, state_map, arc_map=arc_map, include_extended=include_extended)
    if db.execute("""SELECT 1 FROM documents WHERE type='person' GROUP BY id HAVING count(*)>1""").fetchone():
        raise ValueError("Один ID человека найден в нескольких карточках.")
    if had_person_facts_deleted or changed_sids:
        # An owner can make a previously shared fact private. Merge FTS tombstones
        # while secure_delete is on so the old terms leave the on-disk cache too.
        db.execute("INSERT INTO fragments(fragments) VALUES ('optimize')")
    db.execute("DELETE FROM metadata")
    db.execute("INSERT INTO metadata VALUES (?)", (signature,))


def _replace(root, database, files, state_map, arc_map, signature, *, include_extended=False):
    fd, name = tempfile.mkstemp(dir=database.parent, suffix=".sqlite3")
    os.close(fd)
    temporary = Path(name)
    try:
        with _connect(temporary) as db, db:
            db.executescript(_SCHEMA)
            db.execute(f"PRAGMA user_version={_VERSION}")
            _sync(db, root, files, state_map, arc_map, signature, include_extended=include_extended)
        os.replace(temporary, database)
    finally:
        temporary.unlink(missing_ok=True)


def _update(root, database, *, force=False, include_extended=False):
    database.parent.mkdir(exist_ok=True)
    with storage.vault_lock(database.parent, write=True):
        files, state_map, arc_map, signature = _manifest(root, include_extended=include_extended)
        if not force and database.is_file():
            try:
                with _connect(database) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    stored = _signature(db)
                    if stored == signature:
                        return False
                    if stored is not None:
                        db.execute("PRAGMA secure_delete=ON")
                        _sync(db, root, files, state_map, arc_map, signature, include_extended=include_extended)
                        return True
            except sqlite3.DatabaseError as error:
                if isinstance(error, sqlite3.OperationalError) and "locked" in str(error).lower():
                    raise
        _replace(root, database, files, state_map, arc_map, signature, include_extended=include_extended)
        return True


def rebuild(root):
    root = Path(root).resolve()
    _update(root, _database(root), force=True, include_extended=True)
    # Remove retired legacy unified.sqlite3 cache when upgrading to the single unified index.
    legacy = _database(root, "unified.sqlite3")
    try:
        if legacy.is_file() and not legacy.is_symlink():
            legacy.unlink()
    except OSError:
        pass


def unified_rebuild(root):
    """Force-rebuild the unified multi-scope FTS5 index from vault files."""
    rebuild(root)


@contextmanager
def _current(root, database, *, allow_sync=True, include_extended=True):
    if database.is_file():
        _, _, _, signature = _manifest(root, include_extended=include_extended)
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
    """Pin one SQLite read transaction on the unified catalogue and FTS5 index."""
    with _current(root, _database(root), allow_sync=allow_sync, include_extended=True) as result:
        yield result


@contextmanager
def unified_current(root, *, allow_sync=True):
    """Pin one SQLite read transaction on the unified multi-scope search index."""
    with _current(root, _database(root), allow_sync=allow_sync, include_extended=True) as result:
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


def catalogue_paths(root, kind, folder, identifiers):
    """Resolve specific managed IDs via the warm unified SQLite catalogue, or None to fall back."""
    if not identifiers:
        return []
    prefix = folder.rstrip("/") + "/"
    with optional(root, allow_sync=False) as db:
        if db is None:
            return None
        try:
            # Any unindexed file in this folder may be a malformed card that requires normal error reporting.
            if db.execute(
                "SELECT 1 FROM documents WHERE path LIKE ? AND type IS NULL LIMIT 1", (prefix + "%",),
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
            return [storage.inside_vault(root, row["path"]) for row in rows]
        except sqlite3.DatabaseError:
            return None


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
