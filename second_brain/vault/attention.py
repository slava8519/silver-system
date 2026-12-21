"""Shared actionable attention summary for Web Overview and MCP."""

from __future__ import annotations

from datetime import date, timedelta
import hashlib
import os
from pathlib import Path
import sqlite3
from typing import Any, cast

from . import check_snapshots, draft_tx
from ..core import op_log_db, schedule_store, storage
from ..core.types import TaskRecord
from ..projects import api as project_layout
from ..okr import api as okr_api
from ..people import api as people_api
from ..inbox.api import Batch
from ..planning import api as plan_scope_rules
from ..planning.api import GanttFeedback, Planning, closed_metadata, frozen_rows, task_is_inactive


_DEADLINE_FIELDS = {"overdueCount", "delayCount", "soonCount", "upcoming"}


def _inbox_attention(vault_root: Path, incomplete: set[str]) -> tuple[int | None, int | None]:
    try:
        batch = Batch(vault_root)
    except (OSError, ValueError):
        incomplete.update(("inboxNew", "inboxQuestions"))
        return None, None
    inbox_new = inbox_questions = None
    try:
        inbox_new = len(batch.pending())
    except (OSError, ValueError):
        incomplete.add("inboxNew")
    try:
        questions = batch.triage()
        inbox_questions = sum(1 for item in questions if item.get("status") in ("open", "damaged", "stale"))
        if any(item.get("status") == "damaged" for item in questions):
            incomplete.update(("inboxNew", "inboxQuestions"))
    except (OSError, ValueError):
        incomplete.add("inboxQuestions")
    return inbox_new, inbox_questions


def _unique_tasks(vault_root: Path, incomplete: set[str]) -> tuple[list[tuple[Path, TaskRecord]], list[str]]:
    """Drop every copy of an ambiguous ID, never pick a winner by filename."""
    def failed(path: Path, error: Exception) -> None:
        incomplete.update(_DEADLINE_FIELDS)
        incomplete.add("ganttFeedback")

    try:
        planning = Planning(vault_root)
        with storage.vault_lock(vault_root, write=False):
            rows = planning.read_entries("task", include_duplicates=True, on_error=failed)
            unique, conflicts = storage.partition_records(
                ((path, record) for path, _, record, _ in rows), lambda rec: rec["id"],
            )
            if conflicts:
                incomplete.update(_DEADLINE_FIELDS)
                incomplete.add("ganttFeedback")
            return [(path, cast(TaskRecord, record)) for path, record in unique], sorted(conflicts)
    except (OSError, ValueError):
        incomplete.update(_DEADLINE_FIELDS)
        incomplete.add("ganttFeedback")
        return [], []


def _gantt_feedback_attention(
    vault_root: Path, tasks: list[tuple[Path, TaskRecord]], incomplete: set[str],
) -> tuple[int, str | None]:
    count = 0
    first_plan = None
    try:
        pending = GanttFeedback(vault_root).pending(
            task_rows=tasks, on_error=lambda: incomplete.add("ganttFeedback"),
        )
        for item in pending:
            if not count:
                first_plan = item.get("planId") or item.get("plan_id")
            count += 1
    except (OSError, ValueError):
        incomplete.add("ganttFeedback")
    return count, first_plan


def _plan_membership_index(
    planning_svc: Planning, incomplete: set[str],
) -> tuple[list[dict[str, Any]], dict[str, tuple[str, str]], set[str], set[str]]:
    plan_entries = list(planning_svc.read_entries("plan"))
    closed_by_id = {rec["id"]: closed_metadata(rec) for _, _, rec, _ in plan_entries}
    active_records = [(p, rec) for p, _, rec, _ in plan_entries if closed_by_id[rec["id"]] is None]
    active_plans = [planning_svc.plan_summary(p, rec, None) for p, rec in active_records]
    active_ids = {rec["id"] for _, rec in active_records}
    linked = okr_api.plan_task_ids(planning_svc.root, active_ids) if active_ids else {}

    # Map each task to its first active (non-excluded) plan, and track tasks
    # that belong solely to closed historical snapshots so we don't resurrect them.
    active_task_plan: dict[str, tuple[str, str]] = {}
    all_active_members: set[str] = set()
    for _, rec in active_records:
        plan_id = rec["id"]
        plan_title = rec["title"]
        members = planning_svc.member_ids(rec, linked.get(plan_id, ()))
        excluded: set[str] = set()
        try:
            excluded = {
                item["id"] for item in plan_scope_rules.decisions(rec, root=planning_svc.root)
                if item.get("kind") == "task"
            }
        except (OSError, ValueError):
            incomplete.update(_DEADLINE_FIELDS)
            excluded = set(members)
        for tid in members:
            all_active_members.add(tid)
            if tid not in excluded and tid not in active_task_plan:
                active_task_plan[tid] = (plan_id, plan_title)

    closed_only_tasks: set[str] = set()
    for _, _, rec, _ in plan_entries:
        closed = closed_by_id[rec["id"]]
        if closed is not None:
            for row in frozen_rows(rec, closed):
                closed_id = row.get("id")
                if closed_id and closed_id not in all_active_members:
                    closed_only_tasks.add(closed_id)

    return active_plans, active_task_plan, all_active_members, closed_only_tasks


