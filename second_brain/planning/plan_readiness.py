"""Page through saved readiness and evidence signals for the tasks of one plan."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence
from datetime import date

from ..core import brief, storage
from ..core import project_layout
from .cycles import closed_metadata, frozen_rows
from .gantt_core import changes_for, row_fields
from .gantt_feedback import pending_task
from ..okr.api import current_readiness, newer_event, visible_snapshot
from .planning import Planning
from .schedule_entries import PLAN_DATES


DirectionEvents = dict[str, list[tuple[str, int, str, str]]]


def _summary(task: Mapping[str, Any], reading: Mapping[str, Any] | None) -> dict[str, Any]:
    row = {"id": task["id"], "title": task.get("title"), "value": reading["value"] if reading else None}
    brief.clip_fields(row, ("title",))
    if task.get("missing"):
        row["missing"] = True
    if reading:
        row.update(date=reading["date"], kind=reading["kind"], actor=reading["actor"])
        if reading.get("ownerConfirmed"):
            row["ownerConfirmed"] = True
        if reading.get("line"):
            row["cardLine"] = reading["line"]
        if reading.get("source"):
            ref = reading["source"]
            row["source"] = {"path": ref["path"], "line": ref["line"]}
            if ref.get("unavailable"):
                row["source"]["unavailable"] = True
    return row


def _direction_event_index(root: Path, direction_ids: set[str]) -> DirectionEvents:
    """Map each direction ID to its live dated sourced events (newest first)."""
    index: DirectionEvents = {}
    if not direction_ids:
        return index
    for path, record in storage.iter_records(root, direction_ids=direction_ids):
        if record["type"] != "direction" or record["id"] not in direction_ids:
            continue
        try:
            _, entries, _ = project_layout.parse_layout(record, root=root)
        except ValueError:
            continue
        rel = path.relative_to(root).as_posix()
        events = [
            (entry["date"], entry["line"], entry["text"], rel)
            for entry, _, _ in entries
            if entry["field"] == "event" and entry.get("date") and entry.get("sources")
        ]
        events.sort(key=lambda item: item[0], reverse=True)
        index[record["id"]] = events
    return index


def _last_review_day(root: Path, record: Mapping[str, Any]) -> str | None:
    """A change to planned dates does not review the task's evidence."""
    changes = changes_for(record, record["body"].splitlines(keepends=True), root=root)
    dates = [
        str(change.get("updated") or "")[:10]
        for change in changes
        if change.get("field") not in PLAN_DATES and len(str(change.get("updated") or "")) >= 10
    ]
    valid = [d for d in dates if storage.iso_date(d) is not None]
    return max(valid) if valid else None


def _active_row(
    root: Path, path: Path, record: Mapping[str, Any], sources: dict[Path, Any], day: date | None, *,
    direction_events: DirectionEvents | None = None,
) -> dict[str, Any]:
    reading = current_readiness(root, record, sources=sources)
    row = _summary(record, reading)
    fields = row_fields(record, all_entries=True, with_lines=True, root=root)
    pending = pending_task(record, path.relative_to(root).as_posix(), fields=fields, root=root)
    flags = []
    if pending:
        flags.append("firstGanttReview" if pending["firstReview"] else "unreviewedGantt")
    if not reading:
        flags.append("unknownValue")
    else:
        if (reading.get("source") or {}).get("unavailable"):
            flags.append("unavailableSource")
        # An event date establishes the order of recorded events, not when an editor changed a file.
        history = None
        for event in fields["latest"]:
            if not event.get("sources") or not event.get("date") or event["date"] < reading["date"]:
                continue
            if event["date"] == reading["date"] and history is None:
                history = changes_for(record, record["body"].splitlines(keepends=True), root=root)
            if event["date"] > reading["date"] or newer_event(root, history or (), event, reading):
                flags.append("laterCitedEvent")
                row["eventDate"] = event["date"]
                row["eventLine"] = event["line"]
                break
    if not record.get("project") and not record.get("completed") and record.get("direction") and direction_events:
        dir_evs = direction_events.get(record["direction"]) or ()
        if dir_evs:
            cutoff = reading["date"] if reading else _last_review_day(root, record)
            limit_day = day.isoformat() if day else None
            fresh = next(
                (ev for ev in dir_evs
                 if (cutoff is None or ev[0] > cutoff) and (limit_day is None or ev[0] <= limit_day)),
                None,
            )
            if fresh is not None:
                flags.append("laterDirectionEvent")
                row["directionEventDate"] = fresh[0]
                row["directionEventLine"] = fresh[1]
                row["directionEventText"] = fresh[2]
                row["directionEventPath"] = fresh[3]
                brief.clip_fields(row, ("directionEventText",))
    if day and not record.get("completed"):
        forecast = storage.iso_date(record.get("forecast"))
        start = storage.iso_date(record.get("start"))
        if forecast and forecast < day:
            flags.append("pastForecast")
            row["forecast"] = forecast.isoformat()
        if reading and reading["value"] == "0" and start and (day - start).days >= 7:
            flags.append("zeroAfterWeek")
            row["start"] = start.isoformat()
    if flags:
        row["reviewFlags"] = flags
    return row


