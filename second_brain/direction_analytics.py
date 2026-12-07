"""Read-only period digests, unpackaged OKR activity, and person review packets across directions."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from . import (
    brief,
    cycles,
    direction_overview,
    evidence,
    gantt_core,
    inbox_activity,
    okr, okr_core,
    okr_criteria,
    okr_links,
    okr_readiness,
    people,
    plan_core,
    plan_scope_rules,
    planning,
    project_layout,
    project_membership,
    project_updates,
    state_store,
    storage,
)
from .text_utils import normalize, word_stems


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
            item = project_updates.verify_source(root, ref, resolve=True)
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
        _, entries, _ = project_updates.parse_layout(record, root=root)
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
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    if not include_directions and not include_projects:
        raise ValueError("Включите хотя бы один источник: направления или проекты.")
    root = Path(root).expanduser().resolve()
    scope = (direction,) if direction else None
    with storage.vault_lock(root, write=False):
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
        _, _, plan_rec, _ = plan_svc.find("plan", plan_id)
        target_plan_ids.add(plan_rec["id"])
    else:
        for _, _, plan_rec, _ in plan_svc.entries("plan"):
            if cycles.closed_metadata(plan_rec) is None:
                target_plan_ids.add(plan_rec["id"])

    objectives = {g["id"]: g for g in kr_svc.iter_objectives() if g["planId"] in target_plan_ids}
    kr_task_ids = set()
    kr_project_ids = set()
    cited_sources = set()
    kr_count = 0
    project_cache = {}
    for path, rec in storage.iter_records(root):
        if rec["type"] == "project":
            project_cache[rec["id"]] = {"id": rec["id"], "title": rec["title"], "path": path.relative_to(root).as_posix()}

    for _, _, kr_rec, _ in kr_svc.entries():
        if kr_rec.get("objective_id") not in objectives:
            continue
        kr_count += 1
        task_ids, _ = plan_core.membership(kr_rec["body"], root=root, record=kr_rec)
        kr_task_ids.update(task_ids)
        for ctx in okr_links.context_projects(root, kr_rec, project_cache):
            kr_project_ids.add(ctx["id"])
        try:
            rows, _ = okr_core.read_ledger(kr_rec, root=root)
            for _, row in rows:
                src = row.get("source")
                if isinstance(src, dict) and src.get("id") and src.get("line"):
                    cited_sources.add((src["id"], src["line"]))
            criteria_sources = []
            okr_criteria.read_criteria(kr_rec, root=root, source_lines=criteria_sources)
            for _, src in criteria_sources:
                if isinstance(src, dict) and src.get("id") and src.get("line"):
                    cited_sources.add((src["id"], src["line"]))
        except (OSError, ValueError):
            pass

    if kr_task_ids:
        for _, _, task_rec, _ in plan_svc.read_entries("task", kr_task_ids):
            if task_rec.get("project"):
                kr_project_ids.add(task_rec["project"])
            try:
                for row in okr_readiness.read_readings(task_rec, root=root):
                    src = row.get("source")
                    if isinstance(src, dict) and src.get("id") and src.get("line"):
                        cited_sources.add((src["id"], src["line"]))
                fields = gantt_core.row_fields(task_rec, all_entries=True, with_lines=False, root=root)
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


def unpackaged_activity(root, *, start=None, end=None, direction=None, plan_id=None, limit=20, offset=0):
    """List direction events, unlinked project events, unlinked tasks, and open desk items outside OKR KRs."""
    start, end = _validate_range(start, end, required=False)
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    root = Path(root).expanduser().resolve()
    scope = (direction,) if direction else None
    with storage.vault_lock(root, write=False):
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
        for t_path, _, t_rec, _ in plan_svc.entries("task"):
            tid = t_rec["id"]
            if tid in packaged["taskIds"]:
                continue
            t_dir = t_rec.get("direction") or project_dirs.get(t_rec.get("project"))
            if direction and t_dir != direction:
                continue
            completed = t_rec.get("completed")
            in_completed = bool(completed and (not start or start <= completed) and (not end or completed <= end))
            matched_date = completed if in_completed else None
            matched_text = f"Завершена задача «{t_rec['title']}»" if in_completed else None
            if not in_completed:
                try:
                    fields = gantt_core.row_fields(t_rec, all_entries=True, with_lines=True, root=root)
                    latest_in_range = [
                        ev for ev in fields.get("latest", ())
                        if ev.get("date") and (not start or start <= ev["date"]) and (not end or ev["date"] <= end)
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

        items.sort(key=lambda r: (r["date"] or "", r["kind"], (r["recordTitle"] or "").casefold()), reverse=True)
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
        norm = normalize(raw or "").strip()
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
    folded = normalize(text)
    return any(pat.search(folded) for pat in patterns)


def _source_line_date(root, source_path, line_num, cache):
    if not source_path or not isinstance(line_num, int) or line_num < 1:
        return None
    lines = cache.get(source_path)
    if lines is None:
        try:
            path = storage.inside_vault(root, source_path)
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
        path = storage.inside_vault(root, f"Sources/Arrivals/{source_id}.md")
        if path.is_file():
            meta = inbox_activity.read_metadata(path)
            received = meta.get("received_at")
            if isinstance(received, str) and len(received) >= 10 and storage.iso_date(received[:10]):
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
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Укажите limit от 1 до 100.")
    root = Path(root).expanduser().resolve()

    with storage.vault_lock(root, write=False):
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
        for _, _, kr_rec, _ in kr_svc.entries():
            t_ids, _ = plan_core.membership(kr_rec["body"], root=root, record=kr_rec)
            for tid in t_ids:
                task_krs[tid].append({"id": kr_rec["id"], "title": kr_rec["title"]})

        matched_tasks = []
        for t_path, _, t_rec, _ in plan_svc.entries("task"):
            completed = t_rec.get("completed")
            if start and completed and completed < start:
                continue
            if end and completed and completed > end:
                continue
            title_or_body_hit = _mentions_person(t_rec.get("title") or "", patterns) or _mentions_person(t_rec.get("body") or "", patterns)
            source_hit = False
            event_mention_hit = False
            try:
                fields = gantt_core.row_fields(t_rec, all_entries=True, with_lines=False, root=root)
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


_GENERIC_WORK_STEMS = frozenset({
    "задач", "проект", "работ", "этап", "шаг", "план", "цел", "результат", "команд",
    "встреч", "созвон", "статус", "провер", "провест", "проведен", "сдела", "подготов", "обнов",
    "закры", "соглас", "обсуд", "решен", "вопрос", "список", "нужн", "надо", "нов",
    "текущ", "основн", "дополн", "общ", "перв", "втор", "след", "итог", "недел",
    "квартал", "месяц", "год", "ден", "срок", "дат", "оценк", "отчет", "дайджест",
    "объ", "объем", "вывод", "сравнительн", "успешн", "одн", "двух", "подтверд", "подтвержден",
    "заказчик", "сер", "сери", "полн", "час", "регулярн", "запуск", "подключен", "стенд",
    "task", "project", "work", "plan", "step", "goal", "result", "team", "meeting",
    "call", "status", "check", "update", "close", "agree", "review", "new", "next",
    "current", "main", "extra", "week", "quarter", "month", "year", "date", "report",
    "summary", "volume", "scope", "customer", "stakeholder", "series", "launch", "confirm",
})

_PROJECT_INITIATIVE_RE = re.compile(
    r"(?:^|[\s«\"(])("
    r"пилот\w*|тестирован\w*|протестир\w*|внедрен\w*|внедр\w*|миграц\w*|мигрир\w*|"
    r"переезд\w*|перевод\w*|интеграц\w*|интегрир\w*|запуск\w*|запусти\w*|"
    r"разработ\w*|прототип\w*|исследован\w*|переход\w*|переключен\w*|оформ\w*\s+проект\w*|"
    r"старт\w*\s+(?:тест\w*|пилот\w*|работ\w*|сери\w*|проект\w*)|"
    r"начал\w*\s+(?:тест\w*|пилот\w*|разраб\w*|внедр\w*)|"
    r"pilot\w*|migrat\w*|rollout\w*|launch\w*|prototyp\w*|kickoff|poc\b"
    r")",
    re.I,
)


def _topic_stems(text, *, exclude=frozenset()):
    if not text:
        return set()
    out = set()
    for stem in word_stems(text):
        is_short_code = (
            len(stem) == 2
            and stem.isascii()
            and any(c.isalpha() for c in stem)
            and any(c.isdigit() for c in stem)
        )
        if (len(stem) < 3 and not is_short_code) or stem.isdigit() or stem in _GENERIC_WORK_STEMS or stem in exclude:
            continue
        out.add(stem)
    return out


def _clean_suggested_title(text, max_len=84):
    cleaned = re.sub(r"^\d{4}-\d{2}-\d{2}\s*[—–·:-]\s*", "", (text or "").strip())
    cleaned = re.sub(r"^Закрыто со стола:\s*", "", cleaned, flags=re.I)
    cleaned = cleaned.rstrip(".!?; ")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len - 1].rstrip(" ,;:-") + "…"
    return cleaned or "Новый проект"


def work_suggestions(root, *, start=None, end=None, direction=None, plan_id=None, limit=20):
    """Detect candidates to promote into off-plan projects and unpackaged work matching existing active KRs."""
    start, end = _validate_range(start, end, required=False)
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Укажите limit от 1 до 100.")
    root = Path(root).expanduser().resolve()
    scope = (direction,) if direction else None

    with storage.vault_lock(root, write=False):
        directions = {}
        projects = {}
        for path, record in storage.iter_records(root, direction_ids=scope):
            if record["type"] == "direction":
                directions[record["id"]] = (path, record)
            elif record["type"] == "project":
                projects[record["id"]] = (path, record)
        if direction and direction not in directions:
            raise ValueError("Указанное направление не найдено.")

        plan_svc = planning.Planning(root)
        kr_svc = okr.KeyResults(root)
        project_cache = {
            pid: {"id": pid, "title": rec["title"], "path": p.relative_to(root).as_posix()}
            for pid, (p, rec) in projects.items()
        }

        # Index all tasks
        all_tasks = {}
        for t_path, _, t_rec, _ in plan_svc.entries("task"):
            all_tasks[t_rec["id"]] = (t_path, t_rec)

        # Resolve target active plans and collect closed-plan tasks
        target_plans = {}
        all_active_plans = {}
        closed_plan_task_ids = set()
        planned_project_ids_by_plan = defaultdict(set)
        all_planned_task_ids = set()
        plan_kr_task_ids = defaultdict(set)
        for p_path, _, p_rec, _ in plan_svc.entries("plan"):
            closed_meta = cycles.closed_metadata(p_rec)
            if closed_meta is not None:
                try:
                    for f_row in cycles.frozen_rows(p_rec, closed_meta):
                        if f_row.get("id"):
                            closed_plan_task_ids.add(f_row["id"])
                except storage.ConflictError:
                    pass
                continue
            all_active_plans[p_rec["id"]] = (p_path, p_rec)
        if plan_id is not None:
            p_path, _, p_rec, _ = plan_svc.find("plan", plan_id)
            if cycles.closed_metadata(p_rec) is None:
                target_plans[p_rec["id"]] = (p_path, p_rec)
        else:
            target_plans = dict(all_active_plans)

        for pid, (_, p_rec) in all_active_plans.items():
            for tid in plan_svc.member_ids(p_rec):
                all_planned_task_ids.add(tid)
                if pid in target_plans:
                    t_pair = all_tasks.get(tid)
                    if t_pair and t_pair[1].get("project"):
                        planned_project_ids_by_plan[pid].add(t_pair[1]["project"])
            if pid in target_plans:
                for inc in project_membership.included_projects(root, p_rec, project_cache):
                    planned_project_ids_by_plan[pid].add(inc["id"])

        # Direction title stems (excluded from KR distinctive stems to prevent direction-wide false hits)
        dir_title_stems = {
            did: _topic_stems(rec["title"])
            for did, (_, rec) in directions.items()
        }

        # Collect explicit scope exclusions per target plan (excluded KRs/objectives/directions/tasks/projects)
        plan_exclusions = {
            pid: {(d["kind"], d["id"]) for d in plan_scope_rules.decisions(p_rec, root=root)}
            for pid, (_, p_rec) in target_plans.items()
        }

        # Collect active objectives & KRs in target plans (and all KR tasks across active plans)
        all_objectives = {g["id"]: g for g in kr_svc.iter_objectives() if g["planId"] in all_active_plans}
        objectives = {gid: g for gid, g in all_objectives.items() if g["planId"] in target_plans}
        active_krs = []
        for _, _, kr_rec, _ in kr_svc.entries():
            any_goal = all_objectives.get(kr_rec.get("objective_id"))
            if not any_goal:
                continue
            any_plan_id = any_goal["planId"]
            task_ids, _ = plan_core.membership(kr_rec["body"], root=root, record=kr_rec)
            task_id_set = set(task_ids)
            all_planned_task_ids.update(task_id_set)
            plan_kr_task_ids[any_plan_id].update(task_id_set)
            goal = objectives.get(kr_rec.get("objective_id"))
            if not goal:
                continue
            kr_dir = goal.get("direction")
            if direction and kr_dir != direction:
                continue
            kr_plan_id = goal["planId"]
            _, p_rec = target_plans[kr_plan_id]
            excl_keys = plan_exclusions.get(kr_plan_id, frozenset())
            kr_excluded = (
                ("key_result", kr_rec["id"]) in excl_keys
                or ("objective", goal["id"]) in excl_keys
                or bool(kr_dir and ("group", "direction/" + kr_dir) in excl_keys)
            )
            ctx_proj_ids = {ctx["id"] for ctx in okr_links.context_projects(root, kr_rec, project_cache)}
            for tid in task_id_set:
                t_pair = all_tasks.get(tid)
                if t_pair and t_pair[1].get("project"):
                    ctx_proj_ids.add(t_pair[1]["project"])
            planned_project_ids_by_plan[kr_plan_id].update(ctx_proj_ids)

            cited = set()
            try:
                rows, _ = okr_core.read_ledger(kr_rec, root=root)
                for _, row in rows:
                    src = row.get("source")
                    if isinstance(src, dict) and src.get("id") and src.get("line"):
                        cited.add((src["id"], src["line"]))
                c_sources = []
                okr_criteria.read_criteria(kr_rec, root=root, source_lines=c_sources)
                for _, src in c_sources:
                    if isinstance(src, dict) and src.get("id") and src.get("line"):
                        cited.add((src["id"], src["line"]))
            except (OSError, ValueError):
                pass
            for tid in task_id_set:
                t_pair = all_tasks.get(tid)
                if not t_pair:
                    continue
                try:
                    for r_row in okr_readiness.read_readings(t_pair[1], root=root):
                        src = r_row.get("source")
                        if isinstance(src, dict) and src.get("id") and src.get("line"):
                            cited.add((src["id"], src["line"]))
                except (OSError, ValueError):
                    pass

            exclude_stems = dir_title_stems.get(kr_dir, frozenset()) | _topic_stems(goal["title"])
            kr_title_stems = _topic_stems(kr_rec["title"], exclude=exclude_stems)
            ctx_proj_stems = set()
            for cpid in ctx_proj_ids:
                cproj = projects.get(cpid)
                if cproj:
                    ctx_proj_stems |= _topic_stems(cproj[1]["title"], exclude=exclude_stems)
            kr_core_stems = kr_title_stems | ctx_proj_stems
            kr_task_stems = set()
            for tid in task_id_set:
                t_pair = all_tasks.get(tid)
                if t_pair:
                    kr_task_stems |= _topic_stems(t_pair[1]["title"], exclude=exclude_stems)
            kr_stems = kr_core_stems | kr_task_stems

            active_krs.append({
                "id": kr_rec["id"],
                "title": kr_rec["title"],
                "revision": kr_rec["revision"],
                "objectiveId": goal["id"],
                "objectiveTitle": goal["title"],
                "planId": kr_plan_id,
                "planTitle": p_rec["title"],
                "planRevision": p_rec["revision"],
                "direction": kr_dir,
                "excluded": kr_excluded,
                "taskIds": task_id_set,
                "contextProjectIds": ctx_proj_ids,
                "citedSources": cited,
                "coreStems": kr_core_stems,
                "contextStems": ctx_proj_stems,
                "taskStems": kr_task_stems,
                "stems": kr_stems,
            })

        # Existing active project title stems per direction (avoid proposing duplicates & build entity guard)
        active_proj_stems_by_dir = defaultdict(list)
        all_proj_title_stems = {}
        for pid, (_, p_rec) in projects.items():
            did = p_rec.get("direction")
            stems = _topic_stems(p_rec["title"], exclude=dir_title_stems.get(did, frozenset()))
            all_proj_title_stems[pid] = stems
            if direction_overview.is_closed_project_status(p_rec.get("status")):
                continue
            if stems:
                active_proj_stems_by_dir[did].append((pid, p_rec["title"], stems))

        # Intra-direction and plan-wide IDF: stems appearing across >=2 sibling KRs in a direction,
        # >=3 KRs across the same plan, or >=3 projects in a direction are common operational vocabulary
        # rather than KR-distinctive subjects.
        kr_df_by_dir = defaultdict(lambda: defaultdict(int))
        kr_df_by_plan = defaultdict(lambda: defaultdict(int))
        for kr in active_krs:
            did = kr["direction"]
            pid = kr["planId"]
            for s in kr["stems"]:
                kr_df_by_dir[did][s] += 1
                kr_df_by_plan[pid][s] += 1
        proj_df_by_dir = defaultdict(lambda: defaultdict(int))
        for did, rows in active_proj_stems_by_dir.items():
            for _, _, p_stems in rows:
                for s in p_stems:
                    proj_df_by_dir[did][s] += 1
        shared_dir_stems = {}
        for did in set(kr_df_by_dir) | set(proj_df_by_dir):
            shared = {s for s, cnt in kr_df_by_dir[did].items() if cnt >= 2}
            shared |= {s for s, cnt in proj_df_by_dir[did].items() if cnt >= 3}
            shared_dir_stems[did] = shared
        shared_plan_stems = {
            pid: {s for s, cnt in counts.items() if cnt >= 3}
            for pid, counts in kr_df_by_plan.items()
        }

        # Compute each KR's distinctive stems and foreign subject stems (unique subjects of sibling KRs/projects,
        # including excluded KRs so their subjects do not leak into remaining active KRs).
        for kr in active_krs:
            did = kr["direction"]
            shared = shared_dir_stems.get(did, frozenset()) | shared_plan_stems.get(kr["planId"], frozenset())
            kr["distinctiveCore"] = kr["coreStems"] - shared
            kr["distinctiveContext"] = kr["contextStems"] - shared
            kr["distinctiveAll"] = kr["stems"] - shared
            foreign = set()
            for other in active_krs:
                if other["id"] != kr["id"] and other["direction"] == did:
                    other_shared = shared_dir_stems.get(did, frozenset()) | shared_plan_stems.get(other["planId"], frozenset())
                    foreign |= (other["coreStems"] - other_shared)
            for pid, _, p_stems in active_proj_stems_by_dir.get(did, ()):
                if pid not in kr["contextProjectIds"]:
                    foreign |= (p_stems - shared)
            kr["foreignSubjects"] = foreign - kr["coreStems"]

        candidate_krs = [kr for kr in active_krs if not kr["excluded"]]

        # --- PART A: Project promotion candidates (off-plan by default) ---
        project_candidates = []
        direction_streams = {}
        for did, (d_path, d_rec) in sorted(directions.items(), key=lambda pair: pair[1][1]["title"].casefold()):
            desk, events = _all_stream_events(root, d_path, d_rec, start=start, end=end)
            # Filter out bookkeeping events (project promotion / closed desk echoes)
            live_items = []
            for item in desk:
                live_items.append({**item, "_kind": "desk"})
            for ev in events:
                txt = ev.get("text") or ""
                if txt.startswith("Выделен проект ") or txt.startswith("Закрыто со стола:"):
                    continue
                if ev.get("archiveId"):
                    continue
                live_items.append({**ev, "_kind": "event"})
            direction_streams[did] = (d_path, d_rec, live_items)

            dir_excl = dir_title_stems.get(did, frozenset())
            enriched = []
            for idx, item in enumerate(live_items):
                stems = _topic_stems(item["text"], exclude=dir_excl)
                has_cue = bool(_PROJECT_INITIATIVE_RE.search(item["text"]))
                enriched.append((idx, item, stems, has_cue))

            used_indices = set()
            # Prefer desk items and explicit initiative cues as cluster seeds
            seeds = sorted(
                enriched,
                key=lambda row: (row[1]["_kind"] != "desk", not row[3], -(len(row[2])), row[0]),
            )
            dir_rev = state_store.effective_revision(root, "direction", did, d_rec["revision"])
            for idx, seed_item, seed_stems, seed_cue in seeds:
                if idx in used_indices:
                    continue
                related = [(idx, seed_item, seed_stems, seed_cue)]
                for other_idx, other_item, other_stems, other_cue in enriched:
                    if other_idx == idx or other_idx in used_indices:
                        continue
                    shared = seed_stems & other_stems
                    if len(shared) >= 2 or (len(shared) == 1 and any(len(s) >= 5 for s in shared)):
                        related.append((other_idx, other_item, other_stems, other_cue))
                is_cluster = len(related) >= 2
                has_desk = any(r[1]["_kind"] == "desk" for r in related)
                # Require either explicit project/pilot cue OR a multi-item cluster with at least one desk item or >=2 events
                if not seed_cue and not (is_cluster and (has_desk or len(related) >= 2)):
                    continue
                cluster_stems = set().union(*(r[2] for r in related))
                # Skip if an active project in this direction already covers this exact topic
                if any(
                    len(cluster_stems & p_stems) >= 2 or (len(p_stems) == 1 and p_stems <= cluster_stems and any(len(s) >= 5 for s in p_stems))
                    for _, _, p_stems in active_proj_stems_by_dir.get(did, ())
                ):
                    continue
                for r_idx, _, _, _ in related:
                    used_indices.add(r_idx)
                entry_ids = [r[1]["entryId"] for r in related if r[1].get("entryId")]
                desk_texts = [
                    r[1]["text"] for r in related
                    if r[1]["_kind"] == "desk" and not r[1].get("entryId")
                ]
                reasons = []
                if any(r[3] for r in related):
                    reasons.append("Обнаружен старт пилота, тестирования или проектной инициативы")
                if is_cluster:
                    reasons.append(f"Связанные записи в направлении: {len(related)}")
                if has_desk:
                    reasons.append("Есть открытый пункт в разделе «На столе»")
                signal = "high" if (is_cluster or (seed_cue and (has_desk or seed_item.get("date")))) else "medium"
                evidence_rows = []
                for _, it, _, _ in related[:5]:
                    ev_row = {
                        "field": it["_kind"],
                        "entryId": it.get("entryId"),
                        "date": it.get("date"),
                        "text": it["text"],
                        "path": it["path"],
                        "line": it["line"],
                    }
                    brief.clip_fields(ev_row, ("text",))
                    evidence_rows.append(ev_row)
                cand = {
                    "kind": "direction_initiative",
                    "defaultScope": "offplan",
                    "signal": signal,
                    "directionId": did,
                    "directionTitle": d_rec["title"],
                    "directionRevision": dir_rev,
                    "suggestedTitle": _clean_suggested_title(seed_item["text"]),
                    "entryIds": entry_ids,
                    "deskTexts": desk_texts,
                    "reasons": reasons,
                    "evidence": evidence_rows,
                }
                project_candidates.append(cand)

        # Standalone off-plan tasks clustering into a project candidate
        standalone_by_dir = defaultdict(list)
        for tid, (t_path, t_rec) in all_tasks.items():
            if t_rec.get("project") or t_rec.get("completed") or tid in all_planned_task_ids or tid in closed_plan_task_ids:
                continue
            t_dir = t_rec.get("direction")
            if direction and t_dir != direction:
                continue
            if t_dir and t_dir in directions:
                standalone_by_dir[t_dir].append((tid, t_path, t_rec, _topic_stems(t_rec["title"], exclude=dir_title_stems.get(t_dir, frozenset()))))

        for did, rows in standalone_by_dir.items():
            if len(rows) < 2:
                continue
            used_t = set()
            _, d_rec = directions[did]
            for i, (tid, t_path, t_rec, stems) in enumerate(rows):
                if tid in used_t or not stems:
                    continue
                group = [(tid, t_path, t_rec, stems)]
                shared_all = set()
                for j in range(i + 1, len(rows)):
                    o_id, o_path, o_rec, o_stems = rows[j]
                    if o_id in used_t:
                        continue
                    ov = stems & o_stems
                    if len(ov) >= 2 or (len(ov) == 1 and any(len(s) >= 6 for s in ov)):
                        group.append((o_id, o_path, o_rec, o_stems))
                        shared_all.update(ov)
                if len(group) < 2:
                    continue
                for g_id, _, _, _ in group:
                    used_t.add(g_id)
                project_candidates.append({
                    "kind": "standalone_tasks",
                    "defaultScope": "offplan",
                    "signal": "high" if len(group) >= 3 else "medium",
                    "directionId": did,
                    "directionTitle": d_rec["title"],
                    "suggestedTitle": _clean_suggested_title(t_rec["title"]),
                    "taskIds": [g[0] for g in group],
                    "tasks": [
                        {"id": g[0], "title": g[2]["title"], "path": g[1].relative_to(root).as_posix(), "due": g[2].get("due")}
                        for g in group[:5]
                    ],
                    "sharedTerms": sorted(shared_all)[:6],
                    "reasons": [f"Обнаружены {len(group)} самостоятельные задачи одной темы вне планов"],
                })

        # --- PART B: Candidates to link into existing active KRs / OKR Gantt ---
        okr_candidates = []
        project_dirs = {pid: rec.get("direction") for pid, (_, rec) in projects.items()}

        def _topic_match(cand_stems, kr, *, title_stems=None, require_core=False, is_desk=False, own_proj_stems=frozenset()):
            """Evaluate universal distinctive topic overlap while blocking cross-entity false positives."""
            distinctive_ov = sorted(cand_stems & kr["distinctiveAll"])
            if not distinctive_ov:
                return None
            core_ov = cand_stems & kr["distinctiveCore"]
            if require_core and not core_ov:
                return None
            # Reject when candidate explicitly names a sibling project/KR subject and misses this KR's core subjects.
            cand_subjects = cand_stems | own_proj_stems
            foreign_hits = cand_subjects & kr["foreignSubjects"]
            if foreign_hits and not core_ov:
                return None
            if own_proj_stems and not (own_proj_stems & kr["coreStems"]) and not core_ov:
                return None
            if len(distinctive_ov) >= 2:
                return distinctive_ov, core_ov
            single = distinctive_ov[0]
            if single in kr["distinctiveCore"] and (
                len(single) >= 4 or (len(single) == 2 and single.isascii() and any(c.isdigit() for c in single))
            ):
                if is_desk:
                    d_ctx = kr["distinctiveContext"]
                    is_focused_subject = (
                        (single in d_ctx and len(d_ctx) <= 2)
                        if d_ctx
                        else len(kr["distinctiveCore"]) <= 2
                    )
                    if is_focused_subject:
                        return distinctive_ov, core_ov
                elif title_stems is None or single in title_stems:
                    return distinctive_ov, core_ov
            return None

        # 1) Unlinked tasks -> existing active (non-excluded) KR
        for tid, (t_path, t_rec) in all_tasks.items():
            if tid in closed_plan_task_ids and tid not in all_planned_task_ids:
                continue
            completed = t_rec.get("completed")
            if completed:
                if not (start and end and start <= completed <= end):
                    continue
            t_proj = t_rec.get("project")
            t_dir = t_rec.get("direction") or project_dirs.get(t_proj)
            if direction and t_dir != direction:
                continue
            t_stems = _topic_stems(t_rec["title"], exclude=dir_title_stems.get(t_dir, frozenset()))
            own_proj_stems = (all_proj_title_stems.get(t_proj, set()) - shared_dir_stems.get(t_dir, frozenset())) if t_proj else frozenset()
            best = None
            for kr in candidate_krs:
                if tid in kr["taskIds"] or tid in plan_kr_task_ids[kr["planId"]]:
                    continue
                excl_keys = plan_exclusions.get(kr["planId"], frozenset())
                if ("task", tid) in excl_keys or (t_proj and ("group", "project/" + t_proj) in excl_keys):
                    continue
                if kr["direction"] and t_dir and kr["direction"] != t_dir:
                    continue
                in_ctx_proj = bool(t_proj and t_proj in kr["contextProjectIds"])
                if in_ctx_proj:
                    overlap = sorted(t_stems & kr["stems"])
                    score = 4 + len(overlap)
                else:
                    matched = _topic_match(t_stems, kr, own_proj_stems=own_proj_stems)
                    if matched is None:
                        continue
                    overlap, core_ov = matched
                    score = len(overlap) + len(core_ov)
                if best is None or score > best[0]:
                    best = (score, in_ctx_proj, overlap, kr)
            if best is None:
                continue
            _, in_ctx_proj, overlap, kr = best
            signal = "high" if (in_ctx_proj or len(overlap) >= 2) else "medium"
            reason = (
                "Задача принадлежит проекту, связанному с этим КР"
                if in_ctx_proj
                else f"Совпадение по теме с КР ({', '.join(overlap[:4])})"
            )
            row = {
                "kind": "task",
                "suggestedAction": "link_task_to_kr",
                "signal": signal,
                "taskId": tid,
                "taskTitle": t_rec["title"],
                "taskPath": t_path.relative_to(root).as_posix(),
                "projectId": t_proj,
                "directionId": t_dir,
                "due": t_rec.get("due"),
                "krId": kr["id"],
                "krTitle": kr["title"],
                "krRevision": kr["revision"],
                "objectiveTitle": kr["objectiveTitle"],
                "planId": kr["planId"],
                "planTitle": kr["planTitle"],
                "matchReason": "context_project" if in_ctx_proj else "topic_overlap",
                "sharedTerms": overlap[:6],
                "reason": reason,
            }
            brief.clip_fields(row, ("taskTitle", "krTitle", "objectiveTitle"))
            okr_candidates.append(row)

        # 2) Off-plan projects -> existing KR / Plan
        for pid, (p_path, p_rec) in projects.items():
            if direction_overview.is_closed_project_status(p_rec.get("status")):
                continue
            p_dir = p_rec.get("direction")
            if direction and p_dir != direction:
                continue
            p_excl = dir_title_stems.get(p_dir, frozenset())
            title_stems = _topic_stems(p_rec["title"], exclude=p_excl)
            brief_text = ""
            try:
                _, p_entries, _ = project_layout.parse_layout(p_rec, root=root)
                for e, _, _ in p_entries:
                    if e["field"] == "brief" and e.get("text"):
                        brief_text = e["text"]
                        break
            except ValueError:
                pass
            p_stems = title_stems | _topic_stems(brief_text, exclude=p_excl)
            best = None
            for kr in candidate_krs:
                if pid in kr["contextProjectIds"] or pid in planned_project_ids_by_plan[kr["planId"]]:
                    continue
                if ("group", "project/" + pid) in plan_exclusions.get(kr["planId"], frozenset()):
                    continue
                if kr["direction"] and p_dir != kr["direction"]:
                    continue
                matched = _topic_match(p_stems, kr, title_stems=title_stems, require_core=True)
                if matched is None:
                    continue
                overlap, core_ov = matched
                if not (title_stems & kr["distinctiveCore"]) and len(core_ov) < 2:
                    continue
                score = len(overlap) + len(core_ov) + (1 if any(s in title_stems for s in overlap) else 0)
                if best is None or score > best[0]:
                    best = (score, overlap, kr)
            if best is None:
                continue
            _, overlap, kr = best
            row = {
                "kind": "project",
                "suggestedAction": "link_project_to_kr",
                "signal": "high" if len(overlap) >= 2 else "medium",
                "projectId": pid,
                "projectTitle": p_rec["title"],
                "projectPath": p_path.relative_to(root).as_posix(),
                "directionId": p_dir,
                "due": p_rec.get("due"),
                "krId": kr["id"],
                "krTitle": kr["title"],
                "krRevision": kr["revision"],
                "objectiveTitle": kr["objectiveTitle"],
                "planId": kr["planId"],
                "planTitle": kr["planTitle"],
                "planRevision": kr["planRevision"],
                "matchReason": "topic_overlap",
                "sharedTerms": overlap[:6],
                "reason": f"Внеплановый проект совпадает по теме с КР ({', '.join(overlap[:4])})",
            }
            brief.clip_fields(row, ("projectTitle", "krTitle", "objectiveTitle"))
            okr_candidates.append(row)

        # 3) Direction desk items & live events -> create task/initiative in existing active (non-excluded) KR
        for did, (_, d_rec, live_items) in direction_streams.items():
            dir_krs = [kr for kr in candidate_krs if kr["direction"] == did]
            if not dir_krs:
                continue
            d_excl = dir_title_stems.get(did, frozenset())
            for item in live_items:
                src_keys = {(s.get("id"), s.get("line")) for s in (item.get("sources") or ()) if isinstance(s, dict)}
                it_stems = _topic_stems(item["text"], exclude=d_excl)
                if not it_stems:
                    continue
                best = None
                is_desk = item["_kind"] == "desk"
                for kr in dir_krs:
                    if src_keys and src_keys.issubset(kr["citedSources"]):
                        continue
                    matched = _topic_match(it_stems, kr, is_desk=is_desk)
                    if matched is None:
                        continue
                    overlap, core_ov = matched
                    if not is_desk and len(overlap) < 2:
                        continue
                    score = len(overlap) + len(core_ov) + (1 if is_desk else 0)
                    if best is None or score > best[0]:
                        best = (score, overlap, kr)
                if best is None:
                    continue
                _, overlap, kr = best
                row = {
                    "kind": "direction_desk" if item["_kind"] == "desk" else "direction_event",
                    "suggestedAction": "create_task_for_kr",
                    "signal": "high" if len(overlap) >= 2 else "medium",
                    "directionId": did,
                    "directionTitle": d_rec["title"],
                    "entryId": item.get("entryId"),
                    "text": item["text"],
                    "suggestedTaskTitle": _clean_suggested_title(item["text"]),
                    "date": item.get("date"),
                    "path": item["path"],
                    "line": item["line"],
                    "krId": kr["id"],
                    "krTitle": kr["title"],
                    "krRevision": kr["revision"],
                    "objectiveTitle": kr["objectiveTitle"],
                    "planId": kr["planId"],
                    "planTitle": kr["planTitle"],
                    "matchReason": "topic_overlap",
                    "sharedTerms": overlap[:6],
                    "reason": f"Инициатива направления совпадает по теме с КР ({', '.join(overlap[:4])})",
                }
                brief.clip_fields(row, ("text", "suggestedTaskTitle", "krTitle", "objectiveTitle"))
                okr_candidates.append(row)

        project_candidates.sort(
            key=lambda c: (c["signal"] != "high", c["kind"] != "direction_initiative", (c["directionTitle"] or "").casefold(), c["suggestedTitle"].casefold())
        )
        okr_candidates.sort(
            key=lambda c: (c["signal"] != "high", c["kind"] != "task", (c["planTitle"] or "").casefold(), (c["krTitle"] or "").casefold())
        )

        return {
            "start": start,
            "end": end,
            "direction": direction,
            "planId": plan_id,
            "checkedPlanIds": sorted(target_plans),
            "summary": {
                "projectCandidatesTotal": len(project_candidates),
                "okrCandidatesTotal": len(okr_candidates),
                "checkedPlanCount": len(target_plans),
                "checkedKrCount": len(candidate_krs),
                "excludedKrCount": len(active_krs) - len(candidate_krs),
            },
            "projectCandidates": project_candidates[:limit],
            "okrCandidates": okr_candidates[:limit],
        }
