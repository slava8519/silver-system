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
    except vault_api.OpLogVisibilityError as exc:
        raise ValueError(str(exc)) from exc
    except (ValueError, FileNotFoundError, OSError, sqlite3.Error, UnicodeError, TypeError):
        raise
    except Exception as exc:
        raise OSError(str(exc)) from exc


def _resolve_draft_id(args: dict[str, Any]) -> str:
    draft_id = optional_str(args, "draft_id")
    alt_id = optional_str(args, "id")
    if draft_id is not None and alt_id is not None and draft_id != alt_id:
        raise ValueError("Provide a single draft identifier via 'draft_id'.")
    resolved = draft_id or alt_id
    if not resolved or not resolved.strip():
        raise ValueError("Missing or invalid string parameter 'draft_id'.")
    return resolved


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


def _draft_read_action(root: Path, action: str, args: dict[str, Any]) -> dict[str, Any]:
    if action == "list":
        allowed = {"action", "status", "kind", "limit", "offset"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for draft_manage(list): {min(map(str, extra))}")
        return _call_vault_op(
            vault_api.list_drafts,
            root,
            status=optional_str(args, "status"),
            kind=optional_str(args, "kind"),
            limit=int_param(args, "limit", 20, minimum=1, maximum=100) or 20,
            offset=int_param(args, "offset", 0, minimum=0) or 0,
            personal=False,
        )
    if action == "show":
        allowed = {"action", "draft_id", "id", "generation"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for draft_manage(show): {min(map(str, extra))}")
        return _call_vault_op(
            vault_api.show_draft,
            root,
            _resolve_draft_id(args),
            generation=int_param(args, "generation", None, minimum=0),
            personal=False,
        )
    if action == "diff":
        allowed = {"action", "draft_id", "id", "generation", "limit", "offset", "diff_limit", "diff_offset"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for draft_manage(diff): {min(map(str, extra))}")
        return _call_vault_op(
            vault_api.diff_draft,
            root,
            _resolve_draft_id(args),
            generation=int_param(args, "generation", None, minimum=0),
            limit=int_param(args, "limit", 20, minimum=1, maximum=100) or 20,
            offset=int_param(args, "offset", 0, minimum=0) or 0,
            diff_limit=int_param(args, "diff_limit", 16384, minimum=1, maximum=65536) or 16384,
            diff_offset=int_param(args, "diff_offset", 0, minimum=0) or 0,
            personal=False,
        )
    allowed = {"action", "draft_id", "id", "generation", "persist"}
    extra = args.keys() - allowed
    if extra:
        raise ValueError(f"Unsupported parameter for draft_manage(validate): {min(map(str, extra))}")
    return _call_vault_op(
        vault_api.validate_draft,
        root,
        _resolve_draft_id(args),
        int_param(args, "generation", None, minimum=0),
        persist=optional_bool(args, "persist", True),
        personal=False,
    )


def tool_draft_manage(root: Path, args: dict[str, Any]) -> dict[str, Any]:
    """Create, inspect, validate, resolve, discard, prune, or refuse commit on transactional drafts."""
    action = require_str(args, "action")
    if action in ("list", "show", "diff", "validate"):
        return _draft_read_action(root, action, args)
    if action == "create":
        allowed = {"action", "scenario", "intent", "approval_mode"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for draft_manage(create): {min(map(str, extra))}")
        return _call_vault_op(
            vault_api.create_draft,
            root,
            scenario=require_str(args, "scenario"),
            intent=optional_str(args, "intent") or "",
            approval_mode=optional_str(args, "approval_mode"),
            actor="ai",
            interface="mcp",
        )
    if action == "commit":
        allowed = {"action", "draft_id", "id", "review_revision", "request_id", "confirm"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for draft_manage(commit): {min(map(str, extra))}")
        draft_id = _resolve_draft_id(args)
        review_rev = optional_str(args, "review_revision") or ""
        req_id = optional_str(args, "request_id") or ""
        if not review_rev.strip() or not req_id.strip():
            raise ValueError("owner_review_required: применение пакета из MCP запрещено; откройте панель владельца.")
        return _call_vault_op(
            vault_api.commit_draft,
            root,
            draft_id,
            review_revision=review_rev,
            request_id=req_id,
            owner_session=None,
            interactive_confirmed=False,
            actor="ai",
            interface="mcp",
        )
    if action == "discard":
        allowed = {"action", "draft_id", "id", "review_revision", "reason"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for draft_manage(discard): {min(map(str, extra))}")
        return _call_vault_op(
            vault_api.discard_draft,
            root,
            _resolve_draft_id(args),
            review_revision=require_str(args, "review_revision"),
            reason=optional_str(args, "reason") or "",
            actor="ai",
            interface="mcp",
        )
    if action == "prune":
        allowed = {"action", "older_than_days", "apply_revision"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for draft_manage(prune): {min(map(str, extra))}")
        older = int_param(args, "older_than_days", 14, minimum=0)
        apply_rev = require_str(args, "apply_revision") if "apply_revision" in args else None
        return _call_vault_op(
            vault_api.prune_drafts,
            root,
            older_than_days=14 if older is None else older,
            apply_revision=apply_rev,
        )
    if action == "resolve_item":
        allowed = {"action", "draft_id", "id", "item_id", "status", "resolution"}
        extra = args.keys() - allowed
        if extra:
            raise ValueError(f"Unsupported parameter for draft_manage(resolve_item): {min(map(str, extra))}")
        resolution = args.get("resolution")
        if resolution is not None and not isinstance(resolution, dict):
            raise ValueError("Parameter 'resolution' must be an object.")
        return _call_vault_op(
            vault_api.resolve_draft_item,
            root,
            _resolve_draft_id(args),
            require_str(args, "item_id"),
            status=optional_str(args, "status") or "resolved",
            resolution=resolution,
        )
    raise ValueError(f"Unsupported draft_manage action '{action}'.")
