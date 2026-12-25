"""Public facade for the vault domain."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..core import storage
from ..core.storage import ConflictError as ConflictError
from . import context_targets
from .context_proposals import context_preview as context_preview
from .context_proposals import context_propose as context_propose
from .context_proposals import context_receipt as context_receipt
from .context_owner_preview import context_owner_preview as context_owner_preview
from .context_skills import context_apply_owner_action as context_apply_owner_action
from .context_skills import context_candidates as context_candidates
from .context_skills import context_check as context_check
from .context_skills import context_owner_apply as context_owner_apply
from .context_skills import context_owner_detail as context_owner_detail
from .context_skills import context_owner_proposals as context_owner_proposals
from .context_skills import context_owner_view as context_owner_view
from .context_skills import context_resolve as context_resolve
from .context_skills import context_verify as context_verify
from .context_targets import ContextScopeError as ContextScopeError
from .context_targets import context_target_chain as context_target_chain
from .history_recovery import history_operation as history_operation
from .attention import overview_attention as overview_attention
from .draft_tx import apply_inbox_draft_chunk as apply_inbox_draft_chunk
from .draft_tx import create_draft as create_draft
from .draft_tx import diff_draft as diff_draft
from .draft_tx import discard_draft as discard_draft
from .draft_tx import list_drafts as list_drafts
from .draft_tx import pending_drafts_summary as pending_drafts_summary
from .draft_tx import prepare_inbox_draft_chunk as prepare_inbox_draft_chunk
from .draft_tx import prune_drafts as prune_drafts
from .draft_tx import resolve_draft_item as resolve_draft_item
from .draft_tx import show_draft as show_draft
from .draft_tx import stage_weekly_review_draft as stage_weekly_review_draft
from .draft_tx import validate_draft as validate_draft
from .egress_policy import evaluate_egress as evaluate_egress
from .egress_policy import reverify_egress_before_send as reverify_egress_before_send
from ..inbox.receipts_api import check_after_intake as check_after_intake
from ..personalization import api as personalization_api
from ..personalization.api import read_schedule_policy as read_schedule_policy
from ..personalization.api import write_schedule_policy as write_schedule_policy
from .environments import source_contexts as source_contexts
from .history_archive import rotate as rotate
from .lifecycle import archive_record as archive_record
from .lifecycle import delete_record as delete_record
from .lifecycle import find_references as find_references
from .lifecycle import merge_people as merge_people
from .lifecycle import promote_to_project as promote_to_project
from .lifecycle import rename_record as rename_record
from .lifecycle.attribution import correct_promotion_author as correct_promotion_author
from .lifecycle.attribution import link_promotion_copy as link_promotion_copy
from .ops_cascade import close_with_cascade as close_with_cascade
from .ops_draft_commit import commit_draft as commit_draft
from .ops_recovery import OpLogOutcomeUnknownError as OpLogOutcomeUnknownError
from .ops_recovery import OpLogStorageUnavailableError as OpLogStorageUnavailableError
from .ops_recovery import OpLogVisibilityError as OpLogVisibilityError
from .ops_recovery import ops_recover as ops_recover
from .ops_undo import ops_detach as ops_detach
from .ops_undo import ops_gc as ops_gc
from .ops_undo import ops_list as ops_list
from .ops_undo import ops_show as ops_show
from .ops_undo import ops_undo as ops_undo
from .ops_visibility import VaultVisibilityPolicy as VaultVisibilityPolicy
from .refresh import refresh_all as refresh_all
from .scheduler import list_egress_audit as list_egress_audit
from .scheduler import list_schedule_runs as list_schedule_runs
from .scheduler import schedule_run as schedule_run
from .skills_install import install_skills as install_skills
from .vault_check import check_vault as check_vault
from .workspace import Workspace as Workspace


def _glossary_resolver(vault_root: Path) -> Callable[[Mapping[str, Any]], Mapping[str, Any]]:
    session = context_targets.TargetResolverSession(vault_root)

    def _resolve(req: Mapping[str, Any]) -> Mapping[str, Any]:
        if req.get("mode", "scope") == "context":
            dir_id, proj_id = req.get("directionId"), req.get("projectId")
            if proj_id is not None:
                res = session.resolve({"kind": "project", "id": proj_id})
                chain_dir = next((s["id"] for s in res["chain"] if s["kind"] == "direction"), None)
                if dir_id is not None and dir_id != chain_dir:
                    raise ValueError("invalid_scope")
                return {"directionId": chain_dir, "projectId": proj_id}
            if dir_id is not None:
                session.resolve({"kind": "direction", "id": dir_id})
            return {"directionId": dir_id, "projectId": None}
        scope, scope_id = req.get("scope", "vault"), req.get("scopeId")
        if scope == "vault":
            if scope_id is not None:
                raise ValueError("invalid_scope")
            return {"scope": "vault", "scopeId": None, "directionId": None, "scopeFingerprint": personalization_api.scope_fingerprint("vault", None)}
        if scope in ("direction", "project"):
            res = session.resolve({"kind": scope, "id": scope_id})
            chain_dir = next((s["id"] for s in res["chain"] if s["kind"] == "direction"), None)
            return {"scope": scope, "scopeId": scope_id, "directionId": chain_dir, "scopeFingerprint": personalization_api.scope_fingerprint(scope, str(scope_id))}
        raise ValueError("invalid_scope")

    return _resolve


def _glossary_scope_metadata(vault_root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    directions: list[dict[str, Any]] = []
    projects: list[dict[str, Any]] = []
    for rec in storage.record_headers(vault_root, ("direction", "project"), skip_invalid=True):
        if rec["type"] == "direction":
            directions.append({"id": rec["id"], "title": rec["title"]})
        else:
            projects.append({"id": rec["id"], "title": rec["title"], "directionId": rec.get("direction")})
    directions.sort(key=lambda d: (str(d["title"]).casefold(), str(d["id"])))
    projects.sort(key=lambda p: (str(p["title"]).casefold(), str(p["id"])))
    return directions, projects


def glossary_lookup(
    root: str | Path, query: Mapping[str, Any] | None = None, *, terms: Sequence[str] | None = None,
    direction_id: str | None = None, project_id: str | None = None, include_proposed: bool = True,
    audience: str = "owner", without_personalization: bool = False, now: str | None = None,
) -> dict[str, Any]:
    """Batch lookup up to 50 terms/aliases across active and proposed glossary cards."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_lookup(
        vault_root, query, terms=terms, direction_id=direction_id, project_id=project_id,
        include_proposed=include_proposed, audience=audience, without_personalization=without_personalization,
        scope_resolver=_glossary_resolver(vault_root), now=now,
    )


