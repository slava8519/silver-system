"""MCP tool handlers for plans, Gantt timelines, tasks, and OKRs."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import mcp_budgets, mcp_plan_budgets, mcp_plan_report
from ...core import api as core
from ..cli import project_activity_cli
from .mcp_okr_tools import okr_activity_action, plan_gantt_tree, tool_okr_manage as tool_okr_manage
from .mcp_planning_common import call_close_with_cascade, int_arg, resolve_plan_id
from .mcp_schemas import int_param, optional_bool, optional_str, pick_id, require_bool, require_str
from .mcp_task_tools import tool_task_manage as tool_task_manage
from ...planning.api import (
    Cycles,
    Gantt,
    GanttFeedback,
    OffplanGantt,
    Planning,
    plan_list,
    plan_summary,
    change_membership,
    plan_edit,
    transfer_result,
)
from ...projects import api as projects_api
from ...vault import api as vault_api

__all__ = ["tool_plan_gantt", "tool_task_manage", "tool_okr_manage"]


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
    if action == "offplan_gantt":
        offplan_res: dict[str, Any] = OffplanGantt(root).view(
            direction=optional_str(args, "direction"),
            include_standalone=optional_bool(args, "include_standalone", False),
            include_completed=optional_bool(args, "include_completed", False),
        )
        return mcp_plan_budgets.budget_offplan(
            offplan_res, limit=limit if "limit" in args else None, offset=offset,
            compact=compact, max_chars=max_chars,
        )
    return okr_activity_action(root, action, args, limit=limit, offset=offset, compact=compact, max_chars=max_chars)


def _plan_view(
    root: Path, args: dict[str, Any], *, limit: int, offset: int, compact: bool, max_chars: int | None,
) -> dict[str, Any]:
    # Measurements have dedicated scope and paging via plan_read(metrics).
    view: dict[str, Any] = Gantt(root).view(
        resolve_plan_id(root, args, "id", "plan_id"),
        include_metrics=False,
        as_of=optional_str(args, "as_of"),
    )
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
            max_chars=max_chars,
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
        result["title"] = mcp_plan_budgets.clip_text(result["title"], 64)
        if mcp_budgets.json_utf8_bytes(result) > budget:
            raise ValueError("max_chars is too small for the plan summary.")
    return result


def _plan_gantt_transfer(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    if "id" in args and "plan_id" in args and args["id"] != args["plan_id"]:
        raise ValueError("Provide only one source plan ID.")
    if "token" in args and optional_bool(args, "dry_run", False):
        raise ValueError("Omit token for dry_run.")
    actor = optional_str(args, "actor") or "ai"
    if actor != "ai":
        raise ValueError("Use the dashboard for manual decisions.")
    sources = args.get("sources")
    if not isinstance(sources, list):
        raise ValueError("Provide 'sources' as a list of source objects.")
    transferred: dict[str, Any] = transfer_result(
        root,
        pick_id(args, "id", "plan_id"),
        require_str(args, "result_id"),
        target_plan_id=require_str(args, "target_plan_id"),
        target_objective_id=require_str(args, "target_objective_id"),
        revision=require_str(args, "revision"),
        target_revision=require_str(args, "target_revision"),
        reason=require_str(args, "reason"),
        sources=sources,
        actor=actor,
        customer_decision=optional_bool(args, "customer_decision", False),
        due=optional_str(args, "due"),
        due_month=optional_str(args, "due_month"),
        due_quarter=optional_str(args, "due_quarter"),
        token=require_str(args, "token") if "token" in args else None,
    )
    return transferred


def _plan_lifecycle_action(root: Path, action: str, args: dict[str, Any]) -> dict[str, Any]:
    if action == "carryover":
        source_id = pick_id(args, "source_plan_id", "id", "plan_id")
        selection = args.get("selection")
        if selection is not None and (not isinstance(selection, list) or not all(isinstance(x, dict) for x in selection)):
            raise ValueError("Provide selection as a list of objective objects.")
        excl = args.get("exclude_task_statuses")
        if excl is not None and (not isinstance(excl, list) or not all(isinstance(x, str) for x in excl)):
            raise ValueError("Provide exclude_task_statuses as a list of status strings.")
        return vault_api.plan_carryover(
            root,
            source_id,
            period=require_str(args, "period"),
            title=optional_str(args, "title"),
            target_plan_id=optional_str(args, "target_plan_id"),
            selection=selection,
            exclude_task_statuses=excl,
            preview=optional_bool(args, "preview", False),
            token=optional_str(args, "token"),
            request_id=optional_str(args, "request_id"),
            actor=optional_str(args, "actor") or "ai",
            interface="mcp",
        )
    plan_id = pick_id(args, "id", "plan_id")
    if action == "activate":
        return vault_api.plan_activate(
            root,
            plan_id,
            revision=require_str(args, "revision"),
            request_id=require_str(args, "request_id"),
            as_of=optional_str(args, "as_of"),
            actor=optional_str(args, "actor") or "ai",
            interface="mcp",
        )
    if action == "delete":
        op = vault_api.archive_okr_card if optional_bool(args, "archive", False) else vault_api.delete_okr_card
        return op(
            root,
            plan_id,
            require_str(args, "revision"),
            preview=optional_bool(args, "preview", False),
            token=optional_str(args, "token"),
            actor=optional_str(args, "actor") or "ai",
            interface="mcp",
        )
    title = require_str(args, "title")
    preview = optional_bool(args, "preview", False)
    sync_fn = optional_bool(args, "sync_filename", False)
    period_kw: dict[str, Any] = {"period": optional_str(args, "period")} if "period" in args else {}
    return vault_api.plan_rename(
        root,
        plan_id,
        title=title,
        preview=preview,
        token=optional_str(args, "token"),
        revision=optional_str(args, "revision"),
        sync_filename=sync_fn,
        actor=optional_str(args, "actor") or "ai",
        interface="mcp",
        **period_kw,
    )


def _plan_edit_action(root: Path, action: str, args: dict[str, Any]) -> dict[str, Any]:
    if action == "set_scope":
        if "reason" not in args:
            raise ValueError("Provide 'reason' (a string or null to clear).")
        reason_val = require_str(args, "reason") if args["reason"] is not None else None
        return vault_api.plan_scope(
            root, pick_id(args, "id", "plan_id"), require_str(args, "revision"),
            kind=require_str(args, "kind"), row_id=require_str(args, "row_id"),
            reason=reason_val, preview=optional_bool(args, "dry_run", False),
            token=require_str(args, "token") if "token" in args else None,
            actor="ai", interface="mcp",
        )
    if "parent_id" not in args:
        raise ValueError("Provide 'parent_id' (a string or null to clear).")
    value = require_str(args, "parent_id") if args["parent_id"] is not None else None
    return plan_edit(
        root, action, pick_id(args, "id", "plan_id"), require_str(args, "revision"),
        task_id=require_str(args, "task_id"), parent_id=value,
        preview=optional_bool(args, "dry_run", False),
        token=require_str(args, "token") if "token" in args else None,
    )


def tool_plan_gantt(root: Path, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
    action = require_str(args, "action")
    if action in ("activate", "rename", "delete", "carryover"):
        return _plan_lifecycle_action(root, action, args)
    default_lim = 20 if action == "view" else 10
    limit = int_arg(args, "limit", default_lim, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    compact = optional_bool(args, "compact", default_compact)
    max_chars = int_param(
        args, "max_chars", None, minimum=mcp_budgets.MIN_BUDGET_CHARS, maximum=mcp_budgets.MAX_BUDGET_CHARS,
    )
    budget = max_chars if max_chars is not None else mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS
    page_budget = mcp_plan_budgets.page_budget(compact, max_chars)
    if action in ("metrics", "outcomes", "report", "set_metric", "set_outcome", "edit_report", "edit_brief", "save_report"):
        return mcp_plan_report.execute(root, args, action, limit=limit, offset=offset, budget=budget, compact=compact)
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
        if not compact and max_chars is None and not ("limit" in args or "offset" in args):
            return proj_view
        view = mcp_plan_budgets.compact_project_gantt(proj_view) if compact else proj_view
        page = core.page(view["items"], limit, offset)
        return mcp_plan_budgets.budget_paged_list(
            {**view, **page}, offset=offset, max_chars=page_budget,
        )
    if action == "create":
        plan = Planning(root).create_plan(
            require_str(args, "title"),
            period=optional_str(args, "period"),
            start=optional_str(args, "start"),
            end=optional_str(args, "end"),
            status=optional_str(args, "status"),
            request_id=optional_str(args, "request_id"),
        )
        return {
            k: plan[k]
            for k in ("id", "title", "path", "revision", "status", "period", "start", "end")
            if k in plan
        }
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
        return vault_api.plan_close(
            root,
            pick_id(args, "id", "plan_id"),
            require_str(args, "revision"),
            actor=optional_str(args, "actor") or "ai",
            interface="mcp",
        )
    if action == "feedback":
        feedback_plan_id = optional_str(args, "plan_id") or optional_str(args, "id")
        fb_page = core.page(GanttFeedback(root).pending(feedback_plan_id), limit, offset)
        return mcp_plan_budgets.budget_paged_list(fb_page, offset=offset, max_chars=page_budget)
    if action == "ack_feedback":
        ack_out: dict[str, Any] = GanttFeedback(root).acknowledge(
            require_str(args, "id"),
            require_str(args, "token"),
        )
        return ack_out
    if action == "tree":
        tree = plan_gantt_tree(root, args, limit=limit, offset=offset)
        return mcp_plan_budgets.budget_paged_list(tree, offset=offset, max_chars=page_budget)
    if action == "remove_task":
        if args.keys() - {"action", "id", "plan_id", "task_id", "revision", "target_plan_id", "target_revision",
                          "token", "dry_run", "compact"}:
            raise ValueError("Use plan_id, task_id, revision and optionally target_plan_id and target_revision.")
        if "id" in args and "plan_id" in args and args["id"] != args["plan_id"]:
            raise ValueError("Provide only one source plan ID.")
        if "token" in args and optional_bool(args, "dry_run", False):
            raise ValueError("Omit token for dry_run.")
        return change_membership(
            root, pick_id(args, "id", "plan_id"), require_str(args, "task_id"),
            revision=require_str(args, "revision"), present=False,
            target_plan_id=require_str(args, "target_plan_id") if "target_plan_id" in args else None,
            target_revision=require_str(args, "target_revision") if "target_revision" in args else None,
            token=require_str(args, "token") if "token" in args else None,
        )
    if action in ("set_scope", "set_parent"):
        return _plan_edit_action(root, action, args)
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
    if action == "gantt_transfer":
        return _plan_gantt_transfer(root, args)
    if action == "close_with_cascade":
        return call_close_with_cascade(root, args, default_kind="project")
    raise ValueError(f"Unsupported plan_gantt action '{action}'.")
