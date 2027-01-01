"""Vault-level orchestration for situational context skills (locks, scope resolution, and transactions)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..core import storage
from ..personalization import api as personalization_api
from . import context_gate_apply, context_owner_views, context_targets, skill_migration
from .context_owner_preview import context_owner_preview as context_owner_preview
from .context_proposals import (
    context_preview as context_preview,
    context_propose as context_propose,
    context_receipt as context_receipt,
)

_VIEW_FILTER_KEYS = frozenset({"target", "skillId", "skill_id", "kind", "targetKind", "status", "query", "offset", "limit"})
_PROPOSAL_FILTER_KEYS = frozenset({"offset", "limit"})
_VALID_VIEW_STATUSES = frozenset({"active", "paused", "revoked", "expired", "needs_review"})
_VALID_VIEW_KINDS = frozenset({"context_skill", "context_binding"})
_VALID_TARGET_KINDS = frozenset(context_targets.TARGET_KINDS)


def _vault_root(root: str | Path) -> Path:
    return Path(root).expanduser().resolve()


def _validate_view_filters(filters: Mapping[str, Any] | None) -> dict[str, Any]:
    if filters is None:
        return {"target": None, "skill_id": None, "kind": None, "target_kind": None, "status": None, "query": None, "offset": 0, "limit": 20}
    if not isinstance(filters, Mapping) or (set(filters.keys()) - _VIEW_FILTER_KEYS):
        raise ValueError("invalid_fields")
    if "skillId" in filters and "skill_id" in filters:
        raise ValueError("invalid_fields")
    skill_id = filters.get("skillId", filters.get("skill_id"))
    if skill_id is not None and not isinstance(skill_id, str):
        raise ValueError("invalid_fields")
    kind = filters.get("kind")
    if kind is not None and (not isinstance(kind, str) or kind not in _VALID_VIEW_KINDS):
        raise ValueError("invalid_fields")
    target_kind = filters.get("targetKind")
    if target_kind is not None and (not isinstance(target_kind, str) or target_kind not in _VALID_TARGET_KINDS):
        raise ValueError("invalid_fields")
    status = filters.get("status")
    if status is not None and (not isinstance(status, str) or status not in _VALID_VIEW_STATUSES):
        raise ValueError("invalid_fields")
    query = filters.get("query")
    if query is not None and not isinstance(query, str):
        raise ValueError("invalid_fields")
    return {
        "target": filters.get("target"),
        "skill_id": skill_id,
        "kind": kind,
        "target_kind": target_kind,
        "status": status,
        "query": query,
        "offset": filters.get("offset", 0),
        "limit": filters.get("limit", 20),
    }


def _empty_selection_result(action: str, status: str) -> dict[str, Any]:
    if action == "candidates":
        return {"status": status, "candidates": []}
    return {"status": status, "selected": [], "omitted": []}


def load_fast_context_book_if_enabled(
    vault_root: Path,
    session: context_targets.TargetResolverSession,
    *,
    audience: str,
    without_personalization: bool,
    now: str | None = None,
) -> tuple[str | None, personalization_api.ContextBook | None]:
    """Check audience/control status and fast-load ContextBook under caller's read lock."""
    if audience != "owner" or without_personalization:
        return "disabled", None
    ctrl_status = personalization_api.read_context_control_status(vault_root, use_lock=False)
    status = ctrl_status.get("status")
    if status in ("damaged", "incompatible"):
        return str(status), None
    if not ctrl_status.get("enabled", False):
        return "disabled", None
    book = personalization_api.load_context_book(
        vault_root, now=now, scope_checker=session.scope_checker(), require_scopes=False, use_lock=False, fast=True,
    )
    return None, book


def _run_context_selection(
    root: str | Path, query: Mapping[str, Any], *, action: str, now: str | None = None,
) -> dict[str, Any]:
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        try:
            norm = (
                personalization_api.validate_candidates_query(query)
                if action == "candidates"
                else personalization_api.validate_resolve_query(query)
            )
        except ValueError as exc:
            if str(exc) == "invalid_scope":
                return _empty_selection_result(action, "invalid_scope")
            raise
        session = context_targets.TargetResolverSession(vault_root)
        gate_status, book = load_fast_context_book_if_enabled(
            vault_root,
            session,
            audience=norm["audience"],
            without_personalization=norm["withoutPersonalization"],
            now=now,
        )
        if gate_status is not None or book is None:
            return _empty_selection_result(action, gate_status or "disabled")
        try:
            target_resolution = context_owner_views.resolve_target(session, norm["target"])
        except context_targets.ContextScopeError:
            return _empty_selection_result(action, "invalid_scope")
        if action == "candidates":
            return personalization_api.context_candidates(book, norm, target_resolution)
        if action == "resolve":
            res = personalization_api.context_resolve(book, norm, target_resolution, include_bodies=True)
            if res.get("status") == "ok" and res.get("selected"):
                skill_ids = [
                    str(row["skillId"])
                    for row in res["selected"]
                    if isinstance(row, Mapping) and isinstance(row.get("skillId"), str)
                ]
                if skill_ids:
                    personalization_api.record_context_skill_triggers(vault_root, skill_ids, now=book.now)
            return res
        return personalization_api.context_verify(book, norm, target_resolution)


