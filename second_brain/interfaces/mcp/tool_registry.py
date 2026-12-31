"""MCP tool handler dispatch table and read-only planning/OKR routing."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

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


def _context_selection_revision(args: dict[str, Any]) -> Any:
    if "selection_revision" in args and "revision" in args:
        if type(args["selection_revision"]) is not type(args["revision"]) or args["selection_revision"] != args["revision"]:
            raise ValueError("invalid_fields")
    return args["selection_revision"] if "selection_revision" in args else args.get("revision")


def _build_context_selection_payload(args: dict[str, Any], *, require_votes: bool) -> dict[str, Any]:
    allowed = {
        "action", "target", "operation", "audience", "purpose",
        "without_personalization", "skip_skill_ids", "selection_revision", "revision",
        "votes" if require_votes else "offset",
    }
    rev = _context_selection_revision(args)
    if args.keys() - allowed or "target" not in args or "operation" not in args:
        raise ValueError("invalid_fields")
    if require_votes and (rev is None or "votes" not in args):
        raise ValueError("invalid_fields")
    payload: dict[str, Any] = {
        "target": args["target"],
        "operation": args["operation"],
        "audience": args["audience"] if "audience" in args else "owner",
        "purpose": args["purpose"] if "purpose" in args else "owner",
    }
    if "without_personalization" in args:
        payload["withoutPersonalization"] = args["without_personalization"]
    if "skip_skill_ids" in args:
        payload["skipSkillIds"] = args["skip_skill_ids"]
    if require_votes:
        payload["revision"] = rev
        payload["votes"] = args["votes"]
    else:
        if "offset" in args:
            payload["offset"] = args["offset"]
        if rev is not None:
            payload["revision"] = rev
    return payload


def _personalization_read(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    if action == "lookup":
        if args.keys() - {"action", "terms", "direction_id", "project_id", "include_proposed"} or not isinstance(args.get("terms"), list):
            raise ValueError("invalid_fields")
        payload: dict[str, Any] = {"terms": args["terms"]}
        for src, dst in (("direction_id", "directionId"), ("project_id", "projectId"), ("include_proposed", "includeProposed")):
            if args.get(src) is not None:
                payload[dst] = args[src]
        return vault_api.glossary_lookup(root, payload)
    if action == "search":
        if args.keys() - {"action", "query", "scope", "scope_id", "status", "limit", "offset"}:
            raise ValueError("invalid_fields")
        keymap = (("query", "query"), ("scope", "scope"), ("scope_id", "scopeId"), ("status", "status"), ("limit", "limit"), ("offset", "offset"))
        return vault_api.glossary_search(root, {dst: args[src] for src, dst in keymap if args.get(src) is not None})
    if action == "preview":
        if args.keys() - {"action", "audience", "change"} or not isinstance(args.get("change"), dict):
            raise ValueError("invalid_fields")
        return vault_api.glossary_preview(root, {"audience": require_str(args, "audience"), "change": args["change"]})
    if action == "receipt":
        if args.keys() - {"action", "audience", "request_id"}:
            raise ValueError("invalid_fields")
        return vault_api.glossary_receipt(root, {"audience": args.get("audience") or "owner", "requestId": require_str(args, "request_id")})
    if action == "context_candidates":
        return vault_api.context_candidates(root, _build_context_selection_payload(args, require_votes=False))
    if action == "context_resolve":
        return vault_api.context_resolve(root, _build_context_selection_payload(args, require_votes=True))
    if action == "context_verify":
        return vault_api.context_verify(root, _build_context_selection_payload(args, require_votes=True))
    if action == "context_preview":
        if args.keys() - {"action", "audience", "change", "lookup", "without_personalization"}:
            raise ValueError("invalid_fields")
        payload = {"audience": args["audience"] if "audience" in args else "owner"}
        for src, dst in (("change", "change"), ("lookup", "lookup"), ("without_personalization", "withoutPersonalization")):
            if src in args:
                payload[dst] = args[src]
        return vault_api.context_preview(root, payload)
    if action == "context_receipt":
        if args.keys() - {"action", "audience", "request_id", "without_personalization"}:
            raise ValueError("invalid_fields")
        payload = {
            "audience": args["audience"] if "audience" in args else "owner",
            "requestId": require_str(args, "request_id"),
        }
        if "without_personalization" in args:
            payload["withoutPersonalization"] = args["without_personalization"]
        return vault_api.context_receipt(root, payload)
    raise ValueError("invalid_fields")


def _personalization_manage(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    action = require_str(args, "action")
    if action not in ("propose", "context_propose"):
        raise ValueError("invalid_fields")
    allowed = {"action", "audience", "revision", "request_id", "change"}
    if action == "context_propose":
        allowed.add("without_personalization")
    if args.keys() - allowed or not isinstance(args.get("change"), dict):
        raise ValueError("invalid_fields")
    payload: dict[str, Any] = {
        "audience": require_str(args, "audience"),
        "revision": require_str(args, "revision"),
        "requestId": require_str(args, "request_id"),
        "change": args["change"],
    }
    if action == "context_propose":
        if "without_personalization" in args:
            payload["withoutPersonalization"] = args["without_personalization"]
        return vault_api.context_propose(root, payload, channel="mcp")
    return vault_api.glossary_propose(root, payload, channel="mcp")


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
        "context_bundle": lambda args: vault_api.build_context_bundle(root, args),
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
        "personalization_read": lambda args: _personalization_read(root, args),
        "personalization_manage": lambda args: _personalization_manage(root, args),
        "ops_undo": lambda args: mcp_ops_tools.tool_ops_undo(root, args),
        "draft_manage": lambda args: mcp_ops_tools.tool_draft_manage(root, args),
    }
    return handlers
