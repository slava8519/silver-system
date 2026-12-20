"""Shared helpers for MCP planning, task, and OKR tool handlers."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any

from ...planning import api as cycles
from .mcp_schemas import optional_bool, optional_str, pick_id, require_str
from .mcp_arguments import int_arg as int_arg, required_int_arg as required_int_arg
from ...vault import api as vault_api


class CascadeArguments(dict[str, Any]):
    """Keep the Gateway's revision separate from caller-supplied tool arguments."""

    def __init__(self, args: dict[str, Any], meta: Any) -> None:
        super().__init__(args)
        token = meta.get("second-brain/cascade") if isinstance(meta, dict) else None
        # An empty token requests the revision on preview and fails closed on apply.
        self.preview_revision = token if isinstance(token, str) else ""


def resolve_plan_id(root: Path, args: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    resolved: str = cycles.resolve_active_plan_id(root)
    return resolved


def change_revision(args: dict[str, Any]) -> str | None:
    """Keep ID-only operations compatible, but never silently drop an invalid guard."""
    return require_str(args, "revision") if "revision" in args else None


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
    dry_run = optional_bool(args, "dry_run", False)
    if isinstance(args, CascadeArguments):
        if "cascade_revision" in args:
            raise ValueError("Gateway uses _meta cascade revision instead of cascade_revision.")
        preview_revision: str | None = args.preview_revision
    else:
        preview_revision = require_str(args, "cascade_revision") if "cascade_revision" in args else None
        if dry_run and preview_revision is not None:
            raise ValueError("Omit cascade_revision when dry_run=true.")
    req_id = require_str(args, "request_id") if "request_id" in args else None
    try:
        return vault_api.close_with_cascade(
            root,
            target_kind=target_kind,
            target_id=target_id,
            resolution=optional_str(args, "resolution") or "measured",
            date=optional_str(args, "date"),
            reason=optional_str(args, "reason"),
            source=source,
            actor=optional_str(args, "actor") or "ai",
            owner_confirmed=optional_bool(args, "owner_confirmed", False),
            revision=change_revision(args),
            include_project=optional_bool(args, "include_project", True),
            include_tasks=optional_bool(args, "include_tasks", True),
            include_criteria=optional_bool(args, "include_criteria", True),
            force_project=optional_bool(args, "force_project", False),
            task_ids=args.get("task_ids"),
            dry_run=dry_run,
            preview_revision=preview_revision,
            request_id=req_id,
            interface="mcp",
        )
    except (ValueError, FileNotFoundError, OSError, sqlite3.Error, UnicodeError, TypeError):
        raise
    except Exception as exc:
        raise OSError(str(exc)) from exc
