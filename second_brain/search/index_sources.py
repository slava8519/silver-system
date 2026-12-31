"""Load and project searchable source lines independently of SQLite writes."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterable, Iterator, Mapping, Optional
from urllib.parse import unquote

from ..core import archive_reader, project_layout, storage
from ..core.api import (
    GANTT_GROUP_FIELDS,
    KR_FIELDS,
    OBJECTIVE_FIELDS,
    PLAN_SCALARS,
    REPORT_ISSUE_FIELDS,
    TASK_SCALARS,
    WEEKLY_REVIEW_FIELDS,
)
from ..core.markdown_sections import headings as markdown_headings, prose_lines
from ..core.source_lines import THEMATIC_BREAK, source_lines
from ..people.index_api import index_record


ArchiveOwners = dict[tuple[str, str], Optional[tuple[Path, Mapping[str, Any]]]]
PlainLine = tuple[int, str, Optional[str]]
IndexLine = tuple[int, str, str, str, bool, Optional[str], Optional[str], Optional[str], bool]

MAX_PLAIN_BYTES = 2 * 1024 * 1024
INDEX_SCALARS_BY_KIND: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(storage.KINDS, ()),
    "task": TASK_SCALARS,
    "plan": PLAN_SCALARS,
    "objective": OBJECTIVE_FIELDS,
    "key_result": KR_FIELDS,
    "gantt_group": GANTT_GROUP_FIELDS,
    "report_issue": REPORT_ISSUE_FIELDS,
    "weekly_review": WEEKLY_REVIEW_FIELDS,
}
PLANS_INDEX_KINDS: tuple[str, ...] = ("plan", "objective", "key_result", "gantt_group")
PLANS_INDEX_SCALARS: tuple[str, ...] = tuple(
    dict.fromkeys(field for kind in PLANS_INDEX_KINDS for field in INDEX_SCALARS_BY_KIND[kind])
)
REPORTS_INDEX_KINDS: tuple[str, ...] = ("report_issue", "weekly_review")
REPORTS_INDEX_SCALARS: tuple[str, ...] = tuple(
    dict.fromkeys(field for kind in REPORTS_INDEX_KINDS for field in INDEX_SCALARS_BY_KIND[kind])
)
_TASK_EVIDENCE_FIELDS = ("status", "due", "next_step", "start", "baseline", "forecast", "completed", "task_kind")
_KR_EVIDENCE_FIELDS = ("objective", "unit", "target")
_PERSON_PROFILE_FIELDS = ("title", "aliases", "role", "focus", "contacts", "status")
_TEAM_HEADER_FIELDS = ("title", "aliases", "group_kind", "status")


def _read_plain_text(path: Path) -> tuple[str, str] | None:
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


def _yaml_frontmatter_end(lines: list[str]) -> int:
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


def _visible_prose(body_lines: list[str], start_line: int, *, skip_headings: tuple[str, ...] = ()) -> Iterator[PlainLine]:
    for index, text in prose_lines(body_lines):
        stripped = text.strip()
        if not stripped or stripped in skip_headings or THEMATIC_BREAK.fullmatch(stripped):
            continue
        if text != body_lines[index]:
            text = text.rstrip()
        yield start_line + index, text, None


def _plain_lines(record: Mapping[str, Any]) -> Iterator[PlainLine]:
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


def _card_body_lines(record: Mapping[str, Any]) -> Iterator[PlainLine]:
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


def _heading_context(
    body_lines: list[str], start_line: int, *, doc_title: str | None = None
) -> dict[int, str]:
    """Map 1-based line numbers to their enclosing Markdown section heading chain."""
    heads = markdown_headings(body_lines)
    if not heads:
        return {}
    stack: list[tuple[int, str]] = []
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


def index_lines(
    path: Path, record: Mapping[str, Any], facts: Iterable[dict[str, Any]], *,
    private_lines: set[int] | None, root: Path,
) -> Iterator[IndexLine]:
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
        # A heading contributes terms to the following public lines as well.
        if private_lines:
            for number in private_lines:
                if 1 <= number <= len(raw_lines):
                    raw_lines[number - 1] = ""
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
    projected: list[dict[str, Any]] = []
    hidden: set[int] = set()
    if is_stream:
        projected, hidden = project_layout.projection(record, root=root)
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
    for number, line, history in source_lines(path, record, hidden, root=root):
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


def _read_managed(
    path: Path, kinds: tuple[str, ...], optional_scalars: tuple[str, ...], *, fallback_unmanaged: bool = False
) -> dict[str, Any] | None:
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
    return dict(record)


def load_record(
    db: sqlite3.Connection, root: Path, path: Path, relative: str, archive_owners: ArchiveOwners, skipped: list[Path]
) -> tuple[dict[str, Any] | None, Iterable[dict[str, Any]]]:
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
        archived_owner = archive_owners[cache_key]
        try:
            return (archive_reader.read_path(root, path, owner=archived_owner) if archived_owner is not None else None), ()
        except FileNotFoundError:
            return None, ()  # A staged or unreferenced part is outside search.
    if parts[:2] == ("Archive", "Tasks"):
        record = _read_managed(path, ("task",), TASK_SCALARS)
        if record is not None:
            record["type"] = "task_history"
            record["project_id"] = record.get("project")
        return record, ()
    if top == "People":
        return index_record(root, path, skipped)
    if top in storage.KINDS.values():
        try:
            return dict(storage.read_record(path, include_raw=True)), ()
        except storage.UnmanagedMarkdown:
            loaded = _read_plain_text(path)
            if loaded is None:
                return None, ()
            text, digest = loaded
            return {"id": None, "type": "unmanaged", "title": path.stem, "aliases": [],
                    "direction": None, "revision": digest, "text": text, "is_markdown": True}, ()
    if top == "Tasks":
        record = _read_managed(path, ("task",), TASK_SCALARS, fallback_unmanaged=True)
        if record is not None and record["type"] == "task":
            record["project_id"] = record.get("project")
        return record, ()
    if top == "Plans":
        return _read_managed(path, PLANS_INDEX_KINDS, PLANS_INDEX_SCALARS, fallback_unmanaged=True), ()
    if top == "Reports":
        return _read_managed(path, REPORTS_INDEX_KINDS, REPORTS_INDEX_SCALARS, fallback_unmanaged=True), ()
    if top == "Inbox" or parts[:2] in (("Sources", "Originals"), ("Sources", "Extracted")):
        loaded = _read_plain_text(path)
        if loaded is None:
            return None, ()
        text, digest = loaded
        doc_type = "inbox" if top == "Inbox" else "original"
        return {"id": None, "type": doc_type, "title": path.stem, "aliases": [], "direction": None,
                "revision": digest, "text": text, "is_markdown": path.suffix.lower() == ".md"}, ()
    return None, ()
