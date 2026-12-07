"""Shared actionable attention summary for Web Overview and MCP."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from . import check_snapshots, okr_core, org_graph, plan_scope_rules, project_layout, storage
from .batch import Batch
from .cycle_snapshots import closed_metadata, frozen_rows
from .gantt_feedback import GanttFeedback
from .planning import Planning

_CLOSED_STATUSES = frozenset(
    {"выполнено", "завершено", "готово", "done", "completed", "отменено", "cancelled", "закрыто", "closed"}
)


def overview_attention(root, *, upcoming_limit=5):
    """Collect actionable Inbox, Gantt feedback, task deadline, and vault check counters."""
    vault_root = Path(root)
    today = date.today()
    today_iso = today.isoformat()
    soon_iso = (today + timedelta(days=14)).isoformat()

    inbox_new = 0
    inbox_questions = 0
    try:
        batch_svc = Batch(vault_root)
        inbox_new = len(batch_svc.pending())
        inbox_questions = sum(1 for item in batch_svc.triage() if item.get("status") in ("open", "damaged"))
    except (OSError, ValueError):
        pass

    gantt_feedback = 0
    feedback_plan_id = None
    try:
        pending_fb = list(GanttFeedback(vault_root).pending())
        gantt_feedback = len(pending_fb)
        if pending_fb:
            feedback_plan_id = pending_fb[0].get("planId") or pending_fb[0].get("plan_id")
    except (OSError, ValueError):
        pass

    active_plans = []
    upcoming_candidates = []
    overdue_count = 0
    delay_count = 0
    soon_count = 0
    try:
        planning_svc = Planning(vault_root)
        with storage.vault_lock(planning_svc.root, write=False):
            plan_entries = list(planning_svc.read_entries("plan"))
            closed_by_id = {rec["id"]: closed_metadata(rec) for _, _, rec, _ in plan_entries}
            active_records = [(p, rec) for p, _, rec, _ in plan_entries if closed_by_id[rec["id"]] is None]
            active_plans = [planning_svc.plan_summary(p, rec, None) for p, rec in active_records]
            active_ids = {rec["id"] for _, rec in active_records}
            linked = okr_core.plan_task_ids(planning_svc.root, active_ids) if active_ids else {}

            # Map each task to its first active (non-excluded) plan, and track tasks
            # that belong solely to closed historical snapshots so we don't resurrect them.
            active_task_plan = {}
            all_active_members = set()
            for _, rec in active_records:
                plan_id = rec["id"]
                plan_title = rec["title"]
                members = planning_svc.member_ids(rec, linked.get(plan_id, ()))
                excluded = set()
                try:
                    excluded = {
                        item["id"] for item in plan_scope_rules.decisions(rec, root=planning_svc.root)
                        if item.get("kind") == "task"
                    }
                except (OSError, ValueError):
                    pass
                for tid in members:
                    all_active_members.add(tid)
                    if tid not in excluded and tid not in active_task_plan:
                        active_task_plan[tid] = (plan_id, plan_title)

            closed_only_tasks = set()
            for _, _, rec, _ in plan_entries:
                closed = closed_by_id[rec["id"]]
                if closed is not None:
                    for row in frozen_rows(rec, closed):
                        tid = row.get("id")
                        if tid and tid not in all_active_members:
                            closed_only_tasks.add(tid)

            task_rows = [(p, rec) for p, _, rec, _ in planning_svc.read_entries("task")]

        parent_ids = {
            rec[field]
            for _, rec in task_rows
            for field in ("project", "direction")
            if rec.get(field)
        }
        parent_titles = (
            {r["id"]: r["title"] for r in storage.record_headers(planning_svc.root, ("project", "direction"), parent_ids, skip_invalid=True)}
            if parent_ids
            else {}
        )

        for _, rec in task_rows:
            tid = rec.get("id")
            if not tid or rec.get("completed"):
                continue
            # Skip tasks excluded from every active plan they belong to, or tasks
            # archived solely inside closed historical snapshots.
            if tid in all_active_members and tid not in active_task_plan:
                continue
            if tid in closed_only_tasks:
                continue
            status_val = str(rec.get("status") or "").strip().lower()
            if status_val in _CLOSED_STATUSES:
                continue
            due = rec.get("due")
            forecast = rec.get("forecast")
            state = None
            priority = 9
            if due and due < today_iso:
                state = "overdue"
                priority = 0
                overdue_count += 1
            elif due and forecast and forecast > due:
                state = "delay"
                priority = 1
                delay_count += 1
            elif due and today_iso <= due <= soon_iso:
                state = "soon"
                priority = 2
                soon_count += 1
            if state is not None:
                plan_id, plan_title = active_task_plan.get(tid, (None, ""))
                project_id = rec.get("project")
                direction_id = rec.get("direction")
                context_title = plan_title or parent_titles.get(project_id) or parent_titles.get(direction_id) or ""
                item = {
                    "id": tid,
                    "title": rec.get("title") or tid,
                    "kind": "milestone" if rec.get("task_kind") == "milestone" else "task",
                    "planId": plan_id,
                    "planTitle": context_title,
                    "due": due,
                    "forecast": forecast,
                    "state": state,
                }
                if project_id:
                    item["projectId"] = project_id
                if direction_id:
                    item["directionId"] = direction_id
                upcoming_candidates.append((priority, due or forecast or "", item["title"], item))
    except (OSError, ValueError):
        pass

    directions_need_archive = 0
    archive_direction_id = None
    try:
        cutoff_iso = (today - timedelta(days=14)).isoformat()
        with storage.vault_lock(vault_root, write=False):
            for _, rec in storage.iter_records(vault_root):
                if rec["type"] != "direction":
                    continue
                try:
                    _, entries, _ = project_layout.parse_layout(rec, root=vault_root)
                except ValueError:
                    continue
                dated = sorted(
                    (entry["date"] for entry, _, _ in entries
                     if entry["field"] == "event" and entry.get("date") and entry.get("updated") is not None),
                    reverse=True,
                )
                if len(dated) > 5 and (len(dated) > 12 or any(day < cutoff_iso for day in dated[5:])):
                    directions_need_archive += 1
                    if archive_direction_id is None:
                        archive_direction_id = rec["id"]
    except (OSError, ValueError):
        pass

    owner_anchor = None
    try:
        owner_anchor = org_graph.owner_anchor(vault_root)
    except (OSError, ValueError):
        pass

    upcoming_candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    limit = max(1, min(int(upcoming_limit), 20))
    return {
        "inboxNew": inbox_new,
        "inboxQuestions": inbox_questions,
        "ganttFeedback": gantt_feedback,
        "feedbackPlanId": feedback_plan_id or (active_plans[0]["id"] if active_plans else None),
        "activePlans": len(active_plans),
        "primaryPlanId": active_plans[0]["id"] if active_plans else None,
        "overdueCount": overdue_count,
        "delayCount": delay_count,
        "soonCount": soon_count,
        "upcoming": [item[3] for item in upcoming_candidates[:limit]],
        "directionsNeedArchive": directions_need_archive,
        "archiveDirectionId": archive_direction_id,
        "ownerAnchor": owner_anchor,
        "lastCheck": check_snapshots.latest(vault_root),
    }
