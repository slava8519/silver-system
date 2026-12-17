"""Read-only period event streams and unpackaged activity queries across directions."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Literal, TypedDict, overload

from ..core import brief, evidence, linked_facts, state_store, storage
from . import project_updates
from ..okr import api as okr_api
from ..planning import api as planning
from ..core.types import Record
from ..project_records.api import EventCoverage, resolve_event_source


class PeriodEventGroup(TypedDict):
    directionId: str | None
    directionTitle: str | None
    events: list[dict[str, Any]]
    desk: list[dict[str, Any]]


@overload
def validate_range(start: Any, end: Any, *, required: Literal[True] = ...) -> tuple[str, str]: ...


@overload
def validate_range(start: Any, end: Any, *, required: Literal[False]) -> tuple[str | None, str | None]: ...


def validate_range(start: Any, end: Any, *, required: bool = True) -> tuple[str | None, str | None]:
    raw_s = planning.validate_due(start)
    raw_e = planning.validate_due(end)
    s = str(raw_s) if raw_s is not None else None
    e = str(raw_e) if raw_e is not None else None
    if required and (not s or not e):
        raise ValueError("Укажите границы периода start и end в формате ГГГГ-ММ-ДД.")
    if s and e and s > e:
        raise ValueError("Дата начала периода позже даты окончания.")
    return s, e


def resolve_sources(root: Path, refs: Any, *, records: dict[Path, Any] | None = None) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    for ref in refs or ():
        try:
            item = resolve_event_source(root, ref, records=records)
            resolved.append({
                "path": item["path"],
                "line": item["line"],
                "quote": item["quote"],
                "id": item["id"],
                "href": item["href"],
                "available": True,
            })
        except (OSError, ValueError):
            resolved.append({
                "path": ref.get("path"),
                "line": ref.get("line"),
                **({} if evidence.is_original_path(ref["path"]) else {"quote": ref.get("quote")}),
                "id": ref.get("id"),
                "available": False,
            })
    return resolved


def _stream_row(
    root: Path, record: Record, direction_id: str | None, direction_title: str | None, event: dict[str, Any],
    records: dict[Path, Any],
) -> dict[str, Any]:
    sources = resolve_sources(root, event.get("sources"), records=records)
    hidden = any(not src["available"] and evidence.is_original_path(src["path"]) for src in sources)
    row = {
        "recordId": record["id"], "recordType": record["type"], "recordTitle": record["title"],
        "directionId": direction_id, "directionTitle": direction_title, "date": event["date"],
        "text": "[…]" if hidden else event["text"], "path": event["path"], "line": event["line"],
        "manual": bool(event.get("manual")), "sources": sources,
    }
    for key in ("entryId", "author", "provenance", "protected", "acceptedByOwner", "dateEvidence",
                "reportedOn", "reportedEvidence", "splitFrom", "splitKey", "archiveId"):
        if key in event and not (hidden and key in ("dateEvidence", "reportedEvidence")):
            row[key] = event[key]
    if all(src["available"] for src in sources):
        # Check the full text and stored evidence before clipping the displayed fields.
        identity = linked_facts.fact_id(root, record["type"], record["id"], event)
        if identity:
            row["factId"] = identity
    brief.clip_fields(row, ("text", "recordTitle", "directionTitle"))
    return row


def _project_facts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group only matching project entries in the filtered scope, before paging."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row.get("factId") and row["recordType"] == "project":
            groups[row["factId"]].append(row)
    representatives: dict[str, dict[str, Any]] = {}
    for identity, entries in groups.items():
        dates = {(e["date"], e.get("reportedOn")) for e in entries}
        if len(entries) < 2 or len(dates) != 1 or len({e["recordId"] for e in entries}) != len(entries):
            # Conflicting dates or duplicate project IDs cannot establish a single occurrence.
            continue
        entries.sort(key=lambda e: e["recordId"])
        shared = {"factId", "kind"}
        effects = [{key: value for key, value in e.items() if key not in shared} for e in entries]
        representatives[identity] = {**entries[0], "effects": effects}
    result = []
    for row in rows:
        first = representatives.get(row.get("factId", "")) if row["recordType"] == "project" else None
        if not first or first["recordId"] == row["recordId"]:
            result.append(first or row)
    return result


def all_stream_events(
    root: Path,
    path: Path,
    record: Record | dict[str, Any],
    *,
    start: str | None = None,
    end: str | None = None,
    unreadable: list[str] | None = None,
    coverage: EventCoverage | None = None,
    date_field: str = "event",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (desk_items, events) for one project or direction card, including matching archive parts."""
    warnings: list[str] | None = [] if coverage is not None else None
    try:
        _, entries, _ = project_updates.parse_layout(record, root=root, warnings=warnings)
    except ValueError:
        if unreadable is not None:
            unreadable.append(record["id"])
        return [], []
    rel = path.relative_to(root).as_posix()
    desk: list[dict[str, Any]] = [
        {**entry, "path": rel}
        for entry, _, _ in entries
        if entry["field"] == "desk" and entry["text"]
    ]
    events: list[dict[str, Any]] = [
        {**entry, "path": rel}
        for entry, _, _ in entries
        if entry["field"] == "event" and entry["text"]
    ]
    key = "reportedOn" if date_field == "reported" else "date"
    # Archive names describe event periods. A later message can refer to an older volume.
    dates = {} if date_field == "reported" else {"start": start, "end": end}
    events.extend(project_updates.archived_events(root, path, record, warnings=warnings, **dates))
    events = [row for row in events if not row.get("splitParts")]
    if warnings and unreadable is not None:
        unreadable.append(record["id"])
    if coverage is not None:
        coverage.collect(events, record["id"], rel, start, end)
    if start or end:
        events = [
            ev for ev in events
            if ev.get(key) and (not start or start <= ev[key]) and (not end or ev[key] <= end)
        ]
    events.sort(key=lambda ev: str(ev.get(key) or ""), reverse=True)
    return desk, events


