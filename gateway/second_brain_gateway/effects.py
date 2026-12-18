"""Reviewed local MCP contract. The public annotations are not an access policy."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from second_brain.core import api as core
from second_brain.interfaces.mcp.mcp_arguments import task_card_has_plan, validate_dry_run
from second_brain.interfaces.mcp.mcp_schemas import tool_definitions
from second_brain.search import api as search

from .diagnostics import InputError
from .policy import digest

Json = dict[str, Any]
# Hash of the complete direct tools/list, including field types, defaults and descriptions.
CONTRACT = "ccba2bb29a78ca983c5df02c355be6bd6cb481c3484e57c0f2bf3d255a78c95a"
_BASIC = {"vault_overview": "read", "vault_search": "read", "read_lines": "read",
          "record_get": "read", "open_web": "web"}
_PEOPLE = "list show teams team_show org_tree org_chain evidence review_packet"
_PLAN = ("list summary view project_gantt feedback tree project_history activity "
         "unpackaged_activity offplan_gantt work_suggestions report metrics outcomes")
_OKR = "board list show progress criterion_show unpackaged_activity work_suggestions"
_REPORT = "list show source period_events"
_INBOX = "list new read original triage rules history_sources history_preview history_receipt"
# Each row lists fixed reads, fixed writes and parameter-dependent operations.
_ROWS = {
    "record_write": ("", "create edit", ""),
    "record_lifecycle": ("find_references", "", "archive delete rename merge_people promote_to_project"),
    "inbox_read": (_INBOX, "prepare_chunk", ""),
    "inbox_manage": (_INBOX, "prepare_chunk capture_text capture_file extract_text apply_chunk process "
                     "resolve retry apply save_rule history_apply history_undo", "archive"),
    "people_read": (_PEOPLE + " owner_context", "", ""),
    "people_manage": (_PEOPLE, "create team_member team_rename team_update person_update correct",
                      "org_sync owner_context"),
    "project_updates": ("read", "write close_desk", "archive_history"),
    "plan_read": (_PLAN + " task_list task_history task_show task_scenario task_readiness project_updates", "", ""),
    "plan_gantt": (_PLAN + " close_preview", "create set_project close_apply ack_feedback "
                   "edit_report save_report set_metric set_outcome",
                   "close_with_cascade remove_task set_scope set_parent"),
    "task_manage": ("list show", "create add_to_plan gantt_edit set_resolution",
                    "schedule dependency scenario readiness close_with_cascade"),
    "okr_read": (_OKR, "", ""),
    "okr_manage": (_OKR, "create_objective create_kr measure assign context_project rename "
                   "create_initiative criterion_add criterion_target criterion_measure criterion_weight "
                   "criterion_resolve", "close_with_cascade link unlink weight"),
    "report_read": (_REPORT + " templates series weekly_review", "", ""),
    "report_manage": (_REPORT, "save edit finalize", "templates series weekly_review"),
    "vault_inspect": ("check verify_citations find_references rename_preview delete_preview", "", ""),
    "vault_check": ("verify_citations", "refresh_all rebuild init install_skills", "check"),
    "personalization_read": ("resolve preview receipt", "", ""),
    "personalization_manage": ("", "propose", ""),
}
ACTIONS = {name: {action: kind for kind, group in zip(("read", "write", "mixed"), groups)
                  for action in group.split()} for name, groups in _ROWS.items()}


def reviewed_catalog() -> list[Json]:
    tools = tool_definitions()
    actual = {t["name"]: set(t["inputSchema"]["properties"].get("action", {}).get("enum", ())) for t in tools}
    expected = {**{name: set() for name in _BASIC}, **{name: set(actions) for name, actions in ACTIONS.items()}}
    if actual != expected or digest(tools) != CONTRACT:
        raise ValueError("unreviewed_contract")
    return tools


def _mutates(name: str, action: str, args: Json) -> bool:
    if name == "record_lifecycle" or action == "close_with_cascade":
        return args.get("dry_run") is not True
    if name == "plan_gantt" and action == "remove_task":
        return "token" in args
    if name in ("plan_gantt", "okr_manage"):
        return args.get("dry_run") is not True
    if name == "people_manage":
        if action == "org_sync":
            return args.get("dry_run") is False or "payload_path" in args
        return bool({"owner", "team"} & args.keys())
    if name == "inbox_manage":
        return args.get("apply") is True
    if name == "project_updates":
        return args.get("apply") is not None or args.get("auto_archive") is True
    if name == "report_manage":
        return (args.get("save") is True if action == "weekly_review"
                else args.get("body" if action == "templates" else "title") is not None)
    if name == "vault_check":
        return args.get("snapshot") == "new"
    if name == "task_manage":
        if action == "readiness":
            return "value" in args
        if action == "scenario":
            return args.get("revision") is not None
        if args.get("history") is True:
            return False
        if action == "dependency":
            return args.get("predecessor") is not None
        return args.get("field") is not None and "value" in args and args.get("revision") is not None
    raise ValueError("scope")


def classify(name: str, args: Json) -> str:
    """Classify validated input without adding defaults or changing a revision."""
    try:
        validate_dry_run(name, args)
    except ValueError:
        raise InputError("unsupported_preview", "dry_run") from None
    if name in _BASIC and "action" not in args:
        return _BASIC[name]
    action = args.get("action", "check" if name in ("vault_inspect", "vault_check") else None)
    if not isinstance(action, str) or action not in ACTIONS.get(name, {}):
        raise ValueError("scope")
    if (name, action) in (("plan_read", "task_show"), ("task_manage", "show")) and task_card_has_plan(args):
        raise InputError("task_card_plan", "plan_id")
    effect = ACTIONS[name][action]
    if effect != "mixed":
        return effect
    return "write" if _mutates(name, action, args) else "read"


def _required(args: Json, *fields: str) -> None:
    for field in fields:
        value = args.get(field)
        if not isinstance(value, str) or not value.strip():
            raise InputError("missing_field", field, code="schema")


def _target(args: Json, *keys: str) -> None:
    if not any(isinstance(args.get(key), str) and args[key].strip() for key in keys):
        raise InputError("missing_field", "id", code="schema")


def requires_approval(name: str, args: Json) -> bool:
    """Only for writes. Model-provided authorship and consent flags are untrusted."""
    action = args.get("action")
    if name == "task_manage" and action in ("add_to_plan", "dependency"):
        revision = args.get("revision")
        if not isinstance(revision, str) or not revision.strip():
            raise InputError("missing_field", "revision", code="revision_required")
    if action in ("close_with_cascade", "close_apply", "criterion_resolve", "set_resolution"):
        revision = args.get("revision")
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("revision_required")
        if action == "close_apply":
            _target(args, "id", "plan_id")
        elif action == "criterion_resolve":
            _target(args, "id", "result_id")
            _required(args, "criterion_id", "resolution", "date")
        elif action == "set_resolution":
            _target(args, "id", "task_id", "project")
            _required(args, "resolution")
        # A cascade must already match a successful, target-specific preview.
        return True
    if name == "record_lifecycle" and (action in ("delete", "merge_people") or args.get("force")):
        if action == "merge_people":
            _required(args, "keep_id", "keep_revision", "merge_id", "merge_revision")
        else:
            _required(args, "id", "revision")
            if action == "rename":
                _required(args, "new_title")
        return True
    if name == "inbox_manage" and action == "capture_file":
        _required(args, "file_path")
        return True
    if name == "people_manage" and action == "org_sync":
        if args.get("dry_run") is False:
            _required(args, "plan_hash")
        if "payload_path" in args:
            _required(args, "payload_path")
        return True
    return bool(args.get("actor") == "manual" or args.get("owner_confirmed")
                or args.get("accepted_manual_revision") or args.get("reviewed_unavailable"))


def check_inspection(args: Json) -> None:
    """Keep lifecycle previews disjoint from options for other inspections."""
    action = args.get("action")
    if action in ("rename_preview", "delete_preview"):
        required = ("id", "revision", "new_title") if action == "rename_preview" else ("id", "revision")
        if args.keys() - {"action", *required}:
            raise InputError("unknown_field")
        for field in required:
            if field not in args or not args[field].strip():
                raise InputError("missing_field", field)
    elif {"revision", "new_title"} & args.keys():
        raise InputError("unknown_field")


def check_paths(root: Path | None, args: Json) -> None:
    """Reject the entire batch before forwarding any invalid or symbolic path."""
    batch = "items" in args
    items = args.get("items", [args])
    if not isinstance(items, list) or not 1 <= len(items) <= 15:
        raise InputError("invalid_range", "items")
    if batch and args.keys() & {"path", "start", "end", "char_offset"}:
        raise InputError("mixed_input", "items")
    if "offset" in args and not batch:
        raise InputError("mixed_input", "offset")
    if args.get("offset", 0) >= len(items):
        raise InputError("invalid_range", "offset")

    prefix = "items[]." if batch else ""
    total = 0
    paths = []
    for entry in items:
        if not isinstance(entry, dict):
            raise InputError("invalid_type", "items")
        for field in ("path", "start", "end"):
            if field not in entry:
                raise InputError("missing_field", prefix + field)
        path, start, end = entry["path"], entry["start"], entry["end"]
        try:
            relative, category = search.validate_read_path(path)
        except ValueError:
            service = isinstance(path, str) and path.startswith(("Sources/Arrivals/", "Settings/State/"))
            raise InputError("service_path" if service else "path_category", prefix + "path") from None
        if category in ("people", "owner") and start != end:
            raise InputError("shared_line", prefix + "path")
        if not 1 <= end - start + 1 <= 200:
            raise InputError("invalid_range", prefix + "end")
        total += end - start + 1
        paths.append(relative)
    if total > 600:
        raise InputError("invalid_range", "items")
    # Never probe the filesystem for a batch containing a forbidden category.
    if root is not None:
        resolved = root.resolve(strict=True)
        for relative in paths:
            try:
                core.inside_vault(resolved, relative)
            except (OSError, ValueError):
                raise InputError("unsafe_path", prefix + "path") from None
