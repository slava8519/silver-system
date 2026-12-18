"""Shared validation for MCP tool arguments."""

from __future__ import annotations

from typing import Any

from .mcp_schemas import int_param, require_bool


_DRY_RUN_ACTIONS = {
    "record_lifecycle": ("archive", "delete", "rename", "merge_people", "promote_to_project"),
    "people_manage": ("org_sync",),
    "plan_gantt": ("close_with_cascade", "remove_task", "set_scope", "set_parent"),
    "task_manage": ("close_with_cascade",),
    "okr_manage": ("close_with_cascade", "weight", "link", "unlink"),
}


TASK_PLAN_HINT = ("Invalid argument plan_id for a task card. Omit plan_id to read the task, "
                  "or include work_events=true with plan_id to read nested work of a KR initiative.")


def task_card_has_plan(args: dict[str, Any]) -> bool:
    return ((args.get("kind") or "task") == "task" and args.get("plan_id") is not None
            and args.get("work_events") is not True)


def validate_dry_run(name: str, args: dict[str, Any]) -> None:
    """Reject unsupported previews before any tool can interpret its own write triggers."""
    if "dryRun" in args or "dry-run" in args:
        raise ValueError("MCP uses 'dry_run' for previews. Remove 'dryRun' and 'dry-run'.")
    if "dry_run" not in args or not require_bool(args, "dry_run"):
        return
    action = args.get("action")
    if action in _DRY_RUN_ACTIONS.get(name, ()):
        return
    if name == "task_manage" and action in ("schedule", "scenario"):
        # A revision switches these preview operations to apply, even for retries.
        if "revision" not in args:
            return
        raise ValueError(f"Cannot use dry_run=true with revision. Omit revision to preview {action}.")
    raise ValueError(f"Unsupported dry_run=true for this {name} operation. No changes were made.")


def int_arg(
    args: dict[str, Any],
    key: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    value = int_param(args, key, default, minimum=minimum, maximum=maximum)
    return default if value is None else value


def required_int_arg(
    args: dict[str, Any],
    key: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    value = int_param(args, key, required=True, minimum=minimum, maximum=maximum)
    if value is None:
        raise ValueError(f"Missing required integer parameter '{key}'.")
    return value
