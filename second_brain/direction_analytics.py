"""Read-only period digests, unpackaged OKR activity, and person review packets across directions."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from . import (
    brief,
    cycles,
    evidence,
    gantt_core,
    inbox_activity,
    okr,
    okr_criteria,
    okr_links,
    okr_progress,
    people,
    plan_core,
    planning,
    project_updates,
    storage,
)
from .text_utils import _normalize


def _validate_range(start, end, *, required=True):
    s = plan_core.validate_due(start)
    e = plan_core.validate_due(end)
    if required and (not s or not e):
        raise ValueError("Укажите границы периода start и end в формате ГГГГ-ММ-ДД.")
    if s and e and s > e:
        raise ValueError("Дата начала периода позже даты окончания.")
    return s, e


def _resolve_sources(root, refs):
    resolved = []
    for ref in refs or ():
        try:
            item = project_updates._source(root, ref, resolve=True)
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
                "quote": ref.get("quote"),
                "id": ref.get("id"),
                "available": False,
            })
    return resolved


def _all_stream_events(root, path, record, *, start=None, end=None):
    """Return (desk_items, events) for one project or direction card, including matching archive parts."""
    try:
        _, entries, _ = project_updates._layout(record, root=root)
    except ValueError:
        return [], []
    rel = path.relative_to(root).as_posix()
    desk = [{**entry, "path": rel} for entry, _, _ in entries if entry["field"] == "desk" and entry["text"]]
    events = [{**entry, "path": rel} for entry, _, _ in entries if entry["field"] == "event" and entry["text"]]
    events.extend(project_updates.archived_events(root, path, record, start=start, end=end))
    if start or end:
        events = [
            ev for ev in events
            if ev.get("date") and (not start or start <= ev["date"]) and (not end or ev["date"] <= end)
        ]
    events.sort(key=lambda ev: ev.get("date") or "", reverse=True)
    return desk, events


def period_events(
    root,
    *,
    start,
    end,
    direction=None,
    include_directions=True,
    include_projects=True,
    include_desk=False,
    limit=20,
    offset=0,
):
    """Collect confirmed events from Directions/ (+ DirectionHistory) and Projects/ (+ ProjectHistory) in [start, end]."""
    start, end = _validate_range(start, end, required=True)
    if type(limit) is not int or not 1 <= limit <= 20 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 20 и неотрицательное смещение.")
    if not include_directions and not include_projects:
        raise ValueError("Включите хотя бы один источник: направления или проекты.")
    root = Path(root).expanduser().resolve()
    scope = (direction,) if direction else None
    with storage._vault_lock(root, write=False):
        directions = {}
        cards = []
        for path, record in storage.iter_records(root, direction_ids=scope):
            if record["type"] == "direction":
                directions[record["id"]] = record["title"]
                if include_directions:
                    cards.append((path, record, record["id"]))
            elif record["type"] == "project" and include_projects:
                cards.append((path, record, record.get("direction")))
        if direction and direction not in directions:
            raise ValueError("Указанное направление не найдено.")

        all_events = []
        desk_by_direction = defaultdict(list)
        for path, record, dir_id in cards:
            desk, events = _all_stream_events(root, path, record, start=start, end=end)
            if include_desk and record["type"] == "direction":
                for item in desk:
                    row = {
                        "entryId": item.get("entryId"),
                        "text": item["text"],
                        "date": item.get("date"),
                        "path": item["path"],
                        "line": item["line"],
                        "manual": bool(item.get("manual")),
                        "sources": _resolve_sources(root, item.get("sources")),
                    }
                    brief.clip_fields(row, ("text",))
                    desk_by_direction[dir_id].append(row)
            for ev in events:
                row = {
                    "recordId": record["id"],
                    "recordType": record["type"],
                    "recordTitle": record["title"],
                    "directionId": dir_id,
                    "directionTitle": directions.get(dir_id),
                    "date": ev["date"],
                    "text": ev["text"],
                    "path": ev["path"],
                    "line": ev["line"],
                    "manual": bool(ev.get("manual")),
                    "sources": _resolve_sources(root, ev.get("sources")),
                }
                if ev.get("entryId"):
                    row["entryId"] = ev["entryId"]
                if ev.get("archiveId"):
                    row["archiveId"] = ev["archiveId"]
                brief.clip_fields(row, ("text", "recordTitle", "directionTitle"))
                all_events.append(row)

        all_events.sort(
            key=lambda item: (
                item["date"],
                item["recordType"] == "direction",
                (item["directionTitle"] or "").casefold(),
            ),
            reverse=True,
        )
        page = brief.page(all_events, limit, offset)

        grouped = defaultdict(lambda: {"directionId": None, "directionTitle": None, "events": [], "desk": []})
        for item in page["items"]:
            key = item["directionId"] or ""
            bucket = grouped[key]
            bucket["directionId"] = item["directionId"]
            bucket["directionTitle"] = item["directionTitle"]
            bucket["events"].append(item)
        if include_desk:
            for dir_id, items in desk_by_direction.items():
                if not items:
                    continue
                bucket = grouped[dir_id or ""]
                bucket["directionId"] = dir_id
                bucket["directionTitle"] = directions.get(dir_id)
                bucket["desk"] = items[:10]

        groups = sorted(
            grouped.values(),
            key=lambda g: ((g["directionTitle"] or "").casefold(), g["directionId"] or ""),
        )
        return {
            "start": start,
            "end": end,
            "direction": direction,
            "summary": {
                "totalEvents": page["total"],
                "directionEvents": sum(1 for e in all_events if e["recordType"] == "direction"),
                "projectEvents": sum(1 for e in all_events if e["recordType"] == "project"),
                "openDeskCount": sum(len(v) for v in desk_by_direction.values()),
            },
            "groups": groups,
            **page,
        }


def _packaged_scope(root, plan_id):
    """Collect KR-linked task IDs, project IDs, and cited (sourceId, line) tuples for target plan(s)."""
    plan_svc = planning.Planning(root)
    kr_svc = okr.KeyResults(root)
    target_plan_ids = set()
    if plan_id is not None:
        _, _, plan_rec, _ = plan_svc._find("plan", plan_id)
        target_plan_ids.add(plan_rec["id"])
    else:
        for _, _, plan_rec, _ in plan_svc._entries("plan"):
            if cycles.closed_metadata(plan_rec) is None:
                target_plan_ids.add(plan_rec["id"])

    objectives = {g["id"]: g for g in kr_svc._objectives() if g["planId"] in target_plan_ids}
    kr_task_ids = set()
    kr_project_ids = set()
    cited_sources = set()
    kr_count = 0
    project_cache = {}
    for path, rec in storage.iter_records(root):
        if rec["type"] == "project":
            project_cache[rec["id"]] = {"id": rec["id"], "title": rec["title"], "path": path.relative_to(root).as_posix()}

    for _, _, kr_rec, _ in kr_svc._entries():
        if kr_rec.get("objective_id") not in objectives:
            continue
        kr_count += 1
        task_ids, _ = planning._membership(kr_rec["body"])
        kr_task_ids.update(task_ids)
        for ctx in okr_links.context_projects(root, kr_rec, project_cache):
            kr_project_ids.add(ctx["id"])
        try:
            rows, _ = okr._ledger(kr_rec, root=root)
            for _, row in rows:
                src = row.get("source")
                if isinstance(src, dict) and src.get("id") and src.get("line"):
                    cited_sources.add((src["id"], src["line"]))
            criteria_sources = []
            okr_criteria._read(kr_rec, root=root, source_lines=criteria_sources)
            for _, src in criteria_sources:
                if isinstance(src, dict) and src.get("id") and src.get("line"):
                    cited_sources.add((src["id"], src["line"]))
        except (OSError, ValueError):
            pass

    if kr_task_ids:
        for _, _, task_rec, _ in plan_svc._read_entries("task", kr_task_ids):
            if task_rec.get("project"):
                kr_project_ids.add(task_rec["project"])
            try:
                for row in okr_progress._readings(task_rec, root=root):
                    src = row.get("source")
                    if isinstance(src, dict) and src.get("id") and src.get("line"):
                        cited_sources.add((src["id"], src["line"]))
                fields = gantt_core._row_fields(task_rec, all_entries=True, with_lines=False, root=root)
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


def unpackaged_activity(root, *, start, end, direction=None, plan_id=None, limit=20, offset=0):
    """List direction events, unlinked project events, unlinked tasks, and open desk items outside OKR KRs."""
    start, end = _validate_range(start, end, required=True)
    if type(limit) is not int or not 1 <= limit <= 20 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 20 и неотрицательное смещение.")
    root = Path(root).expanduser().resolve()
    scope = (direction,) if direction else None
    with storage._vault_lock(root, write=False):
        packaged = _packaged_scope(root, plan_id)
        directions = {}
        projects = {}
        items = []
        open_desk = []

        for path, record in storage.iter_records(root, direction_ids=scope):
            if record["type"] == "direction":
                directions[record["id"]] = (path, record)
            elif record["type"] == "project":
                projects[record["id"]] = (path, record)

        if direction and direction not in directions:
            raise ValueError("Указанное направление не найдено.")

        dir_titles = {did: rec["title"] for did, (_, rec) in directions.items()}

        # 1. Direction events & live desk items
        dir_event_count = 0
        for did, (path, record) in sorted(directions.items(), key=lambda pair: pair[1][1]["title"].casefold()):
            desk, events = _all_stream_events(root, path, record, start=start, end=end)
            for item in desk:
                row = {
                    "directionId": did,
                    "directionTitle": record["title"],
                    "entryId": item.get("entryId"),
                    "text": item["text"],
                    "date": item.get("date"),
                    "path": item["path"],
                    "line": item["line"],
                    "manual": bool(item.get("manual")),
                }
                brief.clip_fields(row, ("text", "directionTitle"))
                open_desk.append(row)
            for ev in events:
                src_keys = {(s.get("id"), s.get("line")) for s in (ev.get("sources") or ()) if isinstance(s, dict)}
                if src_keys and src_keys.issubset(packaged["citedSources"]):
                    continue
                dir_event_count += 1
                row = {
                    "kind": "direction_event",
                    "directionId": did,
                    "directionTitle": record["title"],
                    "recordId": did,
                    "recordTitle": record["title"],
                    "date": ev["date"],
                    "text": ev["text"],
                    "path": ev["path"],
                    "line": ev["line"],
                    "closedFromDesk": ev["text"].startswith("Закрыто со стола:"),
                    "sources": _resolve_sources(root, ev.get("sources")),
                }
                if ev.get("entryId"):
                    row["entryId"] = ev["entryId"]
                brief.clip_fields(row, ("text", "directionTitle", "recordTitle"))
                items.append(row)

        # 2. Events from projects NOT linked to any KR in the target plan(s)
        unlinked_proj_events = 0
        for pid, (path, record) in sorted(projects.items(), key=lambda pair: pair[1][1]["title"].casefold()):
            if pid in packaged["projectIds"]:
                continue
            _, events = _all_stream_events(root, path, record, start=start, end=end)
            did = record.get("direction")
            for ev in events:
                unlinked_proj_events += 1
                row = {
                    "kind": "project_event",
                    "directionId": did,
                    "directionTitle": dir_titles.get(did),
                    "recordId": pid,
                    "recordTitle": record["title"],
                    "date": ev["date"],
                    "text": ev["text"],
                    "path": ev["path"],
                    "line": ev["line"],
                    "sources": _resolve_sources(root, ev.get("sources")),
                }
                if ev.get("entryId"):
                    row["entryId"] = ev["entryId"]
                brief.clip_fields(row, ("text", "directionTitle", "recordTitle"))
                items.append(row)

        # 3. Tasks in scope NOT linked to any KR that completed or had dated events in [start, end]
        unlinked_tasks = 0
        plan_svc = planning.Planning(root)
        project_dirs = {pid: rec.get("direction") for pid, (_, rec) in projects.items()}
        for t_path, _, t_rec, _ in plan_svc._entries("task"):
            tid = t_rec["id"]
            if tid in packaged["taskIds"]:
                continue
            t_dir = t_rec.get("direction") or project_dirs.get(t_rec.get("project"))
            if direction and t_dir != direction:
                continue
            completed = t_rec.get("completed")
            in_completed = bool(completed and start <= completed <= end)
            matched_date = completed if in_completed else None
            matched_text = f"Завершена задача «{t_rec['title']}»" if in_completed else None
            if not in_completed:
                try:
                    fields = gantt_core._row_fields(t_rec, all_entries=True, with_lines=True, root=root)
                    latest_in_range = [
                        ev for ev in fields.get("latest", ())
                        if ev.get("date") and start <= ev["date"] <= end
                    ]
                    if latest_in_range:
                        latest_in_range.sort(key=lambda ev: ev["date"], reverse=True)
                        matched_date = latest_in_range[0]["date"]
                        matched_text = latest_in_range[0]["text"]
                except ValueError:
                    pass
            if matched_date is None:
                continue
            unlinked_tasks += 1
            row = {
                "kind": "unlinked_task",
                "directionId": t_dir,
                "directionTitle": dir_titles.get(t_dir),
                "recordId": tid,
                "recordTitle": t_rec["title"],
                "projectId": t_rec.get("project"),
                "date": matched_date,
                "completed": completed,
                "text": matched_text,
                "path": t_path.relative_to(root).as_posix(),
                "line": t_rec["field_lines"].get("completed", t_rec["body_start"]),
            }
            brief.clip_fields(row, ("text", "directionTitle", "recordTitle"))
            items.append(row)

        items.sort(key=lambda r: (r["date"], r["kind"], (r["recordTitle"] or "").casefold()), reverse=True)
        page = brief.page(items, limit, offset)
        return {
            "start": start,
            "end": end,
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
            "openDesk": open_desk[:10],
            **page,
        }


def _name_patterns(name, aliases):
    tokens = []
    for raw in [name, *(aliases or ())]:
        norm = _normalize(raw or "").strip()
        if len(norm) >= 3:
            tokens.append(norm)
        parts = [p for p in norm.split() if len(p) >= 4]
        if len(parts) >= 2:
            # Also match surname or first+last combinations cleanly without matching short generic words.
            tokens.append(parts[0])
            tokens.append(parts[-1])
    unique = sorted(set(tokens), key=len, reverse=True)
    return [re.compile(r"(?<!\w)" + re.escape(tok) + r"(?!\w)") for tok in unique]


def _mentions_person(text, patterns):
    if not text or not patterns:
        return False
    folded = _normalize(text)
    return any(pat.search(folded) for pat in patterns)


def _source_line_date(root, source_path, line_num, cache):
    if not source_path or not isinstance(line_num, int) or line_num < 1:
        return None
    lines = cache.get(source_path)
    if lines is None:
        try:
            path = storage._inside(root, source_path)
            lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        except (OSError, ValueError):
            lines = []
        cache[source_path] = lines
    if line_num <= len(lines):
        spans = sorted(evidence.date_spans(lines[line_num - 1]).values())
        if spans:
            return spans[-1]
    return None


def _arrival_date(root, source_id, cache):
    if not source_id:
        return None
    if source_id in cache:
        return cache[source_id]
    result = None
    try:
        path = storage._inside(root, f"Sources/Arrivals/{source_id}.md")
        if path.is_file():
            meta = inbox_activity._metadata(path)
            received = meta.get("received_at")
            if isinstance(received, str) and len(received) >= 10 and storage._iso_date(received[:10]):
                result = received[:10]
    except (OSError, ValueError):
        pass
    cache[source_id] = result
    return result


def person_review_packet(root, person_id, *, start=None, end=None, personal=False, limit=20):
    """Assemble a sourced review packet for one person: People facts, projects/tasks, and direction impact events."""
    start, end = _validate_range(start, end, required=False)
    if type(personal) is not bool:
        raise ValueError("Параметр personal должен быть логическим значением.")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Укажите limit от 1 до 50.")
    root = Path(root).expanduser().resolve()

    with storage._vault_lock(root, write=False):
        detail = people.People(root).detail(person_id, personal=personal)
        patterns = _name_patterns(detail["name"], detail.get("aliases"))
        arrival_cache = {}
        source_line_cache = {}

        dated_facts = []
        undated_facts = []
        fact_source_ids = set()
        fact_directions = set()

        for fact in detail["facts"]:
            quote_dates = sorted(
                evidence.date_spans(f"{fact.get('quote') or ''} {fact.get('text') or ''}").values()
            )
            fact_date = quote_dates[-1] if quote_dates else None
            date_basis = "quote" if fact_date else None
            if fact_date is None:
                line_date = _source_line_date(root, fact.get("sourcePath"), fact.get("line"), source_line_cache)
                if line_date:
                    fact_date = line_date
                    date_basis = "quote"
            if fact_date is None:
                arr = _arrival_date(root, fact.get("sourceId"), arrival_cache)
                if arr:
                    fact_date = arr
                    date_basis = "arrival"
            entry = {
                "id": fact["id"],
                "kind": fact["kind"],
                "visibility": fact["visibility"],
                "direction": fact["direction"],
                "text": fact["text"],
                "date": fact_date,
                "dateBasis": date_basis,
                "cardLine": fact["cardLine"],
                "sourceId": fact["sourceId"],
                "sourcePath": fact["sourcePath"],
                "line": fact["line"],
            }
            brief.clip_fields(entry, ("text",))
            if fact_date is None:
                undated_facts.append(entry)
                fact_source_ids.add(fact["sourceId"])
                fact_directions.add(fact["direction"])
            elif (not start or start <= fact_date) and (not end or fact_date <= end):
                dated_facts.append(entry)
                fact_source_ids.add(fact["sourceId"])
                fact_directions.add(fact["direction"])

        dated_facts.sort(key=lambda f: f["date"] or "", reverse=True)

        # Gather directions and projects
        directions = {}
        matched_projects = []
        for path, record in storage.iter_records(root):
            if record["type"] == "direction":
                directions[record["id"]] = (path, record)
            elif record["type"] == "project":
                owner = record.get("owner") or ""
                owner_hit = owner == person_id or _mentions_person(owner, patterns)
                _, events = _all_stream_events(root, path, record, start=start, end=end)
                matched_evs = [
                    ev for ev in events
                    if owner_hit
                    or _mentions_person(ev["text"], patterns)
                    or any(s.get("id") in fact_source_ids for s in (ev.get("sources") or ()) if isinstance(s, dict))
                ]
                if owner_hit or matched_evs:
                    row = {
                        "id": record["id"],
                        "title": record["title"],
                        "path": path.relative_to(root).as_posix(),
                        "direction": record.get("direction"),
                        "status": record.get("status"),
                        "due": record.get("due"),
                        "owner": owner or None,
                        "matchedEvents": [
                            {"date": ev["date"], "text": ev["text"], "path": ev["path"], "line": ev["line"]}
                            for ev in matched_evs[:5]
                        ],
                    }
                    brief.clip_fields(row, ("title",))
                    for ev in row["matchedEvents"]:
                        brief.clip_fields(ev, ("text",))
                    matched_projects.append(row)

        # Gather tasks & KR associations
        plan_svc = planning.Planning(root)
        kr_svc = okr.KeyResults(root)
        task_krs = defaultdict(list)
        for _, _, kr_rec, _ in kr_svc._entries():
            t_ids, _ = planning._membership(kr_rec["body"])
            for tid in t_ids:
                task_krs[tid].append({"id": kr_rec["id"], "title": kr_rec["title"]})

        matched_tasks = []
        for t_path, _, t_rec, _ in plan_svc._entries("task"):
            completed = t_rec.get("completed")
            if start and completed and completed < start:
                continue
            if end and completed and completed > end:
                continue
            title_or_body_hit = _mentions_person(t_rec.get("title") or "", patterns) or _mentions_person(t_rec.get("body") or "", patterns)
            source_hit = False
            event_mention_hit = False
            try:
                fields = gantt_core._row_fields(t_rec, all_entries=True, with_lines=False, root=root)
                for ev in fields.get("latest", ()):
                    if any(s.get("id") in fact_source_ids for s in (ev.get("sources") or ()) if isinstance(s, dict)):
                        source_hit = True
                        break
                    if not title_or_body_hit and _mentions_person(ev.get("text") or "", patterns):
                        event_mention_hit = True
            except ValueError:
                pass
            if not (title_or_body_hit or source_hit or event_mention_hit):
                continue
            row = {
                "id": t_rec["id"],
                "title": t_rec["title"],
                "path": t_path.relative_to(root).as_posix(),
                "direction": t_rec.get("direction"),
                "project": t_rec.get("project"),
                "status": t_rec.get("status"),
                "due": t_rec.get("due"),
                "completed": completed,
                "keyResults": task_krs.get(t_rec["id"], [])[:5],
            }
            brief.clip_fields(row, ("title",))
            matched_tasks.append(row)
        matched_tasks.sort(key=lambda t: (t.get("completed") or "", t.get("due") or "", t["title"].casefold()), reverse=True)

        # Gather direction impact events from Directions/ + Archive/DirectionHistory/
        direction_events = []
        scan_directions = (
            [(did, directions[did]) for did in fact_directions if did in directions]
            if fact_directions
            else list(directions.items())
        )
        # Also scan other directions if the person is directly mentioned in them!
        for did, pair in directions.items():
            if fact_directions and did not in fact_directions:
                scan_directions.append((did, pair))

        seen_dir_events = set()
        for did, (d_path, d_rec) in scan_directions:
            _, events = _all_stream_events(root, d_path, d_rec, start=start, end=end)
            for ev in events:
                by_source = any(
                    s.get("id") in fact_source_ids
                    for s in (ev.get("sources") or ())
                    if isinstance(s, dict)
                )
                by_mention = _mentions_person(ev["text"], patterns)
                if not (by_source or by_mention):
                    continue
                dedup = (did, ev.get("date"), ev["text"], ev["path"], ev["line"])
                if dedup in seen_dir_events:
                    continue
                seen_dir_events.add(dedup)
                row = {
                    "directionId": did,
                    "directionTitle": d_rec["title"],
                    "date": ev.get("date"),
                    "text": ev["text"],
                    "path": ev["path"],
                    "line": ev["line"],
                    "matchKind": "source_id" if by_source else "mention",
                    "sources": _resolve_sources(root, ev.get("sources")),
                }
                if ev.get("archiveId"):
                    row["archiveId"] = ev["archiveId"]
                brief.clip_fields(row, ("text", "directionTitle"))
                direction_events.append(row)

        direction_events.sort(key=lambda e: (e.get("date") or "", e["matchKind"] == "source_id"), reverse=True)

        return {
            "person": {
                "id": detail["id"],
                "name": detail["name"],
                "aliases": detail["aliases"],
                "path": detail["path"],
            },
            "period": {"start": start, "end": end},
            "personalIncluded": personal,
            "summary": {
                "factsTotal": len(dated_facts),
                "undatedFactsTotal": len(undated_facts),
                "projectsTotal": len(matched_projects),
                "tasksTotal": len(matched_tasks),
                "directionEventsTotal": len(direction_events),
            },
            "facts": dated_facts[:limit],
            "undatedFacts": undated_facts[:limit],
            "projects": matched_projects[:limit],
            "tasks": matched_tasks[:limit],
            "directionEvents": direction_events[:limit],
        }