def glossary_search(
    root: str | Path, filters: Mapping[str, Any] | None = None, *, query: str | None = None,
    scope: str | None = None, scope_id: str | None = None, status: str | None = None,
    limit: int | None = None, offset: int | None = None, audience: str = "owner",
    without_personalization: bool = False, now: str | None = None,
) -> dict[str, Any]:
    """Search and paginate glossary entries."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_search(
        vault_root, filters, query=query, scope=scope, scope_id=scope_id, status=status,
        limit=limit, offset=offset, audience=audience, without_personalization=without_personalization,
        scope_resolver=_glossary_resolver(vault_root), now=now,
    )


def glossary_preview(root: str | Path, payload: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Preview an agent glossary proposal without disk writes."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_preview(vault_root, payload, scope_resolver=_glossary_resolver(vault_root), now=now)


def glossary_propose(root: str | Path, payload: Mapping[str, Any], *, channel: str = "cli", now: str | None = None) -> dict[str, Any]:
    """Submit an idempotent agent glossary proposal into proposalsQueue."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_propose(vault_root, payload, channel=channel, scope_resolver=_glossary_resolver(vault_root), now=now)


def glossary_receipt(
    root: str | Path, payload: Mapping[str, Any] | None = None, *, request_id: str | None = None,
    audience: str = "owner", without_personalization: bool = False, now: str | None = None,
) -> dict[str, Any]:
    """Read idempotent glossary proposal receipt status."""
    return personalization_api.glossary_receipt(
        root, payload, request_id=request_id, audience=audience, without_personalization=without_personalization, now=now,
    )


