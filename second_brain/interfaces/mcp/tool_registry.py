"""MCP tool handler dispatch table and read-only planning/OKR routing."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, cast

from . import (
    mcp_inbox_tools,
    mcp_ops_tools,
    mcp_people_tools,
    mcp_planning,
    mcp_record_tools,
    mcp_report_tools,
    mcp_task_tools,
    mcp_vault_tools,
)
from .mcp_schemas import optional_bool, require_str
from ...vault import api as vault_api


def tool_vault_overview(
    root: Path,
    args: dict[str, Any],
    *,
    server_diagnostics: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    return mcp_vault_tools.tool_vault_overview(
        root,
        args,
        server_diagnostics=server_diagnostics,
    )


def tool_record_get(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    return mcp_record_tools.tool_record_get(root, args)


def tool_inbox_manage(root: Path, args: dict[str, Any], *, lang: str) -> dict[str, Any]:
    return mcp_inbox_tools.tool_inbox_manage(root, args, lang=lang)


def tool_people_manage(
    root: Path,
    args: dict[str, Any],
    *,
    default_compact: bool = False,
) -> dict[str, Any]:
    return mcp_people_tools.tool_people_manage(root, args, default_compact=default_compact)


def tool_plan_gantt(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    return mcp_planning.tool_plan_gantt(root, args)


def tool_okr_manage(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    return mcp_planning.tool_okr_manage(root, args)


def _plan_read(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    if action != "task_history" and ("history_offsets" in args or args.get("field") == "all"):
        raise ValueError("history_offsets and field='all' apply only to task_history.")
    if "as_of" in args and action not in ("view", "report", "task_history", "metrics"):
        raise ValueError("as_of applies only to view, report, task_history, and metrics.")
    plan_actions = {
        "list",
        "summary",
        "view",
        "project_gantt",
        "offplan_gantt",
        "report",
        "metrics",
        "outcomes",
        "feedback",
        "tree",
        "project_history",
        "activity",
        "unpackaged_activity",
        "work_suggestions",
    }
    if action in plan_actions:
        return mcp_planning.tool_plan_gantt(root, args)
    if action == "task_list":
        if args.get("project_id"):
            if args.get("project") and args["project"] != args["project_id"]:
                raise ValueError("Provide one project ID for task_list.")
            args = {**args, "project": args["project_id"]}
        return mcp_planning.tool_task_manage(root, {**args, "action": "list"})
    if action == "task_history":
        return mcp_task_tools.task_history(root, args)
    if action == "task_show":
        return mcp_planning.tool_task_manage(root, {**args, "action": "show"})
    if action == "task_scenario":
        if "revision" in args or optional_bool(args, "apply", False):
            raise ValueError("Applying a forecast scenario is not allowed in plan_read; use task_manage.")
        clean = {k: v for k, v in args.items() if k not in ("revision", "apply")}
        return mcp_planning.tool_task_manage(root, {**clean, "action": "scenario"})
    if action == "task_readiness":
        if any(k in args for k in ("value", "count", "revision", "source", "sources")):
            raise ValueError("Recording task readiness is not allowed in plan_read; use task_manage.")
        return mcp_planning.tool_task_manage(root, {**args, "action": "readiness"})
    if action == "project_updates":
        return mcp_report_tools.tool_project_updates(root, {**args, "action": "read"})
    raise ValueError(f"Action '{action}' is not supported in plan_read.")


def _okr_read(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    allowed = {"board", "list", "show", "progress", "criterion_show", "unpackaged_activity", "work_suggestions"}
    if action not in allowed:
        raise ValueError(f"Action '{action}' is not read-only; use okr_manage for writes.")
    return mcp_planning.tool_okr_manage(root, args)


def _call_vault_glossary(fn_name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    fn = getattr(vault_api, fn_name)
    return cast("dict[str, Any]", fn(*args, **kwargs))


def _glossary_read(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    if action == "lookup":
        if args.keys() - {"action", "terms", "direction_id", "project_id", "include_proposed"} or not isinstance(args.get("terms"), list):
            raise ValueError("invalid_fields")
        payload: dict[str, Any] = {"terms": args["terms"]}
        for src, dst in (("direction_id", "directionId"), ("project_id", "projectId"), ("include_proposed", "includeProposed")):
            if args.get(src) is not None:
                payload[dst] = args[src]
        return _call_vault_glossary("glossary_lookup", root, payload)
    if action == "search":
        if args.keys() - {"action", "query", "scope", "scope_id", "status", "limit", "offset"}:
            raise ValueError("invalid_fields")
        keymap = (("query", "query"), ("scope", "scope"), ("scope_id", "scopeId"), ("status", "status"), ("limit", "limit"), ("offset", "offset"))
        return _call_vault_glossary("glossary_search", root, {dst: args[src] for src, dst in keymap if args.get(src) is not None})
    if action == "preview":
        if args.keys() - {"action", "audience", "change"} or not isinstance(args.get("change"), dict):
            raise ValueError("invalid_fields")
        return _call_vault_glossary("glossary_preview", root, {"audience": require_str(args, "audience"), "change": args["change"]})
    if action == "receipt":
        if args.keys() - {"action", "audience", "request_id"}:
            raise ValueError("invalid_fields")
        return _call_vault_glossary("glossary_receipt", root, {"audience": args.get("audience") or "owner", "requestId": require_str(args, "request_id")})
    raise ValueError("invalid_fields")


def _glossary_manage(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    if require_str(args, "action") != "propose" or args.keys() - {"action", "audience", "revision", "request_id", "change"}:
        raise ValueError("invalid_fields")
    if not isinstance(args.get("change"), dict):
        raise ValueError("invalid_fields")
    payload = {
        "audience": require_str(args, "audience"),
        "revision": require_str(args, "revision"),
        "requestId": require_str(args, "request_id"),
        "change": args["change"],
    }
    return _call_vault_glossary("glossary_propose", root, payload, channel="mcp")


def build_tool_handlers(
    root: Path,
    *,
    default_lang: str | None,
    effective_lang: Callable[[], str],
    server_diagnostics: Callable[[], dict[str, Any]],
    open_web: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Callable[[dict[str, Any]], Any]]:
    handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
        "vault_overview": lambda args: tool_vault_overview(root, args, server_diagnostics=server_diagnostics),
        "vault_search": lambda args: mcp_vault_tools.tool_vault_search(root, args),
        "read_lines": lambda args: mcp_vault_tools.tool_read_lines(root, args, lang=effective_lang()),
        "record_get": lambda args: tool_record_get(root, args),
        "record_write": lambda args: mcp_record_tools.tool_record_write(root, args),
        "record_lifecycle": lambda args: mcp_record_tools.tool_record_lifecycle(root, args),
        "inbox_manage": lambda args: tool_inbox_manage(root, args, lang=effective_lang()),
        "people_manage": lambda args: tool_people_manage(root, args),
        "project_updates": lambda args: mcp_report_tools.tool_project_updates(root, args),
        "plan_gantt": lambda args: tool_plan_gantt(root, args),
        "task_manage": lambda args: mcp_planning.tool_task_manage(root, args),
        "okr_manage": lambda args: tool_okr_manage(root, args),
        "report_manage": lambda args: mcp_report_tools.tool_report_manage(root, args),
        "vault_check": lambda args: mcp_vault_tools.tool_vault_check(
            root,
            args,
            default_lang=default_lang,
            effective_lang=effective_lang(),
        ),
        "inbox_read": lambda args: mcp_inbox_tools.tool_inbox_read(root, args, lang=effective_lang()),
        "people_read": lambda args: mcp_people_tools.tool_people_read(root, args),
        "plan_read": lambda args: _plan_read(root, args),
        "okr_read": lambda args: _okr_read(root, args),
        "report_read": lambda args: mcp_report_tools.tool_report_read(root, args),
        "vault_inspect": lambda args: mcp_vault_tools.tool_vault_inspect(
            root,
            args,
            default_lang=default_lang,
            effective_lang=effective_lang(),
        ),
        "open_web": open_web,
        "personalization_read": lambda args: _glossary_read(root, args),
        "personalization_manage": lambda args: _glossary_manage(root, args),
        "ops_undo": lambda args: mcp_ops_tools.tool_ops_undo(root, args),
        "draft_manage": lambda args: mcp_ops_tools.tool_draft_manage(root, args),
    }
    return handlers
