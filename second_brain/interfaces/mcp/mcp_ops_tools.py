"""MCP handlers for ops_undo (guarded undo, recovery, detach, and GC)."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Any, Callable

from .mcp_schemas import int_param, optional_bool, optional_str, require_str
from ...vault import api as vault_api


def _call_vault_op(fn: Callable[..., dict[str, Any]], *f_args: Any, **f_kwargs: Any) -> dict[str, Any]:
    try:
        return fn(*f_args, **f_kwargs)
    except (ValueError, FileNotFoundError, OSError, sqlite3.Error, UnicodeError, TypeError):
        raise
    except Exception as exc:
        raise OSError(str(exc)) from exc


def tool_ops_undo(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    """Preview or apply guarded undo, recovery, detach, or GC via vault.api."""
    action = optional_str(args, "action") or "undo"
    if action == "undo":
        allowed = {"action", "op_id", "apply_revision", "request_id"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for ops_undo(undo): {min(map(str, extra))}")
        op_id = require_str(args, "op_id")
        apply_revision = require_str(args, "apply_revision") if "apply_revision" in args else None
        req_id = require_str(args, "request_id") if "request_id" in args else None
        if apply_revision is None and req_id is not None:
            raise ValueError("Parameter 'request_id' is only allowed when 'apply_revision' is provided.")
        return _call_vault_op(
            vault_api.ops_undo,
            root,
            op_id,
            apply_revision=apply_revision,
            request_id=req_id,
            personal=False,
            interface="mcp",
            actor="ai",
            owner_confirmed=False,
        )
    if action == "recover":
        allowed = {"action", "apply", "resolution", "incident_id", "preview_revision", "op_id"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for ops_undo(recover): {min(map(str, extra))}")
        resolution = optional_str(args, "resolution")
        apply = optional_bool(args, "apply", False)
        incident_id = optional_str(args, "incident_id")
        preview_revision = require_str(args, "preview_revision") if "preview_revision" in args else None
        target_op_id = optional_str(args, "op_id")
        if resolution is None and any(v is not None for v in (incident_id, preview_revision, target_op_id)):
            raise ValueError("Parameters 'incident_id', 'preview_revision', and 'op_id' require resolution='keep_current'.")
        return _call_vault_op(
            vault_api.ops_recover,
            root,
            apply=apply,
            resolution=resolution,
            incident_id=incident_id,
            preview_revision=preview_revision,
            op_id=target_op_id,
            personal=False,
        )
    if action == "detach":
        allowed = {"action", "apply"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for ops_undo(detach): {min(map(str, extra))}")
        return _call_vault_op(vault_api.ops_detach, root, apply=optional_bool(args, "apply", False))
    if action == "gc":
        allowed = {"action", "apply_revision", "keep_days", "keep_count"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for ops_undo(gc): {min(map(str, extra))}")
        apply_revision = require_str(args, "apply_revision") if "apply_revision" in args else None
        keep_days = int_param(args, "keep_days", 30, minimum=0)
        keep_count = int_param(args, "keep_count", 200, minimum=0)
        return _call_vault_op(
            vault_api.ops_gc,
            root,
            apply_revision=apply_revision,
            keep_count=200 if keep_count is None else keep_count,
            keep_days=30 if keep_days is None else keep_days,
        )
    raise ValueError(f"Unsupported ops_undo action '{action}'.")
