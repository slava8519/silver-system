"""Sourced person review packets across People facts, projects, tasks, and direction events."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
from typing import Any, Sequence

from ..core import brief, evidence, storage
from ..inbox import api as inbox_activity
from ..okr import api as okr
from ..people import api as people
from ..planning import api as planning
from .direction_activity import all_stream_events, resolve_sources, validate_range
from ..core.text_utils import normalize
from ..core.types import Record


def name_patterns(name: str, aliases: Sequence[str] | None) -> list[re.Pattern[str]]:
    tokens: list[str] = []
    for raw in [name, *(aliases or ())]:
        norm = normalize(raw or "").strip()
        if len(norm) >= 3:
            tokens.append(norm)
        parts = [p for p in norm.split() if len(p) >= 4]
        if len(parts) >= 2:
            tokens.append(parts[0])
            tokens.append(parts[-1])
    unique = sorted(set(tokens), key=len, reverse=True)
    return [re.compile(r"(?<!\w)" + re.escape(tok) + r"(?!\w)") for tok in unique]


def mentions_person(text: str, patterns: Sequence[re.Pattern[str]]) -> bool:
    if not text or not patterns:
        return False
    folded = normalize(text)
    return any(pat.search(folded) for pat in patterns)


def source_line_date(
    root: Path,
    source_path: str | None,
    line_num: int | None,
    cache: dict[str, list[str]],
) -> str | None:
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
        spans = sorted(str(d) for d in evidence.date_spans(lines[line_num - 1]).values())
        if spans:
            return spans[-1]
    return None


def arrival_date(root: Path, source_id: str | None, cache: dict[str, str | None]) -> str | None:
    if not source_id:
        return None
    if source_id in cache:
        return cache[source_id]
    result: str | None = None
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


def collect_person_facts(
    root: Path,
    detail: dict[str, Any],
    *,
    start: str | None,
    end: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str | None], set[str | None]]:
    arrival_cache: dict[str, str | None] = {}
    source_line_cache: dict[str, list[str]] = {}
    dated_facts: list[dict[str, Any]] = []
    undated_facts: list[dict[str, Any]] = []
    fact_source_ids: set[str | None] = set()
    fact_directions: set[str | None] = set()

    for fact in detail["facts"]:
        quote_dates = sorted(
            str(d)
            for d in evidence.date_spans(f"{fact.get('quote') or ''} {fact.get('text') or ''}").values()
        )
        fact_date: str | None = quote_dates[-1] if quote_dates else None
        date_basis: str | None = "quote" if fact_date else None
        if fact_date is None:
            line_date = source_line_date(root, fact.get("sourcePath"), fact.get("line"), source_line_cache)
            if line_date:
                fact_date = line_date
                date_basis = "quote"
        if fact_date is None:
            arr = arrival_date(root, fact.get("sourceId"), arrival_cache)
            if arr:
                fact_date = arr
                date_basis = "arrival"
        entry: dict[str, Any] = {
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

    dated_facts.sort(key=lambda f: str(f["date"] or ""), reverse=True)
    return dated_facts, undated_facts, fact_source_ids, fact_directions


def match_person_projects(
    root: Path,
    person_id: str,
    patterns: Sequence[re.Pattern[str]],
    fact_source_ids: set[str | None],
    *,
    start: str | None,
    end: str | None,
) -> tuple[dict[str, tuple[Path, Record]], list[dict[str, Any]]]:
    directions: dict[str, tuple[Path, Record]] = {}
    matched_projects: list[dict[str, Any]] = []
    for path, record in storage.iter_records(root):
        if record["type"] == "direction":
            directions[record["id"]] = (path, record)
        elif record["type"] == "project":
            raw_owner = record.get("owner")
            owner = raw_owner if isinstance(raw_owner, str) else ""
            owner_hit = owner == person_id or mentions_person(owner, patterns)
            _, events = all_stream_events(root, path, record, start=start, end=end)
            matched_evs = [
                ev for ev in events
                if owner_hit
                or mentions_person(str(ev["text"]), patterns)
                or any(s.get("id") in fact_source_ids for s in (ev.get("sources") or ()) if isinstance(s, dict))
            ]
            if owner_hit or matched_evs:
                matched_ev_rows: list[dict[str, Any]] = [
                    {"date": ev["date"], "text": ev["text"], "path": ev["path"], "line": ev["line"]}
                    for ev in matched_evs[:5]
                ]
                for ev_row in matched_ev_rows:
                    brief.clip_fields(ev_row, ("text",))
                row: dict[str, Any] = {
                    "id": record["id"],
                    "title": record["title"],
                    "path": path.relative_to(root).as_posix(),
                    "direction": record.get("direction"),
                    "status": record.get("status"),
                    "due": record.get("due"),
                    "owner": owner or None,
                    "matchedEvents": matched_ev_rows,
                }
                brief.clip_fields(row, ("title",))
                matched_projects.append(row)
    return directions, matched_projects


def match_person_tasks(
    root: Path,
    patterns: Sequence[re.Pattern[str]],
    fact_source_ids: set[str | None],
    *,
    start: str | None,
    end: str | None,
) -> list[dict[str, Any]]:
    plan_svc = planning.Planning(root)
    kr_svc = okr.KeyResults(root)
    task_krs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for _, _, kr_rec, _ in kr_svc.entries():
        t_ids, _ = planning.membership(kr_rec["body"], root=root, record=kr_rec)
        for tid in t_ids:
            task_krs[str(tid)].append({"id": kr_rec["id"], "title": kr_rec["title"]})

    matched_tasks: list[dict[str, Any]] = []
    for t_path, _, t_rec, _ in plan_svc.entries("task"):
        completed = t_rec.get("completed")
        if start and completed and completed < start:
            continue
        if end and completed and completed > end:
            continue
        title_or_body_hit = mentions_person(t_rec.get("title") or "", patterns) or mentions_person(t_rec.get("body") or "", patterns)
        source_hit = False
        event_mention_hit = False
        try:
            fields = planning.row_fields(t_rec, all_entries=True, with_lines=False, root=root)
            for ev in fields.get("latest", ()):
                if any(s.get("id") in fact_source_ids for s in (ev.get("sources") or ()) if isinstance(s, dict)):
                    source_hit = True
                    break
                if not title_or_body_hit and mentions_person(ev.get("text") or "", patterns):
                    event_mention_hit = True
        except ValueError:
            pass
        if not (title_or_body_hit or source_hit or event_mention_hit):
            continue
        row: dict[str, Any] = {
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
    matched_tasks.sort(
        key=lambda t: (str(t.get("completed") or ""), str(t.get("due") or ""), str(t["title"]).casefold()),
        reverse=True,
    )
    return matched_tasks


def match_person_direction_events(
    root: Path,
    directions: dict[str, tuple[Path, Record]],
    fact_directions: set[str | None],
    fact_source_ids: set[str | None],
    patterns: Sequence[re.Pattern[str]],
    *,
    start: str | None,
    end: str | None,
) -> list[dict[str, Any]]:
    direction_events: list[dict[str, Any]] = []
    scan_directions: list[tuple[str, tuple[Path, Record]]] = (
        [(did, directions[did]) for did in fact_directions if did is not None and did in directions]
        if fact_directions
        else list(directions.items())
    )
    for did, pair in directions.items():
        if fact_directions and did not in fact_directions:
            scan_directions.append((did, pair))

    seen_dir_events: set[tuple[str, Any, Any, Any, Any]] = set()
    for did, (d_path, d_rec) in scan_directions:
        _, events = all_stream_events(root, d_path, d_rec, start=start, end=end)
        for ev in events:
            by_source = any(
                s.get("id") in fact_source_ids
                for s in (ev.get("sources") or ())
                if isinstance(s, dict)
            )
            by_mention = mentions_person(str(ev["text"]), patterns)
            if not (by_source or by_mention):
                continue
            dedup = (did, ev.get("date"), ev["text"], ev["path"], ev["line"])
            if dedup in seen_dir_events:
                continue
            seen_dir_events.add(dedup)
            row: dict[str, Any] = {
                "directionId": did,
                "directionTitle": d_rec["title"],
                "date": ev.get("date"),
                "text": ev["text"],
                "path": ev["path"],
                "line": ev["line"],
                "matchKind": "source_id" if by_source else "mention",
                "sources": resolve_sources(root, ev.get("sources")),
            }
            if ev.get("archiveId"):
                row["archiveId"] = ev["archiveId"]
            brief.clip_fields(row, ("text", "directionTitle"))
            direction_events.append(row)

    direction_events.sort(
        key=lambda e: (str(e.get("date") or ""), e["matchKind"] == "source_id"),
        reverse=True,
    )
    return direction_events


def person_review_packet(
    root: str | Path,
    person_id: str,
    *,
    start: str | None = None,
    end: str | None = None,
    personal: bool = False,
    limit: int = 20,
) -> dict[str, Any]:
    """Assemble a sourced review packet for one person: People facts, projects/tasks, and direction impact events."""
    start_val, end_val = validate_range(start, end, required=False)
    if type(personal) is not bool:
        raise ValueError("Параметр personal должен быть логическим значением.")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Укажите limit от 1 до 100.")
    resolved_root = Path(root).expanduser().resolve()

    with storage.vault_lock(resolved_root, write=False):
        detail = people.People(resolved_root).detail(person_id, personal=personal)
        patterns = name_patterns(detail["name"], detail.get("aliases"))
        dated_facts, undated_facts, fact_source_ids, fact_directions = collect_person_facts(
            resolved_root, detail, start=start_val, end=end_val
        )
        directions, matched_projects = match_person_projects(
            resolved_root, person_id, patterns, fact_source_ids, start=start_val, end=end_val
        )
        matched_tasks = match_person_tasks(
            resolved_root, patterns, fact_source_ids, start=start_val, end=end_val
        )
        direction_events = match_person_direction_events(
            resolved_root,
            directions,
            fact_directions,
            fact_source_ids,
            patterns,
            start=start_val,
            end=end_val,
        )

        return {
            "person": {
                "id": detail["id"],
                "name": detail["name"],
                "aliases": detail["aliases"],
                "path": detail["path"],
            },
            "period": {"start": start_val, "end": end_val},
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
