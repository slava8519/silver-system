"""Public facade for the vault domain."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..core import storage
from ..core.storage import ConflictError as ConflictError
from .context_bundle import DEFAULT_MAX_BYTES as CONTEXT_BUNDLE_DEFAULT_MAX_BYTES
from .context_bundle import MAX_MAX_BYTES as CONTEXT_BUNDLE_MAX_MAX_BYTES
from .context_bundle import MIN_MAX_BYTES as CONTEXT_BUNDLE_MIN_MAX_BYTES
from .context_bundle import build_context_bundle as build_context_bundle
from .context_gate_apply import audit_dead_context_skills as audit_dead_context_skills
from .context_gate_apply import context_apply as context_apply
from .context_gate_apply import context_lint as context_lint
from .context_proposals import context_preview as context_preview
from .context_proposals import context_propose as context_propose
from .context_proposals import context_receipt as context_receipt
from .context_owner_preview import context_owner_preview as context_owner_preview
from .context_owner_views import context_packs_preview as context_packs_preview
from .context_owner_views import context_packs_propose as context_packs_propose
from .context_owner_views import context_starter_packs as context_starter_packs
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
from .history_recovery import history_apply as history_apply
from .history_recovery import history_operation as history_operation
from .history_recovery import history_preview as history_preview
from .history_recovery import history_undo as history_undo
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
from .glossary_triage import apply_owner_glossary_bulk as _apply_owner_glossary_bulk
from .glossary_triage import background_execution as background_execution
from .glossary_triage import glossary_reject_proposed as glossary_reject_proposed
from .glossary_triage import pending_glossary_triage_drafts as pending_glossary_triage_drafts
from .glossary_triage import stage_glossary_triage_draft as stage_glossary_triage_draft
from .skill_migration import pending_skill_migration_drafts as pending_skill_migration_drafts
from .skill_migration import stage_skill_migration_draft as stage_skill_migration_draft
from .history_archive import rotate as rotate
from .lifecycle import archive_record as archive_record
from .lifecycle import delete_record as delete_record
from .lifecycle import find_references as find_references
from .lifecycle import merge_people as merge_people
from .lifecycle import promote_to_project as promote_to_project
from .lifecycle import rename_record as rename_record
from .lifecycle.attribution import correct_promotion_author as correct_promotion_author
from .lifecycle.attribution import link_promotion_copy as link_promotion_copy
from .lifecycle.okr_lifecycle import prepare_okr_removal as prepare_okr_removal
from .lifecycle.rename_move import sync_card_filename as sync_card_filename
from .ops_cascade import close_with_cascade as close_with_cascade
from .ops_draft_commit import commit_draft as commit_draft
from .ops_okr import archive_okr_card as archive_okr_card
from .ops_okr import commit_prepared_okr_op as commit_prepared_okr_op
from .ops_okr import delete_okr_card as delete_okr_card
from .ops_okr import gantt_outcome as gantt_outcome
from .ops_okr import okr_create as okr_create
from .ops_okr import okr_criterion_delete as okr_criterion_delete
from .ops_okr import okr_criterion_rename as okr_criterion_rename
from .ops_okr import okr_move as okr_move
from .ops_okr import okr_order as okr_order
from .ops_okr import okr_rename as okr_rename
from .ops_okr import okr_weights as okr_weights
from .ops_okr import plan_activate as plan_activate
from .ops_okr import plan_carryover as plan_carryover
from .ops_okr import plan_close as plan_close
from .ops_okr import plan_rename as plan_rename
from .ops_okr import plan_scope as plan_scope
from .ops_okr import task_readiness as task_readiness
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
from .skills_manifest import resolve_shared_data_dir as resolve_shared_data_dir
from .vault_check import check_vault as check_vault
from .workspace import Workspace as Workspace


def _glossary_resolver(vault_root: Path) -> Callable[[Mapping[str, Any]], Mapping[str, Any]]:
    return personalization_api.make_vault_scope_resolver(vault_root)


def _glossary_scope_metadata(vault_root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return personalization_api.list_vault_scopes(vault_root)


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
    with storage.vault_lock(vault_root, write=False):
        directions, projects = _glossary_scope_metadata(vault_root)
    triage_drafts = pending_glossary_triage_drafts(vault_root)
    return personalization_api.glossary_owner_proposals(
        vault_root, filters, directions=directions, projects=projects,
        pending_triage_drafts=triage_drafts, scope_resolver=_glossary_resolver(vault_root), now=now,
    )


def glossary_owner_preview(root: str | Path, payload: Mapping[str, Any], revision: str | None = None, *, now: str | None = None) -> dict[str, Any]:
    """Preview an owner glossary mutation without writing to disk."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_owner_preview(vault_root, payload, revision, scope_resolver=_glossary_resolver(vault_root), now=now)


