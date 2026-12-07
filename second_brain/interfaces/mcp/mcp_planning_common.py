"""Shared helpers for MCP planning, task, and OKR tool handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...planning import api as cycles
from .mcp_schemas import int_param, optional_bool, optional_str, pick_id
from ...projects import api as cascade_close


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


def resolve_plan_id(root: Path, args: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    resolved: str = cycles.resolve_active_plan_id(root)
    return resolved


def call_close_with_cascade(
    root: Path,
    args: dict[str, Any],
    *,
    default_kind: str,
) -> dict[str, Any]:
    target_kind = optional_str(args, "target_kind") or optional_str(args, "kind") or default_kind
    target_id = pick_id(args, "id", "project_id", "result_id", "task_id")
    source = args.get("source")
    if source is not None and not isinstance(source, dict):
        raise ValueError("Parameter 'source' must be an object with 'path', 'line', and optional 'quote'.")
    return cascade_close.close_with_cascade(
        root,
        target_kind=target_kind,
        target_id=target_id,
        resolution=optional_str(args, "resolution") or "measured",
        date=optional_str(args, "date"),
        reason=optional_str(args, "reason"),
        source=source,
        actor=optional_str(args, "actor") or "manual",
        owner_confirmed=optional_bool(args, "owner_confirmed", True),
        revision=optional_str(args, "revision"),
        include_project=optional_bool(args, "include_project", True),
        include_tasks=optional_bool(args, "include_tasks", True),
        include_criteria=optional_bool(args, "include_criteria", True),
        force_project=optional_bool(args, "force_project", False),
        task_ids=args.get("task_ids"),
        dry_run=optional_bool(args, "dry_run", False),
    )
