"""Shared actionable attention summary for Web Overview and MCP."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from . import check_snapshots
from .batch import Batch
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
    seen_tasks = set()
    try:
        planning_svc = Planning(vault_root)
        all_plans = planning_svc.plans()
        active_plans = [p for p in all_plans if p.get("status") != "closed"]
        for plan in active_plans[:8]:
            try:
                view = planning_svc.view(plan["id"])
            except (OSError, ValueError):
                continue
            for row in view.get("items", []):
                tid = row.get("id")
                if not tid or tid in seen_tasks or row.get("missing") or row.get("exclusion") or row.get("completed"):
                    continue
                status_val = str(row.get("status") or "").strip().lower()
                if status_val in _CLOSED_STATUSES:
                    continue
                due = row.get("due")
                forecast = row.get("forecast")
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
                    seen_tasks.add(tid)
                    upcoming_candidates.append((
                        priority,
                        due or forecast or "",
                        row.get("title") or "",
                        {
                            "id": tid,
                            "title": row.get("title") or tid,
                            "kind": row.get("kind") or "task",
                            "planId": plan["id"],
                            "planTitle": plan.get("title") or "",
                            "due": due,
                            "forecast": forecast,
                            "state": state,
                        },
                    ))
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
        "lastCheck": check_snapshots.latest(vault_root),
    }