def glossary_owner_apply(root: str | Path, payload: Mapping[str, Any], revision: str, *, channel: str = "owner_web", now: str | None = None) -> dict[str, Any]:
    """Apply an owner glossary mutation atomically with revision check."""
    vault_root = Path(root).expanduser().resolve()
    if isinstance(payload, Mapping) and payload.get("action") in personalization_api.GLOSSARY_BULK_OWNER_ACTIONS:
        return _apply_owner_glossary_bulk(vault_root, payload, revision, channel=channel, now=now)
    return personalization_api.glossary_owner_apply(vault_root, payload, revision, channel=channel, scope_resolver=_glossary_resolver(vault_root), now=now)


def glossary_migrate_v1_preview(root: str | Path) -> dict[str, Any]:
    """Inspect legacy P5 glossary v1 cards and return a zero-write migration preview."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_migrate_v1_preview(vault_root, scope_resolver=_glossary_resolver(vault_root))


def glossary_migrate_v1_apply(root: str | Path, *, backup_dir: str | Path, now: str | None = None) -> dict[str, Any]:
    """Atomically migrate P5 glossary v1 cards to v2 after writing a SHA-256 backup."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_migrate_v1_apply(
        vault_root, backup_dir=Path(backup_dir).expanduser().resolve(),
        scope_resolver=_glossary_resolver(vault_root), now=now,
    )


def glossary_migrate_v1_rollback(root: str | Path, *, backup_dir: str | Path) -> dict[str, Any]:
    """Verify backup manifest + SHA-256 checksums and restore exact pre-migration bytes."""
    vault_root = Path(root).expanduser().resolve()
    return personalization_api.glossary_migrate_v1_rollback(vault_root, backup_dir=Path(backup_dir).expanduser().resolve())


__all__ = [
    "ConflictError",
    "ContextScopeError",
    "OpLogOutcomeUnknownError",
    "OpLogStorageUnavailableError",
    "CONTEXT_BUNDLE_DEFAULT_MAX_BYTES",
    "CONTEXT_BUNDLE_MAX_MAX_BYTES",
    "CONTEXT_BUNDLE_MIN_MAX_BYTES",
    "OpLogVisibilityError",
    "VaultVisibilityPolicy",
    "Workspace",
    "history_apply",
    "history_operation",
    "history_preview",
    "history_undo",
    "apply_inbox_draft_chunk",
    "archive_okr_card",
    "archive_record",
    "audit_dead_context_skills",
    "background_execution",
    "build_context_bundle",
    "check_after_intake",
    "check_vault",
    "close_with_cascade",
    "commit_draft",
    "commit_prepared_okr_op",
    "context_apply",
    "context_apply_owner_action",
    "context_candidates",
    "context_check",
    "context_lint",
    "context_owner_apply",
    "context_owner_detail",
    "context_owner_preview",
    "context_owner_proposals",
    "context_owner_view",
    "context_packs_preview",
    "context_packs_propose",
    "context_preview",
    "context_propose",
    "context_receipt",
    "context_resolve",
    "context_starter_packs",
    "context_target_chain",
    "context_verify",
    "correct_promotion_author",
    "create_draft",
    "delete_okr_card",
    "delete_record",
    "diff_draft",
    "discard_draft",
    "evaluate_egress",
    "find_references",
    "gantt_outcome",
    "glossary_check",
    "glossary_lookup",
    "glossary_migrate_v1_apply",
    "glossary_migrate_v1_preview",
    "glossary_migrate_v1_rollback",
    "glossary_owner_apply",
    "glossary_owner_preview",
    "glossary_owner_proposals",
    "glossary_owner_view",
    "glossary_preview",
    "glossary_propose",
    "glossary_receipt",
    "glossary_reject_proposed",
    "glossary_search",
    "install_skills",
    "link_promotion_copy",
    "list_drafts",
    "list_egress_audit",
    "list_schedule_runs",
    "merge_people",
    "okr_create",
    "okr_criterion_delete",
    "okr_criterion_rename",
    "okr_move",
    "okr_order",
    "okr_rename",
    "okr_weights",
    "ops_detach",
    "ops_gc",
    "ops_list",
    "ops_recover",
    "ops_show",
    "ops_undo",
    "overview_attention",
    "pending_drafts_summary",
    "pending_glossary_triage_drafts",
    "pending_skill_migration_drafts",
    "plan_activate",
    "plan_carryover",
    "plan_close",
    "plan_rename",
    "plan_scope",
    "prepare_inbox_draft_chunk",
    "prepare_okr_removal",
    "promote_to_project",
    "prune_drafts",
    "read_schedule_policy",
    "refresh_all",
    "rename_record",
    "resolve_draft_item",
    "resolve_shared_data_dir",
    "reverify_egress_before_send",
    "rotate",
    "schedule_run",
    "show_draft",
    "source_contexts",
    "stage_glossary_triage_draft",
    "stage_skill_migration_draft",
    "stage_weekly_review_draft",
    "sync_card_filename",
    "task_readiness",
    "validate_draft",
    "write_schedule_policy",
]