def period_events(
    root: str | Path,
    *,
    start: str | None,
    end: str | None,
    direction: str | None = None,
    include_directions: bool = True,
    include_projects: bool = True,
    include_desk: bool = False,
    date_field: str = "event",
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """Collect confirmed events from Directions/ (+ DirectionHistory) and Projects/ (+ ProjectHistory) in [start, end]."""
    start_val, end_val = validate_range(start, end, required=True)
    if date_field not in ("event", "reported"):
        raise ValueError("Выберите дату события (event) или сообщения (reported).")
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    if not include_directions and not include_projects:
        raise ValueError("Включите хотя бы один источник: направления или проекты.")
    resolved_root = Path(root).expanduser().resolve()
    scope = (direction,) if direction else None
    with storage.vault_lock(resolved_root, write=False), state_store.read_snapshot():
        directions: dict[str, str] = {}
        cards: list[tuple[Path, Record, str | None]] = []
        for path, record in storage.iter_records(resolved_root, direction_ids=scope):
            if record["type"] == "direction":
                directions[record["id"]] = record["title"]
                if include_directions:
                    cards.append((path, record, record["id"]))
            elif record["type"] == "project" and include_projects:
                cards.append((path, record, record.get("direction")))
        if direction and direction not in directions:
            raise ValueError("Указанное направление не найдено.")

        unreadable: list[str] = []
        coverage = EventCoverage(limit, offset, date_basis=date_field)
        all_events: list[dict[str, Any]] = []
        records: dict[Path, Any] = {}
        desk_by_direction: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
        for path, record, dir_id in cards:
            desk, events = all_stream_events(resolved_root, path, record, start=start_val, end=end_val,
                                              unreadable=unreadable, coverage=coverage, date_field=date_field)
            if include_desk and record["type"] == "direction":
                for item in desk:
                    row: dict[str, Any] = {
                        "entryId": item.get("entryId"),
                        "text": item["text"],
                        "date": item.get("date"),
                        "path": item["path"],
                        "line": item["line"],
                        "manual": bool(item.get("manual")),
                        "sources": resolve_sources(resolved_root, item.get("sources")),
                    }
                    for key in ("author", "provenance", "protected", "acceptedByOwner", "dateEvidence",
                            "reportedOn", "reportedEvidence", "splitFrom", "splitKey"):
                        if key in item:
                            row[key] = item[key]
                    brief.clip_fields(row, ("text",))
                    desk_by_direction[dir_id].append(row)
            dir_title = directions.get(dir_id) if dir_id is not None else None
            all_events.extend(_stream_row(resolved_root, record, dir_id, dir_title, ev, records) for ev in events)

        dated_entries = len(all_events)
        all_events = _project_facts(all_events)
        coverage.dated = len(all_events)
        all_events.sort(
            key=lambda item: (
                item["reportedOn" if date_field == "reported" else "date"],
                item["recordType"] == "direction",
                str(item["directionTitle"] or "").casefold(),
                item["recordId"],
            ),
            reverse=True,
        )
        page = brief.page(all_events, limit, offset)

        grouped: dict[str, PeriodEventGroup] = {}
        for item in page["items"]:
            key = str(item["directionId"] or "")
            bucket = grouped.setdefault(
                key,
                {"directionId": None, "directionTitle": None, "events": [], "desk": []},
            )
            bucket["directionId"] = item["directionId"]
            bucket["directionTitle"] = item["directionTitle"]
            bucket["events"].append(item)
        if include_desk:
            for dir_id, items in desk_by_direction.items():
                if not items:
                    continue
                bucket = grouped.setdefault(
                    dir_id or "",
                    {"directionId": None, "directionTitle": None, "events": [], "desk": []},
                )
                bucket["directionId"] = dir_id
                bucket["directionTitle"] = directions.get(dir_id) if dir_id is not None else None
                bucket["desk"] = items[:10]

        groups = sorted(
            grouped.values(),
            key=lambda g: (str(g["directionTitle"] or "").casefold(), str(g["directionId"] or "")),
        )
        return {
            "start": start_val,
            "end": end_val,
            "direction": direction,
            "scope": {"directions": include_directions, "projects": include_projects, "desk": include_desk,
                      "unit": "event", "dateBasis": date_field},
            **coverage.result(len(unreadable), datedEntries=dated_entries,
                              deskTruncated=any(len(v) > 10 for v in desk_by_direction.values())),
            "offset": offset,
            **({"nextOffset": offset + len(page["items"])} if page["truncated"] else {}),
            "summary": {
                "totalEvents": page["total"],
                "directionEvents": sum(1 for e in all_events if e["recordType"] == "direction"),
                "projectEvents": sum(1 for e in all_events if e["recordType"] == "project"),
                "openDeskCount": sum(len(v) for v in desk_by_direction.values()),
            },
            "groups": groups,
            **page,
        }


def packaged_scope(root: Path, plan_id: str | None) -> dict[str, Any]:
    """Collect KR-linked task IDs, project IDs, and cited (sourceId, line) tuples for target plan(s)."""
    plan_svc = planning.Planning(root)
    kr_svc = okr_api.KeyResults(root)
    target_plan_ids: set[str] = set()
    if plan_id is not None:
        _, _, plan_rec, _ = plan_svc.find("plan", plan_id)
        target_plan_ids.add(str(plan_rec["id"]))
    else:
        for _, _, plan_rec, _ in plan_svc.entries("plan"):
            if planning.closed_metadata(plan_rec) is None:
                target_plan_ids.add(str(plan_rec["id"]))

    objectives = {g["id"]: g for g in kr_svc.iter_objectives() if g["planId"] in target_plan_ids}
    kr_task_ids: set[str] = set()
    kr_project_ids: set[str] = set()
    cited_sources: set[tuple[str, int]] = set()
    kr_count = 0
    project_cache: dict[str, dict[str, Any]] = {}
    for path, rec in storage.iter_records(root):
        if rec["type"] == "project":
            project_cache[rec["id"]] = {"id": rec["id"], "title": rec["title"], "path": path.relative_to(root).as_posix()}

    for _, _, kr_rec, _ in kr_svc.entries():
        if kr_rec.get("objective_id") not in objectives:
            continue
        kr_count += 1
        task_ids, _ = planning.membership(kr_rec["body"], root=root, record=kr_rec)
        kr_task_ids.update(task_ids)
        for ctx in okr_api.context_projects(root, kr_rec, project_cache):
            kr_project_ids.add(str(ctx["id"]))
        try:
            rows, _ = okr_api.read_ledger(kr_rec, root=root)
            for _, row in rows:
                src = row.get("source")
                if isinstance(src, dict) and src.get("id") and src.get("line"):
                    cited_sources.add((src["id"], src["line"]))
            criteria_sources: list[tuple[Any, Any]] = []
            okr_api.read_criteria(kr_rec, root=root, source_lines=criteria_sources)
            for _, src in criteria_sources:
                if isinstance(src, dict) and src.get("id") and src.get("line"):
                    cited_sources.add((src["id"], src["line"]))
        except (OSError, ValueError):
            pass

    if kr_task_ids:
        for _, _, task_rec, _ in plan_svc.read_entries("task", kr_task_ids):
            if task_rec.get("project"):
                kr_project_ids.add(str(task_rec["project"]))
            try:
                for row in okr_api.read_readings(task_rec, root=root):
                    src = row.get("source")
                    if isinstance(src, dict) and src.get("id") and src.get("line"):
                        cited_sources.add((src["id"], src["line"]))
                fields = planning.row_fields(task_rec, all_entries=True, with_lines=False, root=root)
                for ev in fields.get("latest", ()):
                    for src in ev.get("sources") or ():
                        if isinstance(src, dict) and src.get("id") and src.get("line"):
                            cited_sources.add((src["id"], src["line"]))
            except (OSError, ValueError):
                pass

    return {
        "planIds": sorted(target_plan_ids),
        "krCount": kr_count,
        "taskIds": kr_task_ids,
        "projectIds": kr_project_ids,
        "citedSources": cited_sources,
    }


def collect_unpackaged_direction_activity(
    root: Path,
    directions: dict[str, tuple[Path, Record]],
    cited_sources: set[tuple[str, int]],
    *,
    start: str | None,
    end: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    open_desk: list[dict[str, Any]] = []
    dir_event_count = 0
    for did, (path, record) in sorted(directions.items(), key=lambda pair: pair[1][1]["title"].casefold()):
        desk, events = all_stream_events(root, path, record, start=start, end=end)
        for item in desk:
            desk_row: dict[str, Any] = {
                "directionId": did,
                "directionTitle": record["title"],
                "entryId": item.get("entryId"),
                "text": item["text"],
                "date": item.get("date"),
                "path": item["path"],
                "line": item["line"],
                "manual": bool(item.get("manual")),
            }
            brief.clip_fields(desk_row, ("text", "directionTitle"))
            open_desk.append(desk_row)
        for ev in events:
            src_keys = {(s.get("id"), s.get("line")) for s in (ev.get("sources") or ()) if isinstance(s, dict)}
            if src_keys and src_keys.issubset(cited_sources):
                continue
            dir_event_count += 1
            ev_row: dict[str, Any] = {
                "kind": "direction_event",
                "directionId": did,
                "directionTitle": record["title"],
                "recordId": did,
                "recordTitle": record["title"],
                "date": ev["date"],
                "text": ev["text"],
                "path": ev["path"],
                "line": ev["line"],
                "closedFromDesk": str(ev["text"]).startswith("Закрыто со стола:"),
                "sources": resolve_sources(root, ev.get("sources")),
            }
            if ev.get("entryId"):
                ev_row["entryId"] = ev["entryId"]
            brief.clip_fields(ev_row, ("text", "directionTitle", "recordTitle"))
            items.append(ev_row)
    return items, open_desk, dir_event_count


def collect_unlinked_project_events(
    root: Path,
    projects: dict[str, tuple[Path, Record]],
    packaged_project_ids: set[str],
    dir_titles: dict[str, str],
    *,
    start: str | None,
    end: str | None,
) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    records: dict[Path, Any] = {}
    for pid, (path, record) in sorted(projects.items(), key=lambda pair: pair[1][1]["title"].casefold()):
        if pid in packaged_project_ids:
            continue
        _, events = all_stream_events(root, path, record, start=start, end=end)
        did = record.get("direction")
        dir_title = dir_titles.get(did) if did else None
        for ev in events:
            items.append({"kind": "project_event", **_stream_row(root, record, did, dir_title, ev, records)})
    facts = _project_facts(items)
    return facts, len(facts)


def collect_unlinked_tasks(
    root: Path,
    plan_svc: planning.Planning,
    projects: dict[str, tuple[Path, Record]],
    packaged_task_ids: set[str],
    dir_titles: dict[str, str],
    *,
    direction: str | None,
    start: str | None,
    end: str | None,
) -> tuple[list[dict[str, Any]], int]:
    items: list[dict[str, Any]] = []
    unlinked_tasks = 0
    project_dirs = {pid: rec.get("direction") for pid, (_, rec) in projects.items()}
    for t_path, _, t_rec, _ in plan_svc.entries("task"):
        tid = t_rec["id"]
        if tid in packaged_task_ids:
            continue
        t_proj = t_rec.get("project")
        t_dir = t_rec.get("direction") or (project_dirs.get(t_proj) if isinstance(t_proj, str) else None)
        if direction and t_dir != direction:
            continue
        completed = t_rec.get("completed")
        in_completed = bool(completed and (not start or start <= completed) and (not end or completed <= end))
        matched_date: str | None = str(completed) if in_completed and completed is not None else None
        matched_text: str | None = f"Завершена задача «{t_rec['title']}»" if in_completed else None
        if not in_completed:
            try:
                fields = planning.row_fields(t_rec, all_entries=True, with_lines=True, root=root)
                latest_in_range = [
                    ev for ev in fields.get("latest", ())
                    if ev.get("date") and (not start or start <= ev["date"]) and (not end or ev["date"] <= end)
                ]
                if latest_in_range:
                    latest_in_range.sort(key=lambda ev: str(ev["date"]), reverse=True)
                    matched_date = str(latest_in_range[0]["date"])
                    matched_text = str(latest_in_range[0]["text"])
            except ValueError:
                pass
        if matched_date is None:
            continue
        unlinked_tasks += 1
        row: dict[str, Any] = {
            "kind": "unlinked_task",
            "directionId": t_dir,
            "directionTitle": dir_titles.get(t_dir) if isinstance(t_dir, str) else None,
            "recordId": tid,
            "recordTitle": t_rec["title"],
            "projectId": t_proj,
            "date": matched_date,
            "completed": completed,
            "text": matched_text,
            "path": t_path.relative_to(root).as_posix(),
            "line": t_rec["field_lines"].get("completed", t_rec["body_start"]),
        }
        brief.clip_fields(row, ("text", "directionTitle", "recordTitle"))
        items.append(row)
    return items, unlinked_tasks


def unpackaged_activity(
    root: str | Path,
    *,
    start: str | None = None,
    end: str | None = None,
    direction: str | None = None,
    plan_id: str | None = None,
    limit: int | None = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """List direction events, unlinked project events, unlinked tasks, and open desk items outside OKR KRs."""
    start_val, end_val = validate_range(start, end, required=False)
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 100) or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    resolved_root = Path(root).expanduser().resolve()
    scope = (direction,) if direction else None
    with storage.vault_lock(resolved_root, write=False), state_store.read_snapshot():
        packaged = packaged_scope(resolved_root, plan_id)
        directions: dict[str, tuple[Path, Record]] = {}
        projects: dict[str, tuple[Path, Record]] = {}

        for path, record in storage.iter_records(resolved_root, direction_ids=scope):
            if record["type"] == "direction":
                directions[record["id"]] = (path, record)
            elif record["type"] == "project":
                projects[record["id"]] = (path, record)

        if direction and direction not in directions:
            raise ValueError("Указанное направление не найдено.")

        dir_titles = {did: rec["title"] for did, (_, rec) in directions.items()}
        dir_items, open_desk, dir_event_count = collect_unpackaged_direction_activity(
            resolved_root, directions, packaged["citedSources"], start=start_val, end=end_val
        )
        proj_items, unlinked_proj_events = collect_unlinked_project_events(
            resolved_root, projects, packaged["projectIds"], dir_titles, start=start_val, end=end_val
        )
        plan_svc = planning.Planning(resolved_root)
        task_items, unlinked_tasks = collect_unlinked_tasks(
            resolved_root,
            plan_svc,
            projects,
            packaged["taskIds"],
            dir_titles,
            direction=direction,
            start=start_val,
            end=end_val,
        )

        items = [*dir_items, *proj_items, *task_items]
        items.sort(key=lambda r: (str(r["date"] or ""), str(r["kind"]), str(r["recordTitle"] or "").casefold()), reverse=True)
        page = brief.page(items, limit, offset) if limit is not None else {"items": items, "total": len(items)}
        return {
            "start": start_val,
            "end": end_val,
            "direction": direction,
            "planId": plan_id,
            "checkedPlanIds": packaged["planIds"],
            "summary": {
                "directionEvents": dir_event_count,
                "unlinkedProjectEvents": unlinked_proj_events,
                "unlinkedTasks": unlinked_tasks,
                "openDeskCount": len(open_desk),
                "packagedKrCount": packaged["krCount"],
                "packagedProjectCount": len(packaged["projectIds"]),
                "packagedTaskCount": len(packaged["taskIds"]),
            },
            "openDesk": open_desk[:10] if limit is not None else open_desk,
            **page,
        }