def _active_rows(planning: Planning, identifiers: Sequence[str], day: date | None) -> Iterator[dict[str, Any]]:
    wanted = set(identifiers)
    if not wanted:
        return
    selected = {record["id"]: (path, record) for path, _, record, _ in planning.read_entries("task", wanted)}
    direct_directions = {
        str(record["direction"])
        for _, record in selected.values()
        if not record.get("project") and not record.get("completed") and record.get("direction")
    }
    dir_events = _direction_event_index(planning.root, direct_directions)
    sources: dict[Path, Any] = {}
    for identifier in identifiers:
        entry = selected.get(identifier)
        if entry:
            yield _active_row(planning.root, *entry, sources, day, direction_events=dir_events)
        else:
            yield {"id": identifier, "title": None, "value": None, "missing": True, "reviewFlags": ["missingTask"]}


def plan_readiness(
    root: Path, plan_id: str, *, review_on: str | None = None, candidates: bool = False, limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы 1–100 и неотрицательное смещение.")
    day = storage.iso_date(review_on)
    if (review_on is not None or candidates) and not day:
        raise ValueError("Для даты проверки укажите --review-on ГГГГ-ММ-ДД.")
    planning = Planning(root)
    with storage.vault_lock(planning.root, write=False):
        path, _, plan, _ = planning.find("plan", plan_id)
        closed = closed_metadata(plan)
        if closed is not None:
            if review_on is not None:
                raise ValueError("Отбор на дату доступен для активного плана. Для снимка опустите --review-on.")
            frozen = frozen_rows(plan, closed)
            plan_total = total = len(frozen)
            items = []
            for task in visible_snapshot(planning.root, frozen[offset:offset + limit]):
                row = _summary(task, task.get("readiness"))
                row["snapshotLine"] = task["snapshotLine"]
                items.append(row)
        else:
            members = planning.member_ids(plan)
            plan_total = total = len(members)
            if candidates:
                matches = (row for row in _active_rows(planning, members, day) if row.get("reviewFlags"))
                page = brief.page(matches, limit, offset)
                items, total = page["items"], page["total"]
            else:
                items = list(_active_rows(planning, members[offset:offset + limit], day))
    paths: dict[str, int] = {}
    for row in items:
        source = row.get("source")
        if source:
            name = source.pop("path")
            source["pathIndex"] = paths.setdefault(name, len(paths))
    result = {"planId": plan_id, "historical": closed is not None, "planTotal": plan_total, "total": total,
              "items": items, "sourcePaths": list(paths), "nextOffset": offset + limit if offset + limit < total else None}
    if closed is not None:
        result.update(snapshotPath=path.relative_to(planning.root).as_posix(), closedAt=closed["closedAt"])
    if review_on is not None:
        result["reviewOn"] = review_on
    return result
