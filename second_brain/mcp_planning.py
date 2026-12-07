"""MCP tool handlers for plans, Gantt timelines, tasks, and OKRs."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import (
    brief,
    cycles,
    direction_analytics,
    gantt,
    gantt_feedback,
    mcp_compact,
    offplan_gantt,
    plan_scope,
    plan_tree_core,
    planning,
    project_activity,
    project_feedback,
    project_gantt,
    project_membership,
    text_utils,
)
from .interfaces.cli import project_activity_cli
from .mcp_okr_tools import tool_okr_manage as tool_okr_manage
from .mcp_planning_common import call_close_with_cascade, int_arg, resolve_plan_id
from .mcp_schemas import optional_bool, optional_str, pick_id, require_bool, require_str
from .mcp_task_tools import tool_task_manage as tool_task_manage
from .okr import api as okr_api

__all__ = ["tool_plan_gantt", "tool_task_manage", "tool_okr_manage"]


def plan_gantt_tree(root: Path, args: dict[str, Any], *, limit: int, offset: int) -> dict[str, Any]:
    plan_id = resolve_plan_id(root, args, "id", "plan_id")
    result_id = optional_str(args, "result_id")
    board = okr_api.KeyResults(root).board(plan_id)
    entries = plan_tree_core.outline(board)
    if result_id is not None:
        entries = [e for e in entries if e["resultId"] == result_id]
        if not entries:
            raise ValueError("Результат не найден в этом плане.")
    page = brief.page(entries, limit, offset)
    for row in page["items"]:
        brief.clip_fields(row, ("title",))
    return {"plan": plan_id, "revision": board["plan"]["revision"], "historical": board["historical"], **page}


def plan_gantt_activity(
    root: Path,
    action: str,
    args: dict[str, Any],
    *,
    limit: int,
    offset: int,
    compact: bool,
) -> dict[str, Any]:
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
            **project_activity_cli.activity_page(project_activity.ProjectActivity(root).catalog(), proxy),
            "limit": limit,
            "offset": offset,
        }
    if action == "unpackaged_activity":
        res = direction_analytics.unpackaged_activity(
            root,
            start=optional_str(args, "start"),
            end=optional_str(args, "end"),
            direction=optional_str(args, "direction"),
            plan_id=optional_str(args, "plan_id") or optional_str(args, "id"),
            limit=limit,
            offset=offset,
        )
        if compact:
            compacted_unpackaged: dict[str, Any] = mcp_compact.compact_unpackaged_activity(res)
            return compacted_unpackaged
        return res
    if action == "offplan_gantt":
        offplan_res: dict[str, Any] = offplan_gantt.OffplanGantt(root).view(
            direction=optional_str(args, "direction"),
            include_standalone=optional_bool(args, "include_standalone", False),
            include_completed=optional_bool(args, "include_completed", False),
        )
        if compact:
            compacted_offplan: dict[str, Any] = mcp_compact.compact_offplan_gantt(offplan_res)
            return compacted_offplan
        return offplan_res
    suggestions = direction_analytics.work_suggestions(
        root,
        start=optional_str(args, "start"),
        end=optional_str(args, "end"),
        direction=optional_str(args, "direction"),
        plan_id=optional_str(args, "plan_id") or optional_str(args, "id"),
        limit=limit,
    )
    if compact:
        compacted_suggestions: dict[str, Any] = mcp_compact.compact_work_suggestions(suggestions)
        return compacted_suggestions
    return suggestions


def tool_plan_gantt(root: Path, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
    action = require_str(args, "action")
    limit = int_arg(args, "limit", 10, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    compact = optional_bool(args, "compact", default_compact)
    if action == "list":
        query = text_utils.normalize((optional_str(args, "match") or "").strip())
        rows = planning.Planning(root).plans()
        page = brief.page((item for item in rows if query in text_utils.normalize(item["title"])), limit, offset)
        for item in page["items"]:
            brief.clip_fields(item, ("title",))
        return page
    if action == "view":
        view: dict[str, Any] = gantt.Gantt(root).view(resolve_plan_id(root, args, "id", "plan_id"))
        if compact:
            compacted_view: dict[str, Any] = mcp_compact.compact_plan_view(view)
            return compacted_view
        return view
    if action == "project_gantt":
        proj_view: dict[str, Any] = project_gantt.ProjectGantt(root).view(pick_id(args, "id", "project_id"))
        if compact:
            compacted_proj: dict[str, Any] = mcp_compact.compact_project_gantt(proj_view)
            return compacted_proj
        return proj_view
    if action == "create":
        plan = planning.Planning(root).create_plan(
            require_str(args, "title"),
            request_id=optional_str(args, "request_id"),
        )
        return {k: plan[k] for k in ("id", "title", "path", "revision")}
    if action == "set_project":
        plan_id = pick_id(args, "id", "plan_id")
        project_id = require_str(args, "project_id")
        revision = require_str(args, "revision")
        actor = optional_str(args, "actor") or "ai"
        membership = project_membership.ProjectMembership(root)
        task_id = optional_str(args, "task_id")
        if task_id is not None:
            added_task: dict[str, Any] = membership.add_task(plan_id, project_id, task_id, revision=revision, actor=actor)
            return added_task
        set_out: dict[str, Any] = membership.set(
            plan_id,
            project_id,
            present=require_bool(args, "present"),
            revision=revision,
            actor=actor,
        )
        return set_out
    if action == "close_preview":
        preview_out: dict[str, Any] = cycles.Cycles(root).preview(pick_id(args, "id", "plan_id"))
        return preview_out
    if action == "close_apply":
        close_out: dict[str, Any] = cycles.Cycles(root).close(
            pick_id(args, "id", "plan_id"),
            require_str(args, "revision"),
        )
        return close_out
    if action == "feedback":
        feedback_plan_id = optional_str(args, "plan_id") or optional_str(args, "id")
        return brief.page(gantt_feedback.GanttFeedback(root).pending(feedback_plan_id), limit, offset)
    if action == "ack_feedback":
        ack_out: dict[str, Any] = gantt_feedback.GanttFeedback(root).acknowledge(
            require_str(args, "id"),
            require_str(args, "token"),
        )
        return ack_out
    if action == "tree":
        return plan_gantt_tree(root, args, limit=limit, offset=offset)
    if action == "set_parent":
        if "parent_id" not in args:
            raise ValueError("Provide 'parent_id' (task ID or null to clear).")
        parent_id = require_str(args, "parent_id") if args["parent_id"] is not None else None
        parent_out: dict[str, Any] = plan_tree_core.set_parent(
            planning.Planning(root),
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
        scope_out: dict[str, Any] = plan_scope.set_scope(
            root,
            pick_id(args, "id", "plan_id"),
            require_str(args, "kind"),
            require_str(args, "row_id"),
            reason,
            require_str(args, "revision"),
        )
        return scope_out
    if action == "project_history":
        hist_out: dict[str, Any] = project_feedback.ProjectFeedback(root).history(
            resolve_plan_id(root, args, "id", "plan_id"),
            pending=optional_bool(args, "pending", False),
            limit=limit,
            offset=offset,
        )
        return hist_out
    if action in ("activity", "unpackaged_activity", "offplan_gantt", "work_suggestions"):
        return plan_gantt_activity(root, action, args, limit=limit, offset=offset, compact=compact)
    if action == "close_with_cascade":
        return call_close_with_cascade(root, args, default_kind="project")
    raise ValueError(f"Unsupported plan_gantt action '{action}'.")