def context_candidates(root: str | Path, query: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Return paginated situational context skill candidates under a shared vault read lock."""
    return _run_context_selection(root, query, action="candidates", now=now)


def context_resolve(root: str | Path, query: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Resolve and return verified situational context skill bodies under a shared vault read lock."""
    return _run_context_selection(root, query, action="resolve", now=now)


def context_verify(root: str | Path, query: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Re-verify selected situational context skills without bodies under a shared vault read lock."""
    return _run_context_selection(root, query, action="verify", now=now)


def context_check(root: str | Path) -> dict[str, Any]:
    """Run full situational context integrity diagnostics under a shared vault read lock."""
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        return personalization_api.check_context_issues(
            vault_root, scope_checker=session.scope_checker(normalize_error_code=True), use_lock=False,
        )


def context_apply_owner_action(
    root: str | Path, payload: Mapping[str, Any], *, expected_revision: str | None = None,
    reserved_ids: Mapping[str, str] | None = None, expected_target_fp: str | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Validate revisions and target scopes under write_lock, apply owner action, and publish atomically."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("action"), str):
        raise ValueError("invalid_fields")
    if payload["action"] == "bulk_forget_proposals":
        if expected_revision is None:
            raise ValueError("stale_revision")
        return context_gate_apply.apply_owner_bulk_forget_proposals(root, payload, expected_revision, now=now)
    vault_root = _vault_root(root)
    with storage.write_lock(vault_root):
        session = context_targets.TargetResolverSession(vault_root)
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, normalize_error_code=True)
        if book.fatal:
            raise ValueError("damaged")
        if expected_revision is not None and expected_revision != book.revision():
            raise ValueError("stale_revision")
        scope_fp, verified_target_fp = context_owner_views.resolve_action_scopes(
            session, book, payload, need_target_fp=expected_target_fp is not None,
        )
        if expected_target_fp is not None and verified_target_fp != expected_target_fp:
            raise ValueError("stale_revision")
        result = personalization_api.context_apply_owner_action(
            book, payload, scope_fingerprint=scope_fp, reserved_ids=reserved_ids,
            scope_resolver=session.scope_checker(normalize_error_code=True), channel="owner_web",
        )
        book.publish()
        return {**result, "revision": book.revision()}


def context_owner_apply(
    root: str | Path, payload: Mapping[str, Any], revision: str, *,
    reserved_ids: Mapping[str, str] | None = None, expected_target_fp: str | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Apply an owner action with explicit registry revision matching SPEC § 3.2.5."""
    if not isinstance(revision, str):
        raise ValueError("stale_revision")
    return context_apply_owner_action(
        root, payload, expected_revision=revision, reserved_ids=reserved_ids,
        expected_target_fp=expected_target_fp, now=now,
    )


def context_owner_view(
    root: str | Path, filters: Mapping[str, Any] | None = None, *, now: str | None = None,
) -> dict[str, Any]:
    """Return paginated owner library projection under a shared vault read lock."""
    flt = _validate_view_filters(filters)
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        chain = context_owner_views.resolve_target(session, flt["target"])["chain"] if flt["target"] is not None else None
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, normalize_error_code=True)
        usage = personalization_api.read_context_usage(vault_root)
        out = personalization_api.context_owner_view_data(
            book, chain=chain, skill_id=flt["skill_id"], status=flt["status"],
            kind=flt["kind"], target_kind=flt["target_kind"],
            query=flt["query"], offset=flt["offset"], limit=flt["limit"], usage=usage,
        )
        out["targetTitles"] = context_owner_views.view_target_titles(session, out)
        return out


def context_owner_detail(
    root: str | Path, identifier: str, *, version: int | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Return full owner detail view for a context record under a shared vault read lock."""
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, normalize_error_code=True)
        out = personalization_api.context_owner_detail_data(book, identifier, version=version)
        out["targetTitles"] = context_owner_views.detail_target_titles(session, out)
        return out


def context_owner_proposals(
    root: str | Path, filters: Mapping[str, Any] | None = None, *, now: str | None = None,
) -> dict[str, Any]:
    """Return paginated Inbox proposals projection for context skills under a shared vault read lock."""
    if filters is None:
        offset, limit = 0, 20
    else:
        if not isinstance(filters, Mapping) or (set(filters.keys()) - _PROPOSAL_FILTER_KEYS):
            raise ValueError("invalid_fields")
        offset, limit = filters.get("offset", 0), filters.get("limit", 20)
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, normalize_error_code=True)
        out = personalization_api.context_owner_proposals_data(book, offset=offset, limit=limit)
        out["targetTitles"] = context_owner_views.proposals_target_titles(session, out)
        out["pendingMigrationDrafts"] = skill_migration.pending_skill_migration_drafts(vault_root)
        return out