def _deadline_attention(
    vault_root: Path,
    today_iso: str,
    soon_iso: str,
    task_rows: list[tuple[Path, TaskRecord]],
    incomplete: set[str],
) -> tuple[list[dict[str, Any]], int, int, int, list[tuple[int, str, str, dict[str, Any]]]]:
    active_plans: list[dict[str, Any]] = []
    upcoming_candidates: list[tuple[int, str, str, dict[str, Any]]] = []
    overdue_count = 0
    delay_count = 0
    soon_count = 0
    try:
        planning_svc = Planning(vault_root)
        with storage.vault_lock(planning_svc.root, write=False):
            active_plans, active_task_plan, all_active_members, closed_only_tasks = _plan_membership_index(planning_svc, incomplete)
    except (OSError, ValueError):
        incomplete.update(_DEADLINE_FIELDS)
        incomplete.add("activePlans")
        return [], 0, 0, 0, []

    try:
        parent_ids = {
            identifier for _, rec in task_rows for identifier in (rec.get("project"), rec.get("direction")) if identifier
        }
        parent_titles: dict[str, str] = (
            {r["id"]: r["title"] for r in storage.record_headers(planning_svc.root, ("project", "direction"), parent_ids, skip_invalid=True)}
            if parent_ids
            else {}
        )

    except (OSError, ValueError):
        # An ambiguous parent title should not suppress the task's own dates.
        incomplete.add("upcoming")
        parent_titles = {}

    for _, rec in task_rows:
        tid = rec.get("id")
        if not tid or task_is_inactive(rec):
            continue
        # Skip tasks excluded from every active plan they belong to, or tasks
        # archived solely inside closed historical snapshots.
        if tid in all_active_members and tid not in active_task_plan:
            continue
        if tid in closed_only_tasks:
            continue
        due = rec.get("due")
        forecast = rec.get("forecast")
        state: str | None = None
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
            context_title = (
                plan_title
                or (parent_titles.get(project_id) if isinstance(project_id, str) else None)
                or (parent_titles.get(direction_id) if isinstance(direction_id, str) else None)
                or ""
            )
            item: dict[str, Any] = {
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
            upcoming_candidates.append((priority, due or forecast or "", str(item["title"]), item))
    return active_plans, overdue_count, delay_count, soon_count, upcoming_candidates


def _directions_archive_attention(vault_root: Path, today: date, incomplete: set[str]) -> tuple[int, str | None]:
    directions_need_archive = 0
    archive_direction_id: str | None = None
    try:
        cutoff_iso = (today - timedelta(days=14)).isoformat()
        with storage.vault_lock(vault_root, write=False):
            for _, rec in storage.iter_records(vault_root):
                if rec["type"] != "direction":
                    continue
                try:
                    _, entries, _ = project_layout.parse_layout(rec, root=vault_root)
                except ValueError:
                    incomplete.add("directionsNeedArchive")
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
        incomplete.add("directionsNeedArchive")
    return directions_need_archive, archive_direction_id


def _nightly_inbox_attention(vault_root: Path, incomplete: set[str]) -> dict[str, Any]:
    """Read-only summary of unprocessed, arrival-registered, and duplicate nightly-inbox items."""
    items: list[dict[str, Any]] = []
    unprocessed_count = 0
    duplicate_count = 0
    inbox_dir = vault_root / "Inbox"
    try:
        storage.inside_vault(vault_root, "Inbox")
        if inbox_dir.is_dir() and not inbox_dir.is_symlink():
            for parent_name, dirs, files in os.walk(inbox_dir):
                parent = Path(parent_name)
                dirs[:] = sorted(
                    d for d in dirs
                    if not d.startswith(".") and not (parent / d).is_symlink()
                    and (parent / d).relative_to(vault_root).as_posix() != "Inbox/Transcripts"
                )
                for fname in sorted(files):
                    if fname.startswith("."):
                        continue
                    fpath = parent / fname
                    rel = fpath.relative_to(vault_root).as_posix()
                    if fpath.is_symlink() or not fpath.is_file():
                        continue
                    if fpath.suffix.lower() != ".md":
                        unprocessed_count += 1
                        items.append({"path": rel, "status": "unsupported_material", "hasArrival": False})
                        continue
                    raw = fpath.read_bytes()
                    digest = hashlib.sha256(raw).hexdigest()
                    has_arrival = (vault_root / "Sources" / "Arrivals" / f"{digest}.md").is_file()
                    has_processed = (vault_root / "Sources" / "Processed" / f"{digest}.md").is_file()
                    has_original = any(
                        (vault_root / "Sources" / "Originals" / f"{digest}{ext}").is_file()
                        for ext in (".md", ".txt")
                    )
                    if has_processed or has_original:
                        duplicate_count += 1
                        items.append({"path": rel, "sourceId": digest, "status": "duplicate_original", "hasArrival": has_arrival})
                    else:
                        unprocessed_count += 1
                        items.append({
                            "path": rel, "sourceId": digest,
                            "status": "arrival_registered" if has_arrival else "unprocessed",
                            "hasArrival": has_arrival,
                        })
    except (OSError, ValueError):
        incomplete.add("nightlyInbox")

    last_run_at: str | None = None
    pending_draft_count = 0
    read_error: str | None = None
    try:
        runs = schedule_store.list_schedule_runs(vault_root, job="nightly-inbox", limit=20)
        run_items = runs.get("items") or []
        if run_items:
            last_run_at = str(run_items[0].get("startedAt") or "") or None
            pending_draft_count = sum(
                1 for r in run_items
                if r.get("status") == "draft_created" and r.get("draftStatus") not in ("committed", "discarded")
            )
    except (op_log_db.OpLogError, sqlite3.Error, OSError, ValueError):
        incomplete.add("nightlyInbox")
        read_error = "Не удалось прочитать историю запусков nightly-inbox."

    return {
        "unprocessedCount": unprocessed_count,
        "duplicateCount": duplicate_count,
        "pendingDraftCount": pending_draft_count,
        "items": items[:20],
        "lastRunAt": last_run_at,
        "readError": read_error,
    }


def overview_attention(root: Path | str, *, upcoming_limit: int = 5) -> dict[str, Any]:
    """Collect actionable Inbox, Gantt feedback, task deadline, and vault check counters."""
    vault_root = Path(root)
    today = date.today()
    today_iso = today.isoformat()
    soon_iso = (today + timedelta(days=14)).isoformat()

    incomplete: set[str] = set()
    inbox_new, inbox_questions = _inbox_attention(vault_root, incomplete)
    tasks, conflicts = _unique_tasks(vault_root, incomplete)
    gantt_feedback, feedback_plan_id = _gantt_feedback_attention(vault_root, tasks, incomplete)
    active_plans, overdue_count, delay_count, soon_count, upcoming_candidates = _deadline_attention(
        vault_root, today_iso, soon_iso, tasks, incomplete
    )
    directions_need_archive, archive_direction_id = _directions_archive_attention(vault_root, today, incomplete)

    owner_anchor: dict[str, Any] | None = None
    try:
        owner_anchor = people_api.owner_anchor(vault_root)
    except (OSError, ValueError):
        incomplete.add("ownerAnchor")

    last_check, snapshot_read_error = check_snapshots.latest_status(vault_root)
    pending_drafts = draft_tx.pending_drafts_summary(vault_root)
    if pending_drafts.get("draftReadError"):
        incomplete.add("pendingDrafts")
    nightly_inbox = _nightly_inbox_attention(vault_root, incomplete)
    upcoming_candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    limit = max(1, min(int(upcoming_limit), 20))
    result: dict[str, Any] = {
        "complete": not incomplete,
        "incompleteFields": sorted(incomplete),
        "conflictingTaskIds": conflicts[:10],
        "conflictingTaskCount": len(conflicts),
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
        "lastCheck": last_check,
        "snapshotReadError": snapshot_read_error,
        "pendingDrafts": pending_drafts,
        "nightlyInbox": nightly_inbox,
    }
    # Positive counts in a partial section represent confirmed observations only.
    for field in incomplete:
        if result.get(field) == 0:
            result[field] = None
    return result
