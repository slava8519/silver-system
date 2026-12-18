"""Read separate date histories from the same task revision."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any, Mapping

from ..core import originals, state_store, storage
from .plan_dates import date_event, read_history
from .planning import Planning
from .schedule import resolved_history, schedule_history
from .schedule_entries import PLAN_DATES, plan_date_entries

_FIELDS = ("due", "forecast", "completed")
_LIMITS = ("Current card. recordedAt dates an edit, evidenceAt a verified original's receipt. "
           "Neither dates owner confirmation or proves past knowledge.")


def date_entries(
    root: Path, record: Mapping[str, Any], relative: str, field: str | None,
) -> list[dict[str, Any]]:
    """Read one date journal, leaving evidence resolution to the requested page."""
    if field == "due":
        return read_history(record, relative, root=root)
    if field is not None and field in PLAN_DATES:
        return [{"path": relative, **{k: v for k, v in entry.items() if k != "requestHash"}}
                for entry in plan_date_entries(root, record, field)]
    events = schedule_history(record, relative, root=root)
    return [event for event in events if field is None or event["field"] == field]


def _original_id(ref: Mapping[str, Any]) -> str | None:
    identifier = ref.get("id")
    if not identifier or ref.get("unavailable"):
        return None
    if isinstance(identifier, str) and ref["path"] in (f"Sources/Originals/{identifier}.md",
                                                       f"Sources/Originals/{identifier}.txt"):
        return identifier
    return None


def _timed_event(
    root: Path | None, entry: Mapping[str, Any], state_path: str, cutoff: datetime | None,
) -> dict[str, Any]:
    event = date_event(entry, state_path)
    recorded = originals.timestamp(event.get("updated"))
    event["recordedAt"] = recorded.isoformat() if recorded else None
    if event["field"] == "completed":
        event["eventDate"] = event["after"]
    if cutoff:
        event["recordedByCutoff"] = recorded <= cutoff if recorded else None
    if "sources" in event:
        refs = []
        for source in event["sources"]:
            digest = _original_id(source)
            received = originals.arrival_time(root, digest) if root and digest else None
            ref = {**source, "evidenceAt": received.isoformat() if received else None}
            if cutoff:
                ref["receivedByCutoff"] = received <= cutoff if received else None
            refs.append(ref)
        event["sources"] = refs
    return event


def dated_change(root: Path, entry: Mapping[str, Any], state_path: str) -> dict[str, Any]:
    """Keep the original fields of a task preview and identify the different timestamps."""
    return _timed_event(root, entry, state_path, None)


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _page(
    header: dict[str, Any], record: Mapping[str, Any], totals: dict[str, int],
    offsets: dict[str, int], items: dict[str, list[dict[str, Any]]], budget_limited: bool,
) -> dict[str, Any]:
    histories = {}
    next_offsets = {}
    more = False
    for field in _FIELDS:
        rows = items[field]
        end = offsets[field] + len(rows)
        page = {"current": record.get(field), "offset": offsets[field], "items": rows,
                "pageSize": len(rows), "total": totals[field], "truncated": end < totals[field]}
        if field in record["field_lines"]:
            page["currentLine"] = record["field_lines"][field]
        if end < totals[field]:
            page["nextOffset"] = end
            more = True
        histories[field] = page
        next_offsets[field] = end
    result = {**header, "histories": histories, "truncated": more}
    if more:
        result["nextOffsets"] = next_offsets
    if budget_limited:
        result["budgetTruncated"] = True
    return result


def _read_pages(
    root: Path, record: Mapping[str, Any], relative: str, offsets: dict[str, int], limit: int,
    cutoff: datetime | None, max_bytes: int,
) -> dict[str, Any]:
    state = state_store.relative_path(root, "task", record["id"])
    header = {"id": record["id"], "path": relative, "taskRevision": record["revision"],
              "field": "all", "limits": _LIMITS}
    if cutoff:
        header["asOf"] = cutoff.isoformat()
    streams = {"due": read_history(record, relative, root=root), "forecast": [], "completed": []}
    for change in schedule_history(record, relative, root=root):
        streams[change["field"]].append(change)
    totals = {field: len(rows) for field, rows in streams.items()}
    for field, changes in streams.items():
        end = max(0, totals[field] - offsets[field])
        streams[field] = changes[max(0, end - limit):end][::-1]

    # Reserve room using saved references before opening any cited documents.
    # A renamed card can still grow, so check the resolved payload once more.
    selected: dict[str, list[dict[str, Any]]] = {field: [] for field in _FIELDS}
    blocked: set[str] = set()
    reserve = 0
    smallest: int | None = None
    for position in range(max(map(len, streams.values()))):
        for field in _FIELDS:
            if field in blocked or position >= len(streams[field]):
                continue
            row = streams[field][position]
            event = _timed_event(None, row, state, cutoff)
            event.pop("updated", None)
            # Null to quoted ISO instant including microseconds, plus null to false.
            extra = 31 * sum(_original_id(s) is not None for s in row.get("sources", []))
            selected[field].append(event)
            limited = any(len(selected[f]) < len(streams[f]) for f in _FIELDS)
            needed = _size(_page(header, record, totals, offsets, selected, limited)) + reserve + extra
            if needed > max_bytes:
                selected[field].pop()
                blocked.add(field)
                smallest = min(smallest or needed, needed)
            else:
                reserve += extra
    if blocked and not any(selected.values()):
        raise ValueError(f"One complete date change requires max_chars >= {smallest} UTF-8 bytes.")

    for field in ("forecast", "completed"):
        rows = streams[field][:len(selected[field])]
        selected[field] = []
        for entry in resolved_history(root, rows):
            event = _timed_event(root, entry, state, cutoff)
            event.pop("updated", None)
            selected[field].append(event)
    result = _page(header, record, totals, offsets, selected, bool(blocked))
    size = _size(result)
    if size > max_bytes:
        raise ValueError(f"Resolved dates require max_chars >= {size} UTF-8 bytes. Reduce limit or raise max_chars.")
    return result


def task_date_history(
    root: Path, task_id: str, *, limit: int = 10, offset: int = 0, history_offsets: Mapping[str, int] | None = None,
    as_of: str | None = None, max_bytes: int = 8800,
) -> dict[str, Any]:
    """Page each field newest first. An optional cutoff labels edits and evidence without filtering."""
    cutoff = originals.parse_cutoff(as_of)
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    if type(max_bytes) is not int or not 1000 <= max_bytes <= 40000:
        raise ValueError("Expected max_chars between 1000 and 40000 UTF-8 bytes.")
    offsets = {field: offset for field in _FIELDS}
    if history_offsets is not None:
        if offset or not isinstance(history_offsets, Mapping) or any(
            key not in offsets or type(value) is not int or value < 0 for key, value in history_offsets.items()
        ):
            raise ValueError("Use history_offsets instead of offset, with nonnegative due, forecast or completed offsets.")
        offsets.update(history_offsets)
    planning = Planning(root)
    with storage.vault_lock(planning.root, write=False):
        path, _, record, _ = planning.find("task", task_id)
        return _read_pages(planning.root, record, path.relative_to(planning.root).as_posix(), offsets,
                           limit, cutoff, max_bytes)
