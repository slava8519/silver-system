"""Shared actionable attention summary for Web Overview and MCP."""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from typing import Any, cast

from . import check_snapshots, draft_tx, glossary_triage, history_archive, scheduler, skill_migration
from ..core import op_log_db, schedule_store, storage
from ..core.types import TaskRecord
from ..personalization import api as personalization_api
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
        cutoff_iso = (today - timedelta(days=history_archive.DIRECTION_KEEP_DAYS)).isoformat()
        min_kept = history_archive.DIRECTION_MIN_KEPT
        max_live = history_archive.DIRECTION_MAX_LIVE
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
                if len(dated) > min_kept and (len(dated) > max_live or any(day < cutoff_iso for day in dated[min_kept:])):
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
    try:
        for entry in scheduler.scan_nightly_inbox_files(vault_root, check_utf8=False, include_raw=False):
            kind = entry["kind"]
            if kind == "unknown_visibility":
                continue
            if kind == "unsupported_material":
                unprocessed_count += 1
                items.append({"path": entry["path"], "status": "unsupported_material", "hasArrival": False})
            elif kind == "duplicate_original":
                duplicate_count += 1
                items.append({
                    "path": entry["path"], "sourceId": entry["sourceId"],
                    "status": "duplicate_original", "hasArrival": entry["hasArrival"],
                })
            else:
                unprocessed_count += 1
                items.append({
                    "path": entry["path"], "sourceId": entry["sourceId"],
                    "status": "arrival_registered" if entry["hasArrival"] else "unprocessed",
                    "hasArrival": entry["hasArrival"],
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


def _query_latest_active_op(vault_root: Path, command: str) -> tuple[str, dict[str, Any], str | None] | None:
    try:
        with op_log_db.read_db(vault_root) as (conn, _, _):
            if conn is None or not op_log_db.table_exists(conn, "operations"):
                return None
            row = conn.execute(
                "SELECT o.op_id, o.summary_json, o.committed_at FROM operations o "
                "WHERE o.command = ? AND o.status = 'COMMITTED' "
                "AND NOT EXISTS (SELECT 1 FROM operations u WHERE u.undoes_op_id = o.op_id AND u.status = 'COMMITTED') "
                "ORDER BY o.seq DESC LIMIT 1",
                (command,),
            ).fetchone()
    except (op_log_db.OpLogError, sqlite3.Error, OSError, ValueError):
        return None
    if row is None:
        return None
    summary: dict[str, Any] = {}
    try:
        parsed = json.loads(str(row[1] or "{}"))
        if isinstance(parsed, dict):
            summary = parsed
    except (ValueError, TypeError):
        summary = {}
    return str(row[0]), summary, (str(row[2]) if row[2] else None)


def _latest_active_op_by_command(vault_root: Path, command: str) -> dict[str, Any]:
    hit = _query_latest_active_op(vault_root, command)
    if hit is None:
        return {"opId": None, "count": 0, "at": None}
    op_id, summary, at = hit
    try:
        count = int(summary.get("count", 0))
    except (ValueError, TypeError):
        count = 0
    return {"opId": op_id, "count": count, "at": at}


def _latest_active_interactive_skill_op(vault_root: Path) -> dict[str, Any]:
    hit = _query_latest_active_op(vault_root, "context.interactive_apply")
    if hit is None:
        return {"opId": None, "skillId": None, "skillTitle": None, "auditBadge": None, "count": 0, "at": None}
    op_id, summary, at = hit
    try:
        count = int(summary.get("count", 1))
    except (ValueError, TypeError):
        count = 1
    return {
        "opId": op_id,
        "skillId": str(summary["skillId"]) if summary.get("skillId") else None,
        "skillTitle": str(summary["skillTitle"]) if summary.get("skillTitle") else None,
        "auditBadge": str(summary["auditBadge"]) if summary.get("auditBadge") else "chat_gate_verified",
        "count": count,
        "at": at,
    }


def _personalization_attention(vault_root: Path) -> dict[str, Any]:
    ctx_proposals = ctx_legacy_spec = ctx_dead_skills = 0
    try:
        ctx_book = personalization_api.load_context_book(vault_root, require_scopes=False, use_lock=False)
        if ctx_book.initialized and not ctx_book.fatal:
            ctx_proposals = sum(
                1
                for item in ctx_book.items.values()
                if item.get("kind") == "context_proposal"
                and ctx_book.status(item) in ("proposed", "needs_review")
            )
            ctx_legacy_spec = personalization_api.count_legacy_spec_skills(ctx_book)
            usage = personalization_api.read_context_usage(vault_root)
            ctx_dead_skills = len(personalization_api.compute_dead_context_skills(ctx_book, usage))
    except (OSError, ValueError):
        ctx_proposals = ctx_legacy_spec = ctx_dead_skills = 0

    gl_inbox = gl_backlog = gl_stale = 0
    try:
        resolver = personalization_api.make_vault_scope_resolver(vault_root)
        gl_book = personalization_api.load_glossary(vault_root, scope_resolver=resolver, require_scopes=False, use_lock=False)
        if gl_book.initialized and not gl_book.fatal:
            p_counts = personalization_api.compute_glossary_proposal_counts(
                personalization_api.collect_glossary_proposal_rows(gl_book)
            )
            gl_inbox = int(p_counts["inbox"])
            gl_backlog = int(p_counts["backlog"])
            gl_stale = int(p_counts["stale"])
    except (OSError, ValueError):
        gl_inbox = gl_backlog = gl_stale = 0

    pending_triage = len(glossary_triage.pending_glossary_triage_drafts(vault_root))
    pending_migration = len(skill_migration.pending_skill_migration_drafts(vault_root))
    return {
        "contextProposals": ctx_proposals,
        "contextProposalLimit": int(personalization_api.MAX_OPEN_PROPOSALS),
        "contextLegacySpecCount": ctx_legacy_spec,
        "contextDeadSkillsCount": ctx_dead_skills,
        "pendingSkillMigrationDrafts": pending_migration,
        "lastInteractiveSkillOp": _latest_active_interactive_skill_op(vault_root),
        "glossaryInbox": gl_inbox,
        "glossaryBacklog": gl_backlog,
        "glossaryStale": gl_stale,
        "pendingGlossaryTriageDrafts": pending_triage,
        "lastAutoArchive": _latest_active_op_by_command(vault_root, "glossary.auto_archive"),
        "lastAgentReject": _latest_active_op_by_command(vault_root, "glossary.reject_proposed"),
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
    personalization_summary = _personalization_attention(vault_root)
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
        "personalization": personalization_summary,
    }
    # Positive counts in a partial section represent confirmed observations only.
    for field in incomplete:
        if result.get(field) == 0:
            result[field] = None
    return result
