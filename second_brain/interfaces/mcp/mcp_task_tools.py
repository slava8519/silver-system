"""MCP task and schedule operations for plan_read and task_manage."""

from __future__ import annotations

from pathlib import Path
from typing import Any, TypedDict

from ...core import api as core
from . import mcp_budgets, mcp_plan_budgets
from .mcp_arguments import TASK_PLAN_HINT, task_card_has_plan
from .mcp_planning_common import call_close_with_cascade, change_revision, int_arg, resolve_plan_id
from .mcp_schemas import int_param, optional_bool, optional_str, pick_id, require_str
from ...okr import api as okr_api
from ...planning.api import (
    Deadlines,
    Dependencies,
    Gantt,
    GanttGroups,
    ManualForecastProtectedError,
    Planning,
    Schedule,
    date_entries,
    date_event,
    dated_change,
    plan_readiness,
    resolved_history,
    task_date_history,
    work_events as gantt_work_events,
)
from ...projects import api as cascade_close
from ...vault import api as vault_api


def task_list(root: Path, args: dict[str, Any], *, limit: int, offset: int) -> dict[str, Any]:
    plan_svc = Planning(root)
    project_id = optional_str(args, "project")
    direction_id = optional_str(args, "direction")
    query = core.normalize((optional_str(args, "match") or "").strip())
    rows = (
        item
        for item in plan_svc.tasks()
        if (not project_id or item["project"] == project_id)
        and (not direction_id or item["direction"] == direction_id)
        and query in core.normalize(item["title"])
    )
    page = core.page(rows, limit, offset)
    for item in page["items"]:
        core.clip_fields(item, ("title",))
        item.pop("revision", None)
    return page


def _date_field(args: dict[str, Any]) -> str:
    field = optional_str(args, "field")
    if field is None:
        return "due"
    if field not in ("start", "baseline", "due", "forecast", "completed", "all"):
        raise ValueError("History field must be 'start', 'baseline', 'due', 'forecast', 'completed' or 'all'.")
    return field


def _task_state_path(root: Path, task_id: str) -> str:
    return core.state_path(root, "task", task_id).relative_to(root).as_posix()


