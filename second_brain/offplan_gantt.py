"""Virtual Gantt view of active off-plan (outside active plans/OKR) projects and optional standalone tasks."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    brief,
    cycles,
    dependencies,
    direction_overview,
    okr,
    okr_links,
    okr_progress,
    plan_core,
    planning,
    project_layout,
    project_membership,
    state_store,
    storage,
)


def _valid_iso(value):
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return value if date.fromisoformat(value).isoformat() == value else None
    except ValueError:
        return None


def _project_span(project_start, project_due, tasks):
    dates = []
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


def _brief_text(root, record):
    try:
        _, entries, _ = project_layout.parse_layout(record, root=root)
    except ValueError:
        return None
    for entry, _, _ in entries:
        if entry["field"] == "brief" and entry.get("text"):
            return entry["text"]
    return None


def _predecessors(root, row, record, cards):
    _, links, _ = dependencies.predecessor_section(record, root=root)
    out = []
    for key, index in links.items():
        edge = {"id": key, "linkPath": row["path"], "linkLine": record["body_start"] + index}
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


class OffplanGantt:
    """Aggregate active projects (and optional standalone tasks) outside every active plan/OKR."""

    def __init__(self, root):
        self.planning = planning.Planning(root)
        self.results = okr.KeyResults(root)
        self.root = self.planning.root

    def view(
        self,
        *,
        direction: str | None = None,
        include_standalone: bool = False,
        include_completed: bool = False,
    ) -> dict:
        if type(include_standalone) is not bool:
            raise ValueError("Параметр include_standalone должен быть логическим значением.")
        if type(include_completed) is not bool:
            raise ValueError("Параметр include_completed должен быть логическим значением.")
        with storage.vault_lock(self.root, write=False):
            directions = {}
            all_projects = {}
            for path, record in storage.iter_records(self.root):
                if record["type"] == "direction":
                    directions[record["id"]] = {
                        "id": record["id"],
                        "title": record["title"],
                        "path": path.relative_to(self.root).as_posix(),
                    }
                elif record["type"] == "project":
                    all_projects[record["id"]] = (path, record)

            if direction and direction not in directions:
                raise ValueError("Указанное направление не найдено.")

            # Index all tasks once
            task_cards = {}
            task_rows_by_id = {}
            project_directions = {pid: rec.get("direction") for pid, (_, rec) in all_projects.items()}
            sources_cache: dict[Path, Any] = {}
            for t_path, _, t_rec, _ in self.planning.entries("task"):
                task_cards[t_rec["id"]] = (t_path, t_rec)
            for tid, (t_path, t_rec) in task_cards.items():
                row = self.planning.task_summary(t_path, t_rec, project_directions)
                row.update(
                    projectLine=t_rec["field_lines"].get("project"),
                    status=t_rec.get("status"),
                    statusLine=t_rec["field_lines"].get("status"),
                    readiness=okr_progress.current_readiness(self.root, t_rec, sources=sources_cache),
                    predecessors=_predecessors(self.root, row, t_rec, task_cards),
                )
                task_rows_by_id[tid] = row

            # Inspect all active (non-closed) plans & their OKR structures
            active_plans = []
            active_plan_ids = set()
            planned_project_ids = set()
            planned_task_ids = set()
            project_cache = {
                pid: {"id": pid, "title": rec["title"], "path": p.relative_to(self.root).as_posix()}
                for pid, (p, rec) in all_projects.items()
            }

            objectives = [g for g in self.results.iter_objectives()]
            obj_by_plan = defaultdict(list)
            obj_by_id = {}
            for goal in objectives:
                obj_by_plan[goal["planId"]].append(goal)
                obj_by_id[goal["id"]] = goal

            active_plan_records = {}
            closed_plan_task_ids = set()
            for p_path, _, p_rec, _ in self.planning.entries("plan"):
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
                for inc in project_membership.included_projects(self.root, p_rec, project_cache):
                    planned_project_ids.add(inc["id"])
                members = self.planning.member_ids(p_rec)
                for tid in members:
                    planned_task_ids.add(tid)
                    t_row = task_rows_by_id.get(tid)
                    if t_row and t_row.get("project"):
                        planned_project_ids.add(t_row["project"])

            active_krs = []
            plan_kr_count: defaultdict[str, int] = defaultdict(int)
            for _, _, kr_rec, _ in self.results.entries():
                goal = obj_by_id.get(kr_rec.get("objective_id"))
                if not goal or goal["planId"] not in active_plan_ids:
                    continue
                plan_id = goal["planId"]
                plan_kr_count[plan_id] += 1
                kr_tasks, _ = plan_core.membership(kr_rec["body"], root=self.root, record=kr_rec)
                for tid in kr_tasks:
                    planned_task_ids.add(tid)
                    t_row = task_rows_by_id.get(tid)
                    if t_row and t_row.get("project"):
                        planned_project_ids.add(t_row["project"])
                for ctx in okr_links.context_projects(self.root, kr_rec, project_cache):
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

            for plan_id, (_, p_rec) in active_plan_records.items():
                goals = obj_by_plan.get(plan_id, [])
                active_plans.append({
                    "id": plan_id,
                    "title": p_rec["title"],
                    "revision": p_rec["revision"],
                    "hasOKR": bool(goals or plan_kr_count[plan_id]),
                    "objectiveCount": len(goals),
                    "resultCount": plan_kr_count[plan_id],
                })
            active_plans.sort(key=lambda p: (not p["hasOKR"], p["title"].casefold(), p["id"]))
            active_krs.sort(key=lambda r: (r["planTitle"].casefold(), r["title"].casefold(), r["id"]))

            # Group tasks by project
            tasks_by_project = defaultdict(list)
            standalone_all = []
            for row in task_rows_by_id.values():
                if row.get("project") in all_projects:
                    tasks_by_project[row["project"]].append(row)
                elif row.get("project") is None and row["id"] not in planned_task_ids and row["id"] not in closed_plan_task_ids:
                    if direction and row.get("direction") != direction:
                        continue
                    if not include_completed and row.get("completed"):
                        continue
                    standalone_all.append(row)

            def _task_order(row):
                return (
                    row.get("start") or row.get("due") or row.get("forecast") or "9999-99-99",
                    (row.get("title") or "").casefold(),
                    row["id"],
                )

            standalone_all.sort(key=_task_order)

            # Build off-plan projects list
            offplan_projects = []
            completed_project_count = 0
            all_view_items = []
            for pid, (path, record) in all_projects.items():
                if pid in planned_project_ids:
                    continue
                proj_dir = record.get("direction")
                if direction and proj_dir != direction:
                    continue
                is_closed = direction_overview.is_closed_project_status(record.get("status"))
                if is_closed:
                    completed_project_count += 1
                    if not include_completed:
                        continue
                proj_tasks = sorted(tasks_by_project.get(pid, []), key=_task_order)
                if not include_completed:
                    visible_tasks = [t for t in proj_tasks if not t.get("completed")]
                else:
                    visible_tasks = proj_tasks
                completed_tasks = sum(1 for t in proj_tasks if t.get("completed"))
                p_start = record.get("project_start")
                p_due = record.get("due")
                span_start, span_end = _project_span(p_start, p_due, visible_tasks)
                summary_text = _brief_text(self.root, record)
                entry = {
                    "id": pid,
                    "title": record["title"],
                    "path": path.relative_to(self.root).as_posix(),
                    "revision": state_store.effective_revision(self.root, "project", pid, record["revision"]),
                    "direction": proj_dir,
                    "directionTitle": directions.get(proj_dir or "", {}).get("title"),
                    "status": record.get("status"),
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

            included_standalone = standalone_all if include_standalone else []
            all_view_items.extend(included_standalone)

            # Enrich direction titles on tasks
            for row in all_view_items:
                if row.get("direction") and not row.get("directionTitle"):
                    row["directionTitle"] = directions.get(row["direction"], {}).get("title")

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
                    "includedStandaloneCount": len(included_standalone),
                },
                "projects": offplan_projects,
                "standaloneTasks": included_standalone,
                "items": all_view_items,
            }
