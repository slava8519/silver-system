"""A read-only, paged view of the current records and confirmed events of each direction."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Optional, Sequence
from urllib.parse import quote

from ..core.types import EvidenceRef, Record
from ..core import evidence, state_store, storage
from . import project_updates
from ..core.markdown_sections import fenced_lines, headings
from ..planning import work_api as gantt_core
from ..core.entry_dates import validate_due
from ..planning.work_api import Planning
from ..core.citations import line_ref
from ..planning.work_api import schedule_history
from ..work.api import task_is_inactive, task_terminal_state
from ..project_records.api import (
    visible_originals,
    project_status_group as project_status_group,
    is_closed_project_status as is_closed_project_status,
)


_DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})(?:\s*[·:—–]\s*|\.\s+|\s+)(.+)$")
_BULLET = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\((?:<[^>]*>|[^)]+)\)")
_WIKI = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")


def _short(value: str, limit: int = 220) -> str:
    text = " ".join(value.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _plain(value: str) -> str:
    text = re.sub(r"<!--.*?(?:-->|$)", "", value, flags=re.S)
    text = _MD_LINK.sub(lambda m: m[1], text)
    text = _WIKI.sub(lambda m: m[2] or Path(m[1]).name, text)
    return _short(_BULLET.sub("", text))


def _dated(text: str, date: str | None = None) -> tuple[str | None, str]:
    match = _DATE_PREFIX.match(text)
    if match:
        recorded = match[1]
        if "." in recorded:
            recorded = "-".join(reversed(recorded.split(".")))
        try:
            recorded = validate_due(recorded)
        except ValueError:
            return date, text
        if not date or date == recorded:
            return recorded, match[2]
    return date, text


def _card(record: Mapping[str, Any], path: Path, root: Path, kind: str | None = None) -> dict[str, Any]:
    card: dict[str, Any] = {
        "id": record["id"], "type": kind or record["type"],
        "title": _short(record["title"], 100), "path": path.relative_to(root).as_posix(),
    }
    if record["type"] == "project":
        card["statusGroup"] = project_status_group(record.get("status"))
    elif record["type"] in ("task", "milestone"):
        card["statusGroup"] = project_status_group(record.get("status"))
        card["terminalState"] = task_terminal_state(record)
    return card


def _location(card: Mapping[str, Any], record: Mapping[str, Any], number: int) -> dict[str, Any]:
    identifier = quote(card["id"], safe="")
    if card["type"] in ("task", "milestone"):
        digest = line_ref(record["source_lines"][number - 1])
        href = f"/source/{identifier}?kind=task&line={number}&ref={digest}#cited-line"
    else:
        href = f"#record/{identifier}?line={number}&revision={record['revision']}"
    return {"path": card["path"], "line": number, "href": href}


def _item(text: str, card: Mapping[str, Any], record: Mapping[str, Any], line: int, kind: str) -> dict[str, Any]:
    return {"kind": kind, "text": _plain(text), "record": card, "source": _location(card, record, line)}


def _manual(record: Mapping[str, Any]) -> Iterator[tuple[str, str, int]]:
    """An explicit event section gives ordinary Markdown its meaning without guessing from titles or dates."""
    lines = record["body"].splitlines()
    sections = headings(lines)
    code, _ = fenced_lines(lines)
    content_start = 0
    section, comment = "intro", False
    for index, raw in enumerate(lines):
        if index in code or index < content_start:
            continue
        if comment:
            if "-->" not in raw:
                continue
            raw = raw.partition("-->")[2]
            comment = False
        if "<!--" in raw:
            comment = "-->" not in raw.partition("<!--")[2]
            raw = raw.partition("<!--")[0]
        if index in sections:
            level, title, content_start = sections[index]
            if level == 2:
                section = _plain(title).casefold()
            elif (level == 1 and section != "intro") or (level > 2 and section == "intro"):
                section = ""
            continue
        text = _plain(raw)
        if text and not raw.startswith(("    ", "\t", ">")):
            kind = {"коротко": "brief", "последнее": "event", "события": "event",
                    "intro": "description", "описание": "description"}.get(section)
            if kind:
                yield kind, text, record["body_start"] + index


class SourceCache:
    def __init__(self) -> None:
        self.records: dict[Path, Any] = {}
        self.refs: dict[tuple[object, ...], Optional[EvidenceRef]] = {}


def _brief(root: Path, entries: list[tuple[dict[str, Any], int, int]], cache: SourceCache) -> dict[str, Any] | None:
    paragraphs = [e for e in entries if e[0]["field"] == "brief"]
    if len(paragraphs) > 1:
        paragraphs = [e for e in paragraphs if visible_originals(root, e[0]["sources"], cache.records)]
    return project_updates.current_brief(paragraphs)


def _resolved(
    root: Path, refs: Sequence[Mapping[str, Any]], fallback: dict[str, Any] | None, cache: SourceCache,
    scope: _Direction,
) -> dict[str, Any] | None:
    """Only show available supporting passages. Archive originals may contain adjacent personal details."""
    if not refs:
        return fallback
    if not visible_originals(root, refs, cache.records):
        return None
    for ref in refs:
        if evidence.is_original_path(ref["path"]):
            return fallback
        key = tuple(ref.get(k) for k in ("id", "path", "line", "ref", "quote"))
        if key not in cache.refs:
            try:
                cache.refs[key] = project_updates.verify_source(root, ref, resolve=True)
            except (ValueError, KeyError, OSError):
                cache.refs[key] = None
        found = cache.refs[key]
        if found:
            shared_card = found["id"] in scope.source_areas and scope.source_areas[found["id"]] in (None, scope.card["id"])
            if not shared_card:
                return fallback
            return {"path": found["path"], "line": found["line"], "href": found["href"]}
    return None


class _Direction:
    def __init__(
        self, root: Path, record: Mapping[str, Any], path: Path, source_areas: Mapping[str, str | None],
        cache: SourceCache,
    ) -> None:
        self.source_areas = source_areas
        self.card = _card(record, path, root)
        self.own: dict[str, Any] | None = None
        self.description: dict[str, Any] | None = None
        self.desk: list[dict[str, Any]] = []
        self.choices: dict[str, tuple[tuple[int, int, str, str], dict[str, Any]]] = {}
        self.events: dict[tuple[str | None, str, str, int], dict[str, Any]] = {}
        self.projects = self.tasks = 0
        covered: set[int] = set()
        try:
            _, entries, _ = project_updates.parse_layout(record, root=root)
        except ValueError:
            entries = []
        for row, begin, stop in entries:
            is_managed = bool(row.get("compact") or row["updated"] is not None or row["sources"])
            if is_managed or row["field"] == "desk":
                covered.update(range(record["body_start"] + begin, record["body_start"] + stop))
        current = _brief(root, entries, cache)
        if current and current["text"] and (current.get("compact") or current["updated"] is not None or current["sources"]):
            entry = _item(current["text"], self.card, record, current["line"], "brief")
            entry["source"] = _resolved(root, current["sources"], entry["source"], cache, self)
            if entry["source"]:
                self.own = entry
        for item_row, _, _ in entries:
            if item_row["field"] == "desk":
                entry = _item(item_row["text"], self.card, record, item_row["line"], "desk")
                entry["source"] = _resolved(root, item_row["sources"], entry["source"], cache, self)
                if entry["source"] and entry["text"]:
                    self.desk.append({
                        "text": entry["text"], "date": item_row.get("date"),
                        "record": entry["record"], "source": entry["source"],
                    })
            elif item_row["field"] == "event" and (item_row.get("compact") or item_row["updated"] is not None or item_row["sources"]):
                entry = _item(item_row["text"], self.card, record, item_row["line"], "event")
                entry["source"] = _resolved(root, item_row["sources"], entry["source"], cache, self)
                self.event(entry, item_row["date"], dated_prose=item_row["updated"] is None and not item_row["sources"])
        for kind, text, line in _manual(record):
            if line in covered:
                continue
            entry = _item(text, self.card, record, line, kind)
            if kind == "brief" and self.own is None:
                self.own = entry
            elif kind == "description" and self.description is None:
                self.description = entry
            elif kind == "event":
                self.event(entry, dated_prose=True)
        if self.own is None:
            self.own = _state(record, self.card)

    def offer(self, group: str, priority: int, entry: dict[str, Any] | None, *, closed: bool = False) -> None:
        if not entry or not entry["text"]:
            return
        rank = (int(bool(closed)), priority, entry["record"]["title"].casefold(), entry["record"]["id"])
        if group not in self.choices or rank < self.choices[group][0]:
            self.choices[group] = rank, entry

    def event(self, entry: dict[str, Any], date: str | None = None, *, dated_prose: bool = False) -> None:
        if not entry["source"] or not entry["text"]:
            return
        text = entry["text"]
        if date or dated_prose:
            date, text = _dated(text, date)
        event: dict[str, Any] = {"text": text, "date": date, "record": entry["record"], "source": entry["source"]}
        key = (date, text, event["source"]["path"], event["source"]["line"])
        self.events.setdefault(key, event)

    def output(self) -> dict[str, Any]:
        if self.own:
            briefs, brief_total = [self.own], 1
        else:
            briefs = [entry for _, entry in sorted(self.choices.values(), key=lambda value: value[0])[:2]]
            brief_total = len(self.choices)
            if not briefs and self.description:
                briefs, brief_total = [self.description], 1
        # A project journal already places its latest entry first for a given date.
        # Citation coordinates describe the source document, not the order of events.
        events = sorted(self.events.values(), key=lambda event: event["date"] or "", reverse=True)
        latest = events[0] if events and (events[0]["date"] or len(events) == 1) else None
        same_day = [event for event in events[1:] if latest and latest["date"] and event["date"] == latest["date"]]
        return {**{k: self.card[k] for k in ("id", "title", "path")}, "projectCount": self.projects,
                "taskCount": self.tasks, "briefs": briefs, "briefTotal": brief_total,
                "desk": self.desk[:5], "deskCount": len(self.desk),
                "latest": latest, "sameDay": same_day[:4], "sameDayTotal": len(same_day),
                "hasUndated": any(e["date"] is None for e in events)}


def _state(record: Mapping[str, Any], card: Mapping[str, Any]) -> dict[str, Any] | None:
    for field, label in (("status", "Статус"), ("completed", "Завершено"), ("next_step", "Следующий шаг"),
                         ("forecast", "Прогноз"), ("due", "Согласованный срок")):
        if record.get(field):
            return _item(f"{label} — {record[field]}", card, record, record["field_lines"][field], field)
    return None


def _project(root: Path, scope: _Direction, path: Path, record: Record, cache: SourceCache) -> None:
    state_store.apply_revision(root, record)
    card = _card(record, path, root)
    closed = is_closed_project_status(record.get("status"))
    scope.projects += 1
    _, entries, _ = project_updates.parse_layout(record, root=root)
    current = _brief(root, entries, cache)
    if current and current["text"]:
        entry = _item(current["text"], card, record, current["line"], "brief")
        entry["source"] = _resolved(root, current["sources"], entry["source"], cache, scope)
        if entry["source"]:
            scope.offer(card["id"], 0, entry, closed=closed)
    scope.offer(card["id"], 2, _state(record, card), closed=closed)
    for event, _, _ in entries:
        if event["field"] == "event":
            entry = _item(event["text"], card, record, event["line"], "event")
            entry["source"] = _resolved(root, event["sources"], entry["source"], cache, scope)
            scope.event(entry, event["date"], dated_prose=event["updated"] is None and not event["sources"])


def _work(
    root: Path, scope: _Direction, path: Path, record: Mapping[str, Any], group: str, cache: SourceCache, *,
    closed_project: bool = False,
) -> None:
    card = _card(record, path, root, "milestone" if record.get("task_kind") == "milestone" else "task")
    cancelled = record.get("resolution") == "cancelled"
    closed = closed_project or task_is_inactive(record)
    scope.tasks += 1
    lines = record["body"].splitlines(keepends=True)
    for field in ("brief", "latest"):
        try:
            rows = gantt_core.read_entries(lines, field, base=record["body_start"], record=record, root=root)
        except (ValueError, KeyError):
            continue
        for saved, index, _ in rows:
            line = record["body_start"] + index + int(lines[index].startswith(gantt_core.GANTT_OPEN))
            entry = _item(saved["text"], card, record, line, field)
            entry["source"] = _resolved(root, saved["sources"], entry["source"], cache, scope)
            if field == "latest":
                scope.event(entry, saved.get("date"), dated_prose=saved["id"].startswith("markdown-"))
            elif entry["source"] and not cancelled:
                scope.offer(group, 1, entry, closed=closed)
    if cancelled:
        entry = _item("Работа отменена", card, record, record["field_lines"]["resolution"], "resolution")
        scope.offer(group, 3, entry, closed=True)
        return
    scope.offer(group, 3, _state(record, card), closed=closed)
    if record.get("completed"):
        try:
            day = validate_due(record["completed"])
            changes = [c for c in schedule_history(record, card["path"], root=root) if c["field"] == "completed"]
        except (KeyError, ValueError):
            return
        entry = _item("Веха достигнута" if card["type"] == "milestone" else "Работа завершена",
                      card, record, record["field_lines"]["completed"], "completed")
        if changes and changes[-1]["after"] == day and not changes[-1].get("ownerConfirmed"):
            entry["source"] = _resolved(root, changes[-1]["sources"], entry["source"], cache, scope)
        scope.event(entry, day)


def direction_overview(
    root: Path | str, *, limit: int = 5, offset: int = 0, direction: str | None = None,
) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    root = Path(root).expanduser().resolve()
    with storage.vault_lock(root, write=False):
        records = list(storage.iter_records(root))
        ids = Counter(r["id"] for _, r in records)
        areas = sorted(((path, r) for path, r in records if r["type"] == "direction" and ids[r["id"]] == 1
                        and (direction is None or r["id"] == direction)),
                       key=lambda pair: (pair[1]["title"].casefold(), pair[1]["id"]))
        if direction is not None and not areas:
            raise ValueError("Направление не найдено или его ID неоднозначен.")
        source_areas = {r["id"]: r.get("direction") for _, r in records if ids[r["id"]] == 1}
        cache = SourceCache()
        scopes = {
            r["id"]: _Direction(root, state_store.apply_revision(root, r), path, source_areas, cache)
            for path, r in areas[offset:offset + limit]
        }
        if scopes:
            project_areas, closed_projects = {}, set()
            for path, record in records:
                if ids[record["id"]] != 1:
                    continue
                area = record.get("direction")
                if record["type"] == "project":
                    project_areas[record["id"]] = area
                    if is_closed_project_status(record.get("status")):
                        closed_projects.add(record["id"])
                    if area in scopes:
                        _project(root, scopes[area], path, record, cache)
                elif record["type"] == "note" and area in scopes:
                    card = _card(record, path, root)
                    for kind, text, line in _manual(record):
                        if kind == "brief":
                            scopes[area].offer(card["id"], 4, _item(text, card, record, line, kind))
                        elif kind == "event":
                            scopes[area].event(_item(text, card, record, line, kind), dated_prose=True)
            for path, data, task, _ in Planning(root).entries("task"):
                project = task.get("project")
                area = task.get("direction") or (project_areas.get(project) if project else None)
                if area and area in scopes:
                    group = project if project and project_areas.get(project) == area else task["id"]
                    with_lines = {**task, "source_lines": data.decode("utf-8").splitlines()}
                    _work(root, scopes[area], path, with_lines, group, cache, closed_project=project in closed_projects)
        return {"items": [s.output() for s in scopes.values()], "total": len(areas), "truncated": offset + limit < len(areas)}