def glossary_check(root: str | Path, *, now: str | None = None) -> dict[str, Any]:
    """Run PII-free glossary integrity check + legacy P5 count."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_check(vault_root, scope_resolver=_glossary_resolver(vault_root), now=now)


def glossary_owner_view(root: str | Path, filters: Mapping[str, Any] | None = None, *, now: str | None = None) -> dict[str, Any]:
    """Return paginated owner glossary table view with live direction/project metadata."""
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        directions, projects = _glossary_scope_metadata(vault_root)
    return personalization_api.glossary_owner_view(
        vault_root, filters, directions=directions, projects=projects, scope_resolver=_glossary_resolver(vault_root), now=now,
    )


def glossary_owner_proposals(root: str | Path, filters: Mapping[str, Any] | None = None, *, now: str | None = None) -> dict[str, Any]:
    """Return paginated open glossary proposals for Inbox & owner review."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_owner_proposals(vault_root, filters, scope_resolver=_glossary_resolver(vault_root), now=now)


def glossary_owner_preview(root: str | Path, payload: Mapping[str, Any], revision: str | None = None, *, now: str | None = None) -> dict[str, Any]:
    """Preview an owner glossary mutation without writing to disk."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_owner_preview(vault_root, payload, revision, scope_resolver=_glossary_resolver(vault_root), now=now)


def glossary_owner_apply(root: str | Path, payload: Mapping[str, Any], revision: str, *, channel: str = "owner_web", now: str | None = None) -> dict[str, Any]:
    """Apply an owner glossary mutation atomically with revision check."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_owner_apply(vault_root, payload, revision, channel=channel, scope_resolver=_glossary_resolver(vault_root), now=now)


__all__ = [
    "ConflictError",
    "ContextScopeError",
    "OpLogOutcomeUnknownError",
    "OpLogStorageUnavailableError",
    "OpLogVisibilityError",
    "VaultVisibilityPolicy",
    "Workspace",
    "history_operation",
    "apply_inbox_draft_chunk",
    "archive_record",
    "check_after_intake",
    "check_vault",
    "close_with_cascade",
    "commit_draft",
    "context_apply_owner_action",
    "context_candidates",
    "context_check",
    "context_owner_apply",
    "context_owner_detail",
    "context_owner_preview",
    "context_owner_proposals",
    "context_owner_view",
    "context_preview",
    "context_propose",
    "context_receipt",
    "context_resolve",
    "context_target_chain",
    "context_verify",
    "correct_promotion_author",
    "create_draft",
    "delete_record",
    "diff_draft",
    "discard_draft",
    "evaluate_egress",
    "find_references",
    "glossary_check",
    "glossary_lookup",
    "glossary_owner_apply",
    "glossary_owner_preview",
    "glossary_owner_proposals",
    "glossary_owner_view",
    "glossary_preview",
    "glossary_propose",
    "glossary_receipt",
    "glossary_search",
    "install_skills",
    "link_promotion_copy",
    "list_drafts",
    "list_egress_audit",
    "list_schedule_runs",
    "merge_people",
    "ops_detach",
    "ops_gc",
    "ops_list",
    "ops_recover",
    "ops_show",
    "ops_undo",
    "overview_attention",
    "pending_drafts_summary",
    "prepare_inbox_draft_chunk",
    "promote_to_project",
    "prune_drafts",
    "read_schedule_policy",
    "refresh_all",
    "rename_record",
    "resolve_draft_item",
    "reverify_egress_before_send",
    "rotate",
    "schedule_run",
    "show_draft",
    "source_contexts",
    "stage_weekly_review_draft",
    "validate_draft",
    "write_schedule_policy",
]