def task_history(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    """Read newest changes first within each field, resolving only paged evidence."""
    allowed = {"action", "task_id", "id", "field", "limit", "offset", "max_chars", "compact", "history_offsets", "as_of"}
    if set(args) - allowed:
        raise ValueError("Unexpected parameter for task_history.")
    optional_bool(args, "compact")  # Both modes preserve complete events within the byte budget.
    task_id = pick_id(args, "task_id", "id")
    if any(optional_str(args, key) not in (None, task_id) for key in ("task_id", "id")):
        raise ValueError("Specify a single task ID for task_history.")
    field = _date_field(args)
    limit = int_arg(args, "limit", 10, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    budget = int_arg(args, "max_chars", mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS,
                     minimum=mcp_budgets.MIN_BUDGET_CHARS, maximum=mcp_budgets.MAX_BUDGET_CHARS)
    if field == "all":
        if "history_offsets" in args and not isinstance(args["history_offsets"], dict):
            raise ValueError("Provide history_offsets as an object.")
        return task_date_history(root, task_id, limit=limit, offset=offset, history_offsets=args.get("history_offsets"),
                                 as_of=require_str(args, "as_of") if "as_of" in args else None, max_bytes=budget)
    if "history_offsets" in args or "as_of" in args:
        raise ValueError("Use field='all' for history_offsets and as_of.")
    planning = Planning(root)
    with core.vault_lock(planning.root, write=False):
        path, _, record, _ = planning.find("task", task_id)
        relative = path.relative_to(planning.root).as_posix()
        state = _task_state_path(planning.root, task_id)
        events = date_entries(planning.root, record, relative, field)
        end = max(0, len(events) - offset)
        start = max(0, end - limit)
        selected = reversed(events[start:end])
        rows = selected if field == "due" else resolved_history(planning.root, selected)
        header = {
            "id": task_id, "path": relative, "taskRevision": record["revision"],
            "field": field, "current": record.get(field),
        }
        if field in record["field_lines"]:
            header["currentLine"] = record["field_lines"][field]
        return mcp_plan_budgets.budget_rows(
            header, (date_event(entry, state) for entry in rows),
            total=len(events), offset=offset, requested=end - start, max_chars=budget,
        )


def _task_detail(root: Path, task_id: str, *, all_entries: bool, history_field: str) -> dict[str, Any]:
    """Keep Gantt edits, agreed dates and forecast/completion events separate."""
    deadlines = Deadlines(root)
    with core.vault_lock(deadlines.root, write=False):
        detail = Gantt(deadlines.root).detail(task_id, all_entries=all_entries)
        due = deadlines.history(task_id)
        state = _task_state_path(deadlines.root, task_id)
        detail["scheduleHistory"] = [dated_change(deadlines.root, event, state) for event in detail["scheduleHistory"]]
        detail["dueHistory"] = [dated_change(deadlines.root, event, state) for event in reversed(due[-8:])]
    detail["dueHistoryTotal"] = len(due)
    detail["historyHint"] = {
        "tool": "plan_read",
        "arguments": {"action": "task_history", "task_id": task_id, "field": history_field},
        "scheduleFields": ["forecast", "completed"],
    }
    return detail


def task_show(
    root: Path,
    args: dict[str, Any],
    *,
    limit: int,
    offset: int,
    compact: bool = False,
    max_chars: int | None = None,
) -> dict[str, Any]:
    row_id = pick_id(args, "id", "task_id")
    kind = optional_str(args, "kind") or "task"
    manual = optional_bool(args, "manual", False)
    changes = optional_bool(args, "changes", False)
    work_events = optional_bool(args, "work_events", False)
    budget = max_chars if max_chars is not None else mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS
    history = optional_bool(args, "history", False)
    if kind == "task":
        if work_events:
            if changes or manual or history:
                raise ValueError("Read initiative work_events separately from its own journal.")
            context = gantt_work_events(
                root, require_str(args, "plan_id"), "initiative", row_id, limit=limit, offset=offset,
            )
            return mcp_plan_budgets.budget_paged_list(context, offset=offset, max_chars=budget)
        if task_card_has_plan(args):
            raise ValueError(TASK_PLAN_HINT)
        if changes:
            raise ValueError("Invalid argument changes for a task. Use task_history for date changes.")
        paged = compact or max_chars is not None or "limit" in args or "offset" in args
        row = _task_detail(root, row_id, all_entries=paged or manual,
                           history_field=_date_field(args) if history else "due")
        if not manual:
            if compact:
                return mcp_plan_budgets.budget_task_show(row, limit=limit, offset=offset, max_chars=budget)
            if not paged:
                return row
            # all_entries can append deletion markers reserved for manual review.
            end = min(offset + limit, row["latestTotal"])
            page = {**row, "latest": row["latest"][offset:end], "offset": offset, "truncated": end < row["latestTotal"]}
            return mcp_plan_budgets.budget_paged_list(page, list_key="latest", offset=offset, max_chars=max_chars)
        entries = (e for e in row["latest"] if e["manual"])
        page = core.page(entries, limit, offset)
        manual_out: dict[str, Any] = {
            **{
                k: row[k]
                for k in (
                    "id",
                    "title",
                    "kind",
                    "revision",
                    "path",
                    "start",
                    "due",
                    "forecast",
                    "completed",
                    "brief",
                    "baseline",
                    "baselineLine",
                    "readiness",
                    "dueHistoryTotal",
                    "scheduleHistoryTotal",
                    "historyHint",
                )
                if k in row
            },
            "latest": page["items"],
            "latestTotal": page["total"],
            "truncated": page["truncated"],
        }
        return mcp_plan_budgets.budget_paged_list(
            manual_out, list_key="latest", offset=offset, max_chars=mcp_plan_budgets.page_budget(compact, max_chars),
        )
    if kind in ("plan", "objective", "key_result", "group"):
        plan_id = optional_str(args, "plan_id") if kind == "key_result" else require_str(args, "plan_id")
        if sum(bool(flag) for flag in (manual, changes, work_events)) > 1:
            raise ValueError("Specify at most one of 'manual', 'changes', or 'work_events'.")
        if work_events:
            events_out: dict[str, Any] = gantt_work_events(
                root, plan_id, kind, row_id, limit=limit, offset=offset
            )
            return events_out
        if changes:
            history_out: dict[str, Any] = GanttGroups(root).history(
                plan_id, kind, row_id, limit=limit, offset=offset
            )
            return history_out
        group_detail: dict[str, Any] = GanttGroups(root).detail(
            plan_id, kind, row_id, limit=limit, offset=offset, manual=manual
        )
        return group_detail
    raise ValueError("Show kind must be 'task', 'plan', 'objective', 'key_result', or 'group'.")


class ScheduleEvidence(TypedDict):
    actor: str
    reason: str | None
    sources: list[dict[str, Any]] | None
    owner_confirmed: bool


def task_schedule(root: Path, args: dict[str, Any], *, limit: int, offset: int) -> dict[str, Any]:
    task_id = pick_id(args, "id", "task_id")
    field = optional_str(args, "field")
    if "correction" in args and field != "due":
        raise ValueError("Only an agreed date (field=due) accepts correction.")
    if optional_bool(args, "history", False):
        if field in ("start", "baseline"):
            return task_history(root, {"id": task_id, "field": field, "limit": limit, "offset": offset})
        # Preserve the older combined forecast/completion stream for task_manage.
        service = Deadlines(root) if field == "due" else Schedule(root)
        with core.vault_lock(service.root, write=False):
            page = core.page(reversed(service.history(task_id)), limit, offset)
            state = _task_state_path(service.root, task_id)
        page["items"] = [date_event(event, state) for event in page["items"]]
        return page
    if field is None:
        row = Planning(root).task(task_id)
        return {
            k: row[k]
            for k in (
                "id",
                "title",
                "path",
                "start",
                "startLine",
                "baseline",
                "baselineLine",
                "due",
                "dueLine",
                "forecast",
                "forecastLine",
                "completed",
                "completedLine",
            )
            if k in row
        }
    if "value" not in args:
        raise ValueError("Provide 'value' (YYYY-MM-DD or null) to preview or apply a date change.")
    revision = optional_str(args, "revision")
    if field == "due":
        if args.get("sources") or args.get("source"):
            raise ValueError("Для согласованного срока укажите основание в reason. Прогноз задаётся отдельно.")
        deadlines = Deadlines(root)
        reason, correction = optional_str(args, "reason"), optional_bool(args, "correction")
        due_result: dict[str, Any] = (
            deadlines.apply(task_id, args["value"], revision, reason=reason, correction=correction)
            if revision is not None
            else deadlines.preview(task_id, args["value"], reason=reason, correction=correction)
        )
        return due_result
    if field in ("start", "baseline", "forecast", "completed"):
        if field in ("start", "baseline", "forecast") and optional_str(args, "actor") not in (None, "ai"):
            raise ValueError("Use actor='ai' for planned dates and forecasts through MCP. Manual edits belong in the Gantt editor.")
        if args.get("source"):
            raise ValueError("Для изменения даты передайте список sources.")
        svc = Schedule(root)
        date_basis = args.get("date_basis")
        if date_basis is not None and not isinstance(date_basis, dict):
            raise ValueError("Parameter 'date_basis' must be an object.")
        evidence: ScheduleEvidence = {
            "actor": optional_str(args, "actor") or "ai",
            "reason": optional_str(args, "reason"),
            "sources": args.get("sources"),
            "owner_confirmed": optional_bool(args, "owner_confirmed", False),
        }
        sched_result: dict[str, Any] = (
            svc.apply(task_id, field, args["value"], revision, date_basis=date_basis, **evidence)
            if revision is not None
            else svc.preview(task_id, field, args["value"], date_basis=date_basis, **evidence)
        )
        return sched_result
    raise ValueError("Schedule field must be 'start', 'baseline', 'due', 'forecast', or 'completed'.")


def task_dependency(root: Path, args: dict[str, Any], *, limit: int, offset: int) -> dict[str, Any]:
    task_id = pick_id(args, "id", "task_id")
    svc = Dependencies(root)
    if optional_bool(args, "history", False):
        return core.page(reversed(svc.history(task_id)), limit, offset)
    predecessor = optional_str(args, "predecessor")
    if predecessor is not None:
        linked: dict[str, Any] = svc.link(
            task_id,
            predecessor,
            remove=optional_bool(args, "remove", False),
            actor=optional_str(args, "actor") or "ai",
            revision=change_revision(args),
        )
        return linked
    links_out: dict[str, Any] = svc.links(task_id)
    return links_out


def task_readiness(
    root: Path,
    args: dict[str, Any],
    *,
    limit: int,
    offset: int,
    compact: bool = False,
    max_chars: int | None = None,
) -> dict[str, Any]:
    plan_id = optional_str(args, "plan_id")
    has_task = bool(optional_str(args, "id") or optional_str(args, "task_id"))
    if (plan_id is not None or not has_task) and "value" not in args:
        resolved_plan = resolve_plan_id(root, args, "plan_id")
        plan_out: dict[str, Any] = plan_readiness(
            root,
            resolved_plan,
            review_on=optional_str(args, "review_on"),
            candidates=optional_bool(args, "candidates", False),
            limit=limit,
            offset=offset,
        )
        return mcp_plan_budgets.budget_paged_list(
            plan_out, offset=offset, max_chars=mcp_plan_budgets.page_budget(compact, max_chars),
        )
    task_id = pick_id(args, "id", "task_id")
    svc = okr_api.Progress(root)
    if "value" not in args:
        readiness_out: dict[str, Any] = svc.readiness(task_id, limit=limit, offset=offset)
        return readiness_out
    sources = args.get("sources")
    if sources is not None and (not isinstance(sources, list) or not all(isinstance(item, dict) for item in sources)):
        raise ValueError("Parameter 'sources' must be an array of objects.")
    req_id = optional_str(args, "request_id")
    updated: dict[str, Any] = vault_api.task_readiness(
        root,
        task_id,
        value=args["value"],
        date=require_str(args, "date"),
        kind=require_str(args, "kind"),
        revision=require_str(args, "revision"),
        actor=optional_str(args, "actor") or "ai",
        reason=optional_str(args, "reason"),
        source=args.get("source"),
        sources=sources,
        work_event_id=optional_str(args, "work_event_id"),
        owner_confirmed=optional_bool(args, "owner_confirmed", False),
        count=args.get("count"),
        request_id=req_id,
        interface="mcp",
    )
    if req_id is None:
        updated.pop("operation", None)
    return updated


def task_gantt_edit(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    row_id = pick_id(args, "id", "task_id")
    kind = optional_str(args, "kind") or "task"
    field = require_str(args, "field")
    if kind == "task" and field in ("start", "baseline"):
        raise ValueError("Use task_manage(action='schedule', id=ID, field=FIELD, value=DATE) without revision to preview.")
    actor = optional_str(args, "actor") or "ai"
    revision = require_str(args, "revision")
    data: dict[str, Any] = {"id": row_id, "field": field, "actor": actor, "revision": revision}
    if "text" in args and args["text"] is not None:
        data["text"] = args["text"]
    if "value" in args:
        data["value"] = args["value"]
    if "date" in args:
        data["date"] = args["date"]
    if "entry_id" in args and args["entry_id"] is not None:
        data["entryId"] = args["entry_id"]
    if "sources" in args and args["sources"] is not None:
        data["sources"] = args["sources"]
    if "entry_kind" in args and args["entry_kind"] is not None:
        data["entryKind"] = require_str(args, "entry_kind")
    if "date_basis" in args and args["date_basis"] is not None:
        if not isinstance(args["date_basis"], dict):
            raise ValueError("Parameter 'date_basis' must be an object.")
        data["date_basis"] = args["date_basis"]
    if "reported_on" in args:
        data["reported_on"] = args["reported_on"]
    if "reported_basis" in args and args["reported_basis"] is not None:
        if not isinstance(args["reported_basis"], dict):
            raise ValueError("Parameter 'reported_basis' must be an object.")
        data["reported_basis"] = args["reported_basis"]
    accepted = optional_str(args, "accepted_manual_revision")
    if kind == "task":
        edited_task: dict[str, Any] = Gantt(root).edit(data, accepted_manual_revision=accepted)
        return edited_task
    edited_group: dict[str, Any] = GanttGroups(root).edit(
        optional_str(args, "plan_id") if kind == "key_result" else require_str(args, "plan_id"),
        kind,
        row_id,
        data,
        accepted_manual_revision=accepted,
    )
    return edited_group


def task_set_resolution(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    kind = optional_str(args, "kind") or "task"
    item_id = pick_id(args, "id", "task_id", "project")
    source = args.get("source")
    if source is not None and not isinstance(source, dict):
        raise ValueError("Parameter 'source' must be an object with 'path', 'line', and optional 'quote'.")
    return cascade_close.resolve_item(
        root,
        kind=kind,
        item_id=item_id,
        resolution=require_str(args, "resolution"),
        date=optional_str(args, "date"),
        reason=optional_str(args, "reason"),
        source=source,
        actor=optional_str(args, "actor") or "ai",
        owner_confirmed=optional_bool(args, "owner_confirmed", False),
        revision=change_revision(args),
    )


def tool_task_manage(root: Path, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
    action = require_str(args, "action")
    limit = int_arg(args, "limit", 10, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    compact = optional_bool(args, "compact", default_compact)
    max_chars = int_param(
        args,
        "max_chars",
        None,
        minimum=mcp_budgets.MIN_BUDGET_CHARS,
        maximum=mcp_budgets.MAX_BUDGET_CHARS,
    )
    if action == "list":
        listed = task_list(root, args, limit=limit, offset=offset)
        return mcp_plan_budgets.budget_paged_list(
            listed, offset=offset, max_chars=mcp_plan_budgets.page_budget(compact, max_chars),
        )
    if action == "show":
        return task_show(root, args, limit=limit, offset=offset, compact=compact, max_chars=max_chars)
    if action == "create":
        kind = optional_str(args, "kind") or "task"
        if kind not in ("task", "milestone"):
            raise ValueError("Task kind must be 'task' or 'milestone'.")
        created: dict[str, Any] = Planning(root).create_task(
            require_str(args, "title"),
            project=optional_str(args, "project"),
            direction=optional_str(args, "direction"),
            due=optional_str(args, "due"),
            request_id=optional_str(args, "request_id"),
            kind=kind,
        )
        return created
    if action == "add_to_plan":
        task_id = pick_id(args, "task_id", "id")
        plan = Planning(root).add_task(
            require_str(args, "plan_id"),
            task_id,
            expected_revision=change_revision(args),
        )
        return {k: plan[k] for k in ("id", "title", "path", "revision")} | {"taskId": task_id}
    if action == "schedule":
        return task_schedule(root, args, limit=limit, offset=offset)
    if action == "dependency":
        return task_dependency(root, args, limit=limit, offset=offset)
    if action == "scenario":
        task_id = pick_id(args, "id", "task_id")
        forecast = require_str(args, "forecast")
        revision = optional_str(args, "revision")
        if optional_str(args, "actor") not in (None, "ai"):
            raise ValueError("Use actor='ai' for forecast scenarios through MCP. Manual edits belong in the Gantt editor.")
        if optional_bool(args, "owner_confirmed", False):
            raise ValueError(
                "Forecast scenarios do not accept owner_confirmed; use task_manage(action='schedule', "
                "owner_confirmed=True, reason=...) per task or edit manually in the Gantt editor."
            )
        svc = Dependencies(root)
        try:
            scenario_out: dict[str, Any] = (
                svc.apply(task_id, forecast, revision, actor="ai")
                if revision is not None
                else svc.preview(task_id, forecast, actor="ai")
            )
        except ValueError as err:
            if isinstance(err, ManualForecastProtectedError) or getattr(err, "code", None) == "manual_forecast_protected":
                raise ValueError(
                    f"{err} Use task_manage(action='schedule', owner_confirmed=True, reason=...) "
                    "per task or edit manually in the Gantt editor."
                ) from None
            raise
        return scenario_out
    if action == "readiness":
        return task_readiness(root, args, limit=limit, offset=offset, compact=compact, max_chars=max_chars)
    if action == "gantt_edit":
        return task_gantt_edit(root, args)
    if action == "set_resolution":
        return task_set_resolution(root, args)
    if action == "close_with_cascade":
        return call_close_with_cascade(root, args, default_kind="task")
    raise ValueError(f"Unsupported task_manage action '{action}'.")
