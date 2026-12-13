"""MCP tool handlers for plans, Gantt timelines, tasks, and OKRs."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import mcp_budgets, mcp_compact, mcp_plan_budgets
from ...core import api as core
from ..cli import project_activity_cli
from .mcp_okr_tools import tool_okr_manage as tool_okr_manage
from .mcp_planning_common import call_close_with_cascade, int_arg, resolve_plan_id
from .mcp_schemas import int_param, optional_bool, optional_str, pick_id, require_bool, require_str
from .mcp_task_tools import tool_task_manage as tool_task_manage
from ...okr import api as okr_api
from ...planning.api import (
    Cycles,
    Gantt,
    GanttFeedback,
    OffplanGantt,
    Planning,
    outline,
    plan_list,
    plan_summary,
    set_parent,
    set_scope,
)
from ...projects import api as projects_api

__all__ = ["tool_plan_gantt", "tool_task_manage", "tool_okr_manage"]


def plan_gantt_tree(root: Path, args: dict[str, Any], *, limit: int, offset: int) -> dict[str, Any]:
    plan_id = resolve_plan_id(root, args, "id", "plan_id")
    result_id = optional_str(args, "result_id")
    board = okr_api.KeyResults(root).board(plan_id)
    entries = outline(board)
    if result_id is not None:
        entries = [e for e in entries if e["resultId"] == result_id]
        if not entries:
            raise ValueError("Результат не найден в этом плане.")
    page = core.page(entries, limit, offset)
    for row in page["items"]:
        core.clip_fields(row, ("title",))
    return {"plan": plan_id, "revision": board["plan"]["revision"], "historical": board["historical"], **page}


def plan_gantt_activity(
    root: Path,
    action: str,
    args: dict[str, Any],
    *,
    limit: int,
    offset: int,
    compact: bool,
    max_chars: int | None,
) -> dict[str, Any]:
    budget = max_chars if max_chars is not None else mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS
    if action == "activity":
        view = optional_str(args, "view") or "projects"
        if view not in ("projects", "plans", "unassigned"):
            raise ValueError("Activity view must be 'projects', 'plans', or 'unassigned'.")
        proxy = SimpleNamespace(
            view=view,
            direction=optional_str(args, "direction"),
            project=optional_str(args, "project_id"),
            plan=optional_str(args, "plan_id"),
            match=optional_str(args, "match") or "",
            limit=limit,
            offset=offset,
        )
        return {
            **project_activity_cli.activity_page(projects_api.ProjectActivity(root).catalog(), proxy),
            "limit": limit,
            "offset": offset,
        }
    if action == "unpackaged_activity":
        res = projects_api.unpackaged_activity(
            root,
            start=optional_str(args, "start"),
            end=optional_str(args, "end"),
            direction=optional_str(args, "direction"),
            plan_id=optional_str(args, "plan_id") or optional_str(args, "id"),
            limit=None if compact else limit,
            offset=0 if compact else offset,
        )
        if compact:
            return mcp_plan_budgets.budget_unpackaged_activity(res, max_chars=budget, limit=limit, offset=offset)
        return res
    if action == "offplan_gantt":
        offplan_res: dict[str, Any] = OffplanGantt(root).view(
            direction=optional_str(args, "direction"),
            include_standalone=optional_bool(args, "include_standalone", False),
            include_completed=optional_bool(args, "include_completed", False),
        )
        if compact:
            return mcp_plan_budgets.budget_offplan(
                offplan_res, limit=limit if "limit" in args else None, offset=offset, max_chars=budget,
            )
        return offplan_res
    suggestions = projects_api.work_suggestions(
        root,
        start=optional_str(args, "start"),
        end=optional_str(args, "end"),
        direction=optional_str(args, "direction"),
        plan_id=optional_str(args, "plan_id") or optional_str(args, "id"),
        limit=None,
    )
    return mcp_plan_budgets.budget_work_suggestions(
        suggestions, max_chars=budget if compact else max_chars, limit=limit, offset=offset, compact=compact,
    )


def _plan_view(
    root: Path, args: dict[str, Any], *, limit: int, offset: int, compact: bool, max_chars: int | None,
) -> dict[str, Any]:
    budget = max_chars if max_chars is not None else mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS
    view: dict[str, Any] = Gantt(root).view(resolve_plan_id(root, args, "id", "plan_id"))
    selectors = ("direction", "objective_id", "result_id", "project_id", "limit",
                 "offset", "include_objectives", "objectives_offset")
    if compact or max_chars is not None or any(key in args for key in selectors):
        inc_obj = args.get("include_objectives")
        if inc_obj is not None and type(inc_obj) is not bool:
            raise ValueError("Parameter 'include_objectives' must be a boolean.")
        return mcp_plan_budgets.budget_plan_view(
            view,
            direction=optional_str(args, "direction"),
            objective_id=optional_str(args, "objective_id"),
            result_id=optional_str(args, "result_id"),
            project_id=optional_str(args, "project_id"),
            include_objectives=inc_obj,
            objectives_offset=int_param(args, "objectives_offset", None, minimum=0),
            limit=limit if compact or "limit" in args else None,
            offset=offset,
            compact=compact,
            max_chars=budget if compact else max_chars,
        )
    size = len(view["items"])
    return {**view, "pageSize": size, "totalMatching": size, "itemsTotal": size}


def _plan_summary(root: Path, args: dict[str, Any], *, budget: int) -> dict[str, Any]:
    result = plan_summary(
        root, resolve_plan_id(root, args, "id", "plan_id"),
        direction=optional_str(args, "direction"), objective_id=optional_str(args, "objective_id"),
        result_id=optional_str(args, "result_id"), project_id=optional_str(args, "project_id"),
        include_exclusions=optional_bool(args, "include_exclusions", False),
        limit=int_arg(args, "limit", 10, minimum=1, maximum=100), offset=int_arg(args, "offset", 0, minimum=0),
    )
    if "excludedWork" in result:
        page = result["excludedWork"]
        while len(page["items"]) > 1 and mcp_budgets.json_utf8_bytes(result) > budget:
            page["items"].pop()
            page.update(truncated=True, nextOffset=page["offset"] + len(page["items"]))
    # Keep every counter, filter and source identifier exact. Drop the least
    # common optional status labels first, recording how many are not shown.
    while mcp_budgets.json_utf8_bytes(result) > budget and result["taskStatuses"]:
        result["taskStatuses"].popitem()
        result["taskStatusesOmitted"] = result.get("taskStatusesOmitted", 0) + 1
    if mcp_budgets.json_utf8_bytes(result) > budget:
        result["title"] = mcp_compact.clip_text(result["title"], 64)
        if mcp_budgets.json_utf8_bytes(result) > budget:
            raise ValueError("max_chars is too small for the plan summary.")
    return result


def tool_plan_gantt(root: Path, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
    action = require_str(args, "action")
    default_lim = 20 if action == "view" else 10
    limit = int_arg(args, "limit", default_lim, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    compact = optional_bool(args, "compact", default_compact)
    max_chars = int_param(
        args,
        "max_chars",
        None,
        minimum=mcp_budgets.MIN_BUDGET_CHARS,
        maximum=mcp_budgets.MAX_BUDGET_CHARS,
    )
    budget = max_chars if max_chars is not None else mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS
    if action == "list":
        query = core.normalize((optional_str(args, "match") or "").strip())
        counts = optional_bool(args, "include_counts", False)
        status = optional_str(args, "status")
        rows = plan_list(root, status=status, include_counts=counts)
        page = core.page((item for item in rows if query in core.normalize(item["title"])), limit, offset)
        for item in page["items"]:
            core.clip_fields(item, ("title",))
        if counts or status is not None:
            return mcp_plan_budgets.budget_paged_list(page, offset=offset, max_chars=budget)
        return page
    if action == "summary":
        return _plan_summary(root, args, budget=budget)
    if action == "view":
        return _plan_view(root, args, limit=limit, offset=offset, compact=compact, max_chars=max_chars)
    if action == "project_gantt":
        proj_view: dict[str, Any] = projects_api.ProjectGantt(root).view(pick_id(args, "id", "project_id"))
        if compact:
            compacted_proj: dict[str, Any] = mcp_compact.compact_project_gantt(proj_view)
            rows = compacted_proj.get("items", [])
            compacted_proj.update(items=rows[offset:offset+limit], total=len(rows), truncated=offset+limit < len(rows))
            if compacted_proj["truncated"]:
                compacted_proj["nextOffset"] = offset+limit
            return mcp_plan_budgets.budget_paged_list(compacted_proj, offset=offset, max_chars=budget)
        return proj_view
    if action == "create":
        plan = Planning(root).create_plan(
            require_str(args, "title"),
            request_id=optional_str(args, "request_id"),
        )
        return {k: plan[k] for k in ("id", "title", "path", "revision")}
    if action == "set_project":
        plan_id = pick_id(args, "id", "plan_id")
        project_id = require_str(args, "project_id")
        revision = require_str(args, "revision")
        actor = optional_str(args, "actor") or "ai"
        membership = projects_api.ProjectMembership(root)
        task_id = optional_str(args, "task_id")
        if task_id is not None and ("kr_id" in args or "kr_revision" in args):
            raise ValueError("Choose either a project KR link or a task.")
        if task_id is not None:
            added_task: dict[str, Any] = membership.add_task(plan_id, project_id, task_id, revision=revision, actor=actor)
            return added_task
        set_out: dict[str, Any] = membership.set(
            plan_id,
            project_id,
            present=require_bool(args, "present"),
            revision=revision,
            actor=actor,
            kr_id=require_str(args, "kr_id") if "kr_id" in args else None,
            kr_revision=require_str(args, "kr_revision") if "kr_revision" in args else None,
        )
        return set_out
    if action == "close_preview":
        preview_out: dict[str, Any] = Cycles(root).preview(pick_id(args, "id", "plan_id"))
        return preview_out
    if action == "close_apply":
        close_out: dict[str, Any] = Cycles(root).close(
            pick_id(args, "id", "plan_id"),
            require_str(args, "revision"),
        )
        return close_out
    if action == "feedback":
        feedback_plan_id = optional_str(args, "plan_id") or optional_str(args, "id")
        fb_page = core.page(GanttFeedback(root).pending(feedback_plan_id), limit, offset)
        if compact or max_chars is not None:
            return mcp_plan_budgets.budget_paged_list(fb_page, offset=offset, max_chars=budget)
        return fb_page
    if action == "ack_feedback":
        ack_out: dict[str, Any] = GanttFeedback(root).acknowledge(
            require_str(args, "id"),
            require_str(args, "token"),
        )
        return ack_out
    if action == "tree":
        tree = plan_gantt_tree(root, args, limit=limit, offset=offset)
        if tree["truncated"]:
            tree["nextOffset"] = offset + len(tree["items"])
        return mcp_plan_budgets.budget_paged_list(tree, offset=offset, max_chars=budget) if compact else tree
    if action == "set_parent":
        if "parent_id" not in args:
            raise ValueError("Provide 'parent_id' (task ID or null to clear).")
        parent_id = require_str(args, "parent_id") if args["parent_id"] is not None else None
        parent_out: dict[str, Any] = set_parent(
            Planning(root),
            pick_id(args, "id", "plan_id"),
            require_str(args, "task_id"),
            parent_id,
            require_str(args, "revision"),
        )
        return parent_out
    if action == "set_scope":
        if "reason" not in args:
            raise ValueError("Provide 'reason' (exclusion reason string, or null to restore).")
        reason = require_str(args, "reason") if args["reason"] is not None else None
        scope_out: dict[str, Any] = set_scope(
            root,
            pick_id(args, "id", "plan_id"),
            require_str(args, "kind"),
            require_str(args, "row_id"),
            reason,
            require_str(args, "revision"),
        )
        return scope_out
    if action == "project_history":
        hist_out: dict[str, Any] = projects_api.ProjectFeedback(root).history(
            resolve_plan_id(root, args, "id", "plan_id"),
            pending=optional_bool(args, "pending", False),
            limit=limit,
            offset=offset,
        )
        return hist_out
    if action in ("activity", "unpackaged_activity", "offplan_gantt", "work_suggestions"):
        return plan_gantt_activity(
            root,
            action,
            args,
            limit=limit,
            offset=offset,
            compact=compact,
            max_chars=max_chars,
        )
    if action == "close_with_cascade":
        return call_close_with_cascade(root, args, default_kind="project")
    raise ValueError(f"Unsupported plan_gantt action '{action}'.")
