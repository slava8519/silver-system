"""Virtual Gantt view of off-plan projects, independent key results and optional standalone tasks."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Mapping, cast

from ..core import brief, project_layout, state_store, storage
from . import cycles, dependencies, gantt_core, plan_core, planning
from ..okr import api as okr_api
from ..project_records.api import included_projects, project_status_group
from ..core.types import Record


def _valid_iso(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return value if date.fromisoformat(value).isoformat() == value else None
    except ValueError:
        return None


def _project_span(
    project_start: Any,
    project_due: Any,
    tasks: list[dict[str, Any]],
) -> tuple[str | None, str | None]:
    dates: list[str] = []
    for val in (project_start, project_due):
        iso = _valid_iso(val)
        if iso:
            dates.append(iso)
    for row in tasks:
        for field in ("start", "due", "forecast", "completed"):
            iso = _valid_iso(row.get(field))
            if iso:
                dates.append(iso)
    if not dates:
        return None, None
    return min(dates), max(dates)


def _brief_text(root: Path, record: Mapping[str, Any]) -> str | None:
    try:
        _, entries, _ = project_layout.parse_layout(record, root=root)
    except ValueError:
        return None
    for entry, _, _ in entries:
        if entry["field"] == "brief" and entry.get("text"):
            return cast("str | None", entry["text"])
    return None


def _predecessors(
    root: Path,
    row: Mapping[str, Any],
    record: Record,
    cards: Mapping[str, tuple[Path, Record]],
) -> list[dict[str, Any]]:
    _, links, _ = dependencies.predecessor_section(record, root=root)
    out: list[dict[str, Any]] = []
    for key, index in links.items():
        edge: dict[str, Any] = {"id": key, "linkPath": row["path"], "linkLine": record["body_start"] + index}
        if key in cards:
            path, predecessor = cards[key]
            edge.update(
                title=predecessor["title"],
                path=path.relative_to(root).as_posix(),
                kind="milestone" if predecessor.get("task_kind") == "milestone" else "task",
                external=predecessor.get("project") != row["project"],
            )
        else:
            edge.update(title=key, path=None, kind=None, external=True, missing=True)
        out.append(edge)
    return out


def _task_order(row: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(row.get("start") or row.get("due") or row.get("forecast") or "9999-99-99"),
        str(row.get("title") or "").casefold(),
        str(row["id"]),
    )


def _index_directions_and_projects(
    root: Path,
    direction: str | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, tuple[Path, Record]]]:
    directions: dict[str, dict[str, Any]] = {}
    all_projects: dict[str, tuple[Path, Record]] = {}
    for path, record in storage.iter_records(root):
        if record["type"] == "direction":
            directions[record["id"]] = {
                "id": record["id"],
                "title": record["title"],
                "path": path.relative_to(root).as_posix(),
            }
        elif record["type"] == "project":
            all_projects[record["id"]] = (path, record)
    if direction and direction not in directions:
        raise ValueError("Указанное направление не найдено.")
    return directions, all_projects


def _task_brief_text(root: Path, record: Record) -> str | None:
    try:
        entries = gantt_core.read_entries(
            record["body"].splitlines(keepends=True),
            "brief",
            base=record["body_start"],
            record=record,
            root=root,
        )
    except (ValueError, KeyError):
        return None
    if not entries:
        return None
    text = entries[0][0].get("text")
    return text if isinstance(text, str) and text.strip() else None


def _index_tasks(
    root: Path,
    planning_svc: planning.Planning,
    all_projects: Mapping[str, tuple[Path, Record]],
) -> dict[str, dict[str, Any]]:
    task_cards: dict[str, tuple[Path, Record]] = {}
    task_rows_by_id: dict[str, dict[str, Any]] = {}
    project_directions = {pid: rec.get("direction") for pid, (_, rec) in all_projects.items()}
    sources_cache: dict[Path, Any] = {}
    for task_path, _, task, _ in planning_svc.entries("task"):
        task_cards[task["id"]] = (task_path, task)
    for tid, (t_path, t_rec) in task_cards.items():
        row: dict[str, Any] = planning_svc.task_summary(t_path, t_rec, project_directions)
        row.update(
            projectLine=t_rec["field_lines"].get("project"),
            status=t_rec.get("status"),
            statusLine=t_rec["field_lines"].get("status"),
            brief=_task_brief_text(root, t_rec),
            readiness=okr_api.current_readiness(root, t_rec, sources=sources_cache),
            predecessors=_predecessors(root, row, t_rec, task_cards),
        )
        brief.clip_fields(row, ("brief",))
        task_rows_by_id[tid] = row
    return task_rows_by_id


def _collect_active_plans(
    root: Path,
    planning_svc: planning.Planning,
    project_cache: dict[str, dict[str, Any]],
    task_rows_by_id: Mapping[str, dict[str, Any]],
) -> tuple[dict[str, tuple[Path, Record]], set[str], set[str], set[str], set[str]]:
    active_plan_records: dict[str, tuple[Path, Record]] = {}
    active_plan_ids: set[str] = set()
    planned_project_ids: set[str] = set()
    planned_task_ids: set[str] = set()
    closed_plan_task_ids: set[str] = set()
    for p_path, _, p_rec, _ in planning_svc.entries("plan"):
        closed_meta = cycles.closed_metadata(p_rec)
        if closed_meta is not None:
            try:
                for f_row in cycles.frozen_rows(p_rec, closed_meta):
                    if f_row.get("id"):
                        closed_plan_task_ids.add(f_row["id"])
            except storage.ConflictError:
                pass
            continue
        pid = p_rec["id"]
        active_plan_ids.add(pid)
        active_plan_records[pid] = (p_path, p_rec)
        for inc in included_projects(root, p_rec, project_cache):
            planned_project_ids.add(inc["id"])
        for tid in planning_svc.member_ids(p_rec):
            planned_task_ids.add(tid)
            t_row = task_rows_by_id.get(tid)
            if t_row and t_row.get("project"):
                planned_project_ids.add(t_row["project"])
    return active_plan_records, active_plan_ids, planned_project_ids, planned_task_ids, closed_plan_task_ids


def _collect_results(
    root: Path,
    results_svc: okr_api.KeyResults,
    active_plan_ids: set[str],
    active_plan_records: Mapping[str, tuple[Path, Record]],
    project_cache: dict[str, dict[str, Any]],
    task_rows_by_id: Mapping[str, dict[str, Any]],
    planned_project_ids: set[str],
    planned_task_ids: set[str],
) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, list[dict[str, Any]]], list[tuple[Path, Record]]]:
    obj_by_plan: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    obj_by_id: dict[str, dict[str, Any]] = {}
    for objective in results_svc.iter_objectives():
        goal_row: dict[str, Any] = dict(objective)
        obj_by_plan[goal_row["planId"]].append(goal_row)
        obj_by_id[goal_row["id"]] = goal_row

    active_krs: list[dict[str, Any]] = []
    standalone: list[tuple[Path, Record]] = []
    plan_kr_count: defaultdict[str, int] = defaultdict(int)
    for path, _, kr_rec, _ in results_svc.entries():
        # A dangling objective reference does not make the result independent.
        if not kr_rec.get("objective_id"):
            standalone.append((path, kr_rec))
            continue
        goal = obj_by_id.get(kr_rec["objective_id"])
        if not goal or goal["planId"] not in active_plan_ids:
            continue
        plan_id = goal["planId"]
        plan_kr_count[plan_id] += 1
        kr_tasks, _ = plan_core.membership(kr_rec["body"], root=root, record=kr_rec)
        for tid in kr_tasks:
            planned_task_ids.add(tid)
            t_row = task_rows_by_id.get(tid)
            if t_row and t_row.get("project"):
                planned_project_ids.add(t_row["project"])
        for ctx in okr_api.context_projects(root, kr_rec, project_cache):
            planned_project_ids.add(ctx["id"])
        _, p_rec = active_plan_records[plan_id]
        active_krs.append({
            "id": kr_rec["id"],
            "title": kr_rec["title"],
            "objectiveId": goal["id"],
            "objectiveTitle": goal["title"],
            "planId": plan_id,
            "planTitle": p_rec["title"],
            "direction": goal.get("direction"),
            "revision": kr_rec["revision"],
        })
    return active_krs, dict(plan_kr_count), dict(obj_by_plan), standalone


def _standalone_results(
    root: Path,
    entries: list[tuple[Path, Record]],
    tasks: Mapping[str, dict[str, Any]],
    item_ids: set[str],
    projects: Mapping[str, tuple[Path, Record]],
    project_cache: dict[str, dict[str, Any]],
    directions: Mapping[str, dict[str, Any]],
    direction: str | None,
    include_completed: bool,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path, record in entries:
        ids, _ = plan_core.membership(record["body"], root=root, record=record, card_path=path)
        task_ids = list(dict.fromkeys(ids))
        members = [tasks[key] for key in task_ids if key in tasks]
        project_ids = {t["project"] for t in members if t.get("project")}
        project_ids.update(p["id"] for p in okr_api.context_projects(root, record, project_cache))
        linked = [projects[key][1] for key in project_ids if key in projects]
        hidden = {
            p["id"] for p in linked
            if not include_completed and project_status_group(p.get("status")) in ("done", "cancelled")
        }
        if linked and len(hidden) == len(linked):
            continue
        area = record.get("direction")
        if direction and direction != area:
            in_project = any(p["id"] not in hidden and p.get("direction") == direction for p in linked)
            in_task = any(t.get("project") not in hidden and t.get("direction") == direction for t in members)
            if not in_project and not in_task:
                continue

        # Calculate against the entire membership, even when filters hide some task rows.
        card = {
            "tasks": [dict(tasks[key]) if key in tasks else {"id": key, "missing": True} for key in task_ids],
            **okr_api.weight_fields(record, root=root),
        }
        okr_api.enrich_card(root, card)
        start, end = _project_span(None, None, members)
        result: dict[str, Any] = {
            "id": record["id"],
            "title": record["title"],
            "path": path.relative_to(root).as_posix(),
            "revision": record["revision"],
            "objective": record.get("objective"),
            "direction": area,
            "directionTitle": directions.get(area or "", {}).get("title"),
            "projectIds": sorted(project_ids),
            "taskIds": task_ids,
            "missingTaskCount": len(task_ids) - len(members),
            "start": start,
            "end": end,
            "progress": {k: card["progress"][k] for k in ("value", "hasEstimates")},
        }
        context = [
            {k: task.get(k) for k in ("id", "title", "start", "due", "forecast", "completed")}
            for task in members if task["id"] not in item_ids
        ]
        if context:
            result["tasks"] = context
        rows.append(result)
    return sorted(rows, key=lambda row: (row["title"].casefold(), row["id"]))


def _build_offplan_projects(
    root: Path,
    all_projects: Mapping[str, tuple[Path, Record]],
    planned_project_ids: set[str],
    direction: str | None,
    include_completed: bool,
    tasks_by_project: Mapping[str, list[dict[str, Any]]],
    directions: Mapping[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    offplan_projects: list[dict[str, Any]] = []
    completed_project_count = 0
    all_view_items: list[dict[str, Any]] = []
    for pid, (path, record) in all_projects.items():
        if pid in planned_project_ids:
            continue
        proj_dir = record.get("direction")
        if direction and proj_dir != direction:
            continue
        status_group = project_status_group(record.get("status"))
        is_closed = status_group in ("done", "cancelled")
        if is_closed:
            completed_project_count += 1
            if not include_completed:
                continue
        proj_tasks = sorted(tasks_by_project.get(pid, []), key=_task_order)
        visible_tasks = proj_tasks if include_completed else [t for t in proj_tasks if not t.get("completed")]
        completed_tasks = sum(1 for t in proj_tasks if t.get("completed"))
        p_start = record.get("project_start")
        p_due = record.get("due")
        span_start, span_end = _project_span(p_start, p_due, visible_tasks)
        summary_text = _brief_text(root, record)
        entry: dict[str, Any] = {
            "id": pid,
            "title": record["title"],
            "path": path.relative_to(root).as_posix(),
            "revision": state_store.effective_revision(root, "project", pid, record["revision"]),
            "direction": proj_dir,
            "directionTitle": directions.get(proj_dir or "", {}).get("title"),
            "status": record.get("status"),
            "statusGroup": status_group,
            "closed": is_closed,
            "projectStart": p_start,
            "due": p_due,
            "nextStep": record.get("next_step"),
            "brief": summary_text,
            "start": span_start,
            "end": span_end,
            "taskCount": len(proj_tasks),
            "visibleTaskCount": len(visible_tasks),
            "completedCount": completed_tasks,
            "tasks": visible_tasks,
        }
        brief.clip_fields(entry, ("brief", "nextStep"))
        offplan_projects.append(entry)
        all_view_items.extend(visible_tasks)

    offplan_projects.sort(
        key=lambda p: (
            p["closed"],
            (p["directionTitle"] or "яяя").casefold(),
            p["start"] or "9999-99-99",
            p["title"].casefold(),
            p["id"],
        )
    )
    return offplan_projects, all_view_items, completed_project_count


class OffplanGantt:
    """Aggregate off-plan projects and tasks alongside results with no parent objective."""

    def __init__(self, root: Path | str) -> None:
        self.planning = planning.Planning(root)
        self.results = okr_api.KeyResults(root)
        self.root: Path = self.planning.root

    def view(
        self,
        *,
        direction: str | None = None,
        include_standalone: bool = False,
        include_completed: bool = False,
    ) -> dict[str, Any]:
        if type(include_standalone) is not bool:
            raise ValueError("Параметр include_standalone должен быть логическим значением.")
        if type(include_completed) is not bool:
            raise ValueError("Параметр include_completed должен быть логическим значением.")
        with storage.vault_lock(self.root, write=False):
            directions, all_projects = _index_directions_and_projects(self.root, direction)
            task_rows_by_id = _index_tasks(self.root, self.planning, all_projects)
            project_cache = {
                pid: {"id": pid, "title": rec["title"], "path": p.relative_to(self.root).as_posix()}
                for pid, (p, rec) in all_projects.items()
            }
            active_plan_records, active_plan_ids, planned_project_ids, planned_task_ids, closed_plan_task_ids = (
                _collect_active_plans(self.root, self.planning, project_cache, task_rows_by_id)
            )
            active_krs, plan_kr_count, obj_by_plan, independent = _collect_results(
                self.root,
                self.results,
                active_plan_ids,
                active_plan_records,
                project_cache,
                task_rows_by_id,
                planned_project_ids,
                planned_task_ids,
            )

            active_plans: list[dict[str, Any]] = []
            for plan_id, (_, p_rec) in active_plan_records.items():
                goals = obj_by_plan.get(plan_id, [])
                kr_total = plan_kr_count.get(plan_id, 0)
                active_plans.append({
                    "id": plan_id,
                    "title": p_rec["title"],
                    "revision": p_rec["revision"],
                    "hasOKR": bool(goals or kr_total),
                    "objectiveCount": len(goals),
                    "resultCount": kr_total,
                })
            active_plans.sort(key=lambda p: (not p["hasOKR"], p["title"].casefold(), p["id"]))
            active_krs.sort(key=lambda r: (r["planTitle"].casefold(), r["title"].casefold(), r["id"]))

            tasks_by_project: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
            standalone_all: list[dict[str, Any]] = []
            for row in task_rows_by_id.values():
                proj_id = row.get("project")
                if isinstance(proj_id, str) and proj_id in all_projects:
                    tasks_by_project[proj_id].append(row)
                elif proj_id is None and row["id"] not in planned_task_ids and row["id"] not in closed_plan_task_ids:
                    if direction and row.get("direction") != direction:
                        continue
                    if not include_completed and row.get("completed"):
                        continue
                    standalone_all.append(row)
            standalone_all.sort(key=_task_order)

            offplan_projects, all_view_items, completed_project_count = _build_offplan_projects(
                self.root,
                all_projects,
                planned_project_ids,
                direction,
                include_completed,
                tasks_by_project,
                directions,
            )
            included_standalone = standalone_all if include_standalone else []
            all_view_items.extend(included_standalone)
            for row in all_view_items:
                if row.get("direction") and not row.get("directionTitle"):
                    row["directionTitle"] = directions.get(row["direction"], {}).get("title")
            standalone_results = _standalone_results(
                self.root, independent, task_rows_by_id, {item["id"] for item in all_view_items},
                all_projects, project_cache, directions, direction, include_completed,
            )

            return {
                "scope": "offplan",
                "id": "offplan",
                "title": "Проекты вне планов",
                "status": "active",
                "direction": direction,
                "includeStandalone": include_standalone,
                "includeCompleted": include_completed,
                "directions": sorted(directions.values(), key=lambda d: (d["title"].casefold(), d["id"])),
                "activePlans": active_plans,
                "activeKeyResults": active_krs,
                "summary": {
                    "offplanProjectCount": len(offplan_projects),
                    "completedProjectCount": completed_project_count,
                    "offplanTaskCount": sum(p["visibleTaskCount"] for p in offplan_projects),
                    "standaloneTaskCount": len(standalone_all),
                    "standaloneResultCount": len(standalone_results),
                    "includedStandaloneCount": len(included_standalone),
                },
                "projects": offplan_projects,
                "standaloneResults": standalone_results,
                "standaloneTasks": included_standalone,
                "items": all_view_items,
            }
