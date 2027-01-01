"""Public personalization boundary."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..core import storage
from .context_cards import (
    inspect_context_card as inspect_context_card, parse_context_card as parse_context_card,
    serialize_context_card as serialize_context_card,
)
from .context_fast_load import load_context_selection_book as load_context_selection_book
from .context_gate import (
    LIFECYCLE_APPLY_ACTIONS as CONTEXT_LIFECYCLE_APPLY_ACTIONS,
    check_gate_thresholds as check_context_gate_thresholds,
    enrich_gate_report_with_lint as enrich_context_gate_report,
    evaluate_escalation_reasons as evaluate_context_escalation_reasons,
    is_background_source as is_context_background_source,
    validate_gate_report as validate_context_gate_report,
)
from .context_lifecycle import (
    bulk_forget_proposals as context_bulk_forget_proposals,
    plan_forget as plan_forget,
    proposal_references_any as proposal_references_any,
    snapshot_card as snapshot_card,
)
from .context_lint import (
    compute_body_hash as compute_context_body_hash,
    count_skill_tokens as count_context_skill_tokens,
    lint_context_change as lint_context_change,
)
from .context_migration_core import (
    MAX_MIGRATION_OPS as MAX_SKILL_MIGRATION_OPS,
    MIGRATION_ACTIONS as SKILL_MIGRATION_ACTIONS,
    count_migration_by_action as count_skill_migration_by_action,
    op_target_ids as skill_migration_op_target_ids,
    parse_migration_stage_payload as parse_skill_migration_payload,
    select_migration_ops as select_skill_migration_ops,
    validate_migration_op as validate_skill_migration_op,
)
from .context_migration_exec import (
    apply_migration_ops_to_book as apply_skill_migration_ops,
    evaluate_migration_rows as evaluate_skill_migration_rows,
)
from .context_model import (
    APPROVED_VIA_VALUES as APPROVED_VIA_VALUES,
    AUDIENCE_VALUES as AUDIENCE_VALUES,
    CONTEXT_ISSUE_CODES as CONTEXT_ISSUE_CODES, CONTEXT_OPERATIONS as CONTEXT_OPERATIONS,
    CONTEXT_WEB_SECTION_HASH as CONTEXT_WEB_SECTION_HASH,
    COVERAGE_VALUES as COVERAGE_VALUES, HEX64_PATTERN as HEX64_PATTERN, LIFECYCLE_STATUSES as LIFECYCLE_STATUSES,
    MATCH_VALUES as MATCH_VALUES, MAX_BODY_BYTES as MAX_BODY_BYTES, MAX_CANDIDATES as MAX_CANDIDATES,
    MAX_CONDITION_LEN as MAX_CONDITION_LEN, MAX_GROUP_LEN as MAX_GROUP_LEN,
    MAX_OPEN_PROPOSALS as MAX_OPEN_PROPOSALS, MAX_ORDER as MAX_ORDER, MAX_PACK_ITEMS as MAX_PACK_ITEMS,
    MAX_RECEIPTS as MAX_RECEIPTS,
    MAX_TITLE_LEN as MAX_TITLE_LEN, MAX_WHEN_NOT_LEN as MAX_WHEN_NOT_LEN,
    OPERATION_SET as OPERATION_SET, PAGE_MAX_BYTES as PAGE_MAX_BYTES, PAGE_MAX_ITEMS as PAGE_MAX_ITEMS,
    PROPOSAL_ACTIONS as PROPOSAL_ACTIONS, PROPOSAL_CHANNELS as PROPOSAL_CHANNELS,
    PROPOSAL_STATUSES as PROPOSAL_STATUSES,
    PURPOSE_VALUES as PURPOSE_VALUES, RESOLVE_MAX_BYTES as RESOLVE_MAX_BYTES,
    RESOLVE_MAX_SKILLS as RESOLVE_MAX_SKILLS, RETENTION_DAYS as RETENTION_DAYS,
    SPEC_VERSIONS as SPEC_VERSIONS,
    TARGET_KINDS as TARGET_KINDS, UUIDV4_PATTERN as UUIDV4_PATTERN, VOTE_VALUES as VOTE_VALUES,
    context_digest as context_digest,
    normalize_group_key as normalize_group_key,
    proposal_evidence_fingerprint as proposal_evidence_fingerprint,
    proposal_preview_revision as proposal_preview_revision, record_revision as record_revision,
    registry_revision as registry_revision, selection_query_revision as selection_query_revision,
    target_key as target_key,
    validate_binding_fields as validate_binding_fields, validate_body as validate_body,
    validate_condition as validate_condition, validate_eval_spec as validate_eval_spec,
    validate_group as validate_group,
    validate_hex64 as validate_hex64,
    validate_operations as validate_operations, validate_order as validate_order,
    validate_proposal_change as validate_proposal_change, validate_skill_fields as validate_skill_fields,
    validate_spec_version as validate_spec_version,
    validate_target_shape as validate_target_shape, validate_title as validate_title,
    validate_uuidv4 as validate_uuidv4, validate_valid_until as validate_valid_until,
    validate_when_not as validate_when_not,
)
from .context_proposals import (
    ScopeResolver as ScopeResolver, compute_proposal_evidence_fingerprint as compute_proposal_evidence_fingerprint,
    lookup_reference as context_lookup_reference, preview_proposal as context_preview_proposal,
    propose_change as context_propose_change, read_receipt as context_read_receipt,
)
from .context_repo import (
    ContextBook as ContextBook, ScopeChecker as ScopeChecker, card_path_for as card_path_for,
    check_context_issues as check_context_issues,
    is_context_rel_path as is_context_rel_path,
    load_context, read_context_control_status as read_context_control_status,
    version_path as version_path,
)
from .context_selection import (
    context_candidates as context_candidates, context_resolve as context_resolve, context_verify as context_verify,
    validate_candidates_query as validate_candidates_query, validate_resolve_query as validate_resolve_query,
)
from .context_stage import (
    approved_snapshot_card as approved_snapshot_card,
    save_binding as context_save_binding,
    save_pair as context_save_pair,
    save_skill as context_save_skill,
)
from .context_usage import (
    DEAD_SKILL_DAYS as CONTEXT_DEAD_SKILL_DAYS,
    compute_dead_skills as compute_dead_context_skills,
    count_legacy_spec_skills as count_legacy_spec_skills,
    read_context_usage as read_context_usage,
    record_skill_triggers as record_context_skill_triggers,
)
from .context_packs import (
    STARTER_PACK_IDS as STARTER_PACK_IDS,
    STARTER_PACK_LANGUAGES as STARTER_PACK_LANGUAGES,
    build_starter_pack_changes as build_starter_pack_changes,
    get_starter_pack_skills as get_starter_pack_skills,
    list_starter_packs as list_starter_packs,
    plan_pack_proposals as plan_pack_proposals,
    propose_pack_changes as propose_pack_changes,
    starter_packs_catalog as starter_packs_catalog,
)
from .context_transitions import (
    apply_owner_action as context_apply_owner_action, configure as context_configure,
    context_owner_detail_data as context_owner_detail_data,
    context_owner_proposals_data as context_owner_proposals_data,
    context_owner_view_data as context_owner_view_data,
    forget_record as context_forget_record,
    pause_record as context_pause_record,
    prepare_scope_break_changes as prepare_scope_break_changes,
    resume_record as context_resume_record,
    revoke_record as context_revoke_record,
)
from .glossary_batch import (
    parse_reject_proposed_payload as parse_glossary_reject_payload,
    parse_triage_stage_payload as parse_glossary_triage_payload,
    select_triage_ops as select_glossary_triage_ops,
)
from .glossary_migration import (
    glossary_migrate_v1_apply as glossary_migrate_v1_apply,
    glossary_migrate_v1_preview as glossary_migrate_v1_preview,
    glossary_migrate_v1_rollback as glossary_migrate_v1_rollback,
)
from .glossary_model import (
    CARD_FIELD_KEYS as CARD_FIELD_KEYS,
    GLOSSARY_ARCHIVE_REASONS as GLOSSARY_ARCHIVE_REASONS,
    GLOSSARY_CARDS_DIR as GLOSSARY_CARDS_DIR, GLOSSARY_CONTROL_PATH as GLOSSARY_CONTROL_PATH,
    GLOSSARY_ORIGINS as GLOSSARY_ORIGINS, GLOSSARY_OWNER_ACTIONS as GLOSSARY_OWNER_ACTIONS,
    GLOSSARY_SCOPES as GLOSSARY_SCOPES, GLOSSARY_STATE_DIR as GLOSSARY_STATE_DIR,
    GLOSSARY_STATUSES as GLOSSARY_STATUSES, GLOSSARY_VISIBILITIES as GLOSSARY_VISIBILITIES,
    MAX_ALIASES as GLOSSARY_MAX_ALIASES, MAX_BULK_ITEMS as GLOSSARY_MAX_BULK_ITEMS,
    MAX_SEARCH_LIMIT, MAX_SOURCES as GLOSSARY_MAX_SOURCES, norm_term as norm_term,
    pick_alias_key as pick_alias_key, scope_fingerprint as scope_fingerprint,
    validate_aliases as validate_glossary_aliases, validate_proposal_origin as validate_proposal_origin,
    validate_sources as validate_glossary_sources, validate_term_fields as validate_glossary_term_fields,
    validate_uuidv4 as _validate_glossary_uuid,
)
from .glossary_ops import (
    BULK_OWNER_ACTIONS as GLOSSARY_BULK_OWNER_ACTIONS,
    archive_glossary_state as archive_glossary_state,
    archive_proposed_ids as archive_proposed_ids,
    build_forget_plan, check_access, collect_proposal_rows as collect_glossary_proposal_rows,
    compute_proposal_counts as compute_glossary_proposal_counts,
    defer_proposed_ids as defer_proposed_ids,
    dispatch_owner_action as dispatch_glossary_owner_action,
    drop_queue_entry as drop_glossary_queue_entry,
    filter_glossary_rows as filter_glossary_rows,
    filter_owner_proposals as _filter_owner_proposals,
    glossary_lookup as _glossary_lookup, glossary_propose as _glossary_propose,
    glossary_search as _glossary_search, is_fresh_retention,
    list_stale_proposed_ids as list_stale_proposed_ids,
    map_channel as map_glossary_channel,
    parse_glossary_query as parse_glossary_query, prepare_proposal, queue_proposal_view,
    resolve_glossary_scope as resolve_glossary_scope,
    resolve_payload_origin as resolve_glossary_payload_origin,
    sync_queue_from_book as sync_glossary_queue_from_book,
)
from .glossary_repo import (
    GlossaryBook as GlossaryBook, count_legacy_p5_files as count_legacy_p5_files,
    is_glossary_rel_path as is_glossary_rel_path,
    load_glossary as load_glossary,
)
from .glossary_triage_core import (
    TRIAGE_ACTIONS as GLOSSARY_TRIAGE_ACTIONS,
    TRIAGE_REASON_CODES as GLOSSARY_TRIAGE_REASON_CODES,
    apply_triage_ops_to_book as apply_glossary_triage_ops,
    count_by_action as count_glossary_triage_by_action,
    evaluate_triage_rows as evaluate_glossary_triage_rows,
    find_intra_draft_conflicts as find_glossary_intra_draft_conflicts,
    validate_reject_item_schema as validate_glossary_reject_item,
    validate_triage_operation as validate_glossary_triage_op,
)
from .glossary_visibility import (
    glossary_settings as glossary_settings,
    unique_source_count as glossary_unique_source_count,
)
from .glossary_scope import (
    list_vault_scopes as list_vault_scopes,
    make_vault_scope_resolver as make_vault_scope_resolver,
)
from .schedule_policy import (
    EGRESS_MODES as EGRESS_MODES, SCHEDULE_JOBS as SCHEDULE_JOBS,
    SCHEDULE_POLICY_PATH as SCHEDULE_POLICY_PATH, parse_schedule_policy_bytes as _parse_schedule_policy_bytes,
    read_schedule_policy as _read_schedule_policy, validate_schedule_policy as _validate_schedule_policy,
    write_schedule_policy as _write_schedule_policy,
)

from .primitives import need as _need

Row = dict[str, Any]
GlossaryScopeResolver = ScopeResolver
_BEFORE_KEYS = ("id", "term", "scope", "scopeId", "status", "aliases", "definition", "outputForm", "question", "sources")


def _glossary_counts(book: GlossaryBook) -> dict[str, int]:
    counts = {"active": 0, "proposed": 0, "archived": 0}
    for item in book.items.values():
        if (st := str(item["status"])) in counts:
            counts[st] += 1
    counts["proposed"] += sum(1 for q in book.control["proposalsQueue"] if str(q["proposalId"]) not in book.items)
    return counts


def _before_snapshot(book: GlossaryBook, raw_id: Any) -> dict[str, Any] | None:
    if not isinstance(raw_id, str) or not raw_id:
        return None
    if raw_id in book.items:
        view = book.item_view(raw_id)
        return {k: view[k] for k in _BEFORE_KEYS}
    if (q_hit := next((q for q in book.control["proposalsQueue"] if q.get("proposalId") == raw_id), None)) is not None:
        view = queue_proposal_view(book, q_hit)
        return {k: view[k] for k in _BEFORE_KEYS}
    return None


def load_context_book(
    root: Path, *, now: str | None = None, scope_checker: ScopeChecker | None = None,
    require_scopes: bool = True, use_lock: bool = False, fast: bool = False,
) -> ContextBook:
    """Load ContextBook cleanly without writing anything on empty/read-only vaults."""
    if fast:
        return load_context_selection_book(root, now=now, scope_checker=scope_checker, use_lock=use_lock)
    return load_context(root, now=now, scope_checker=scope_checker, require_scopes=require_scopes, use_lock=use_lock)


def glossary_lookup(
    root: Path | str, query: Mapping[str, Any] | None = None, *, terms: Sequence[str] | None = None,
    direction_id: str | None = None, project_id: str | None = None, include_proposed: bool = True,
    audience: str = "owner", without_personalization: bool = False,
    scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Batch lookup up to 50 terms/aliases across active and proposed glossary cards."""
    vault_root = Path(root).expanduser().resolve()
    return _glossary_lookup(
        vault_root, query, terms=terms, direction_id=direction_id, project_id=project_id,
        include_proposed=include_proposed, audience=audience, without_personalization=without_personalization,
        scope_resolver=scope_resolver or make_vault_scope_resolver(vault_root), now=now,
    )


def glossary_search(
    root: Path | str, filters: Mapping[str, Any] | None = None, *, query: str | None = None, scope: str | None = None,
    scope_id: str | None = None, status: str | None = None, limit: int | None = None, offset: int | None = None,
    audience: str = "owner", without_personalization: bool = False,
    scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Search and paginate glossary entries."""
    return _glossary_search(
        root, filters, query=query, scope=scope, scope_id=scope_id, status=status, limit=limit, offset=offset,
        audience=audience, without_personalization=without_personalization, scope_resolver=scope_resolver, now=now,
    )


def glossary_preview(
    root: Path | str, payload: Mapping[str, Any], *, scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Preview an agent glossary proposal ('save_term' or 'add_alias') without disk writes."""
    _need(isinstance(payload, Mapping) and not (set(payload.keys()) - {"audience", "change", "withoutPersonalization", "origin"}) and "change" in payload, "invalid_fields")
    if not check_access(payload.get("audience"), payload.get("withoutPersonalization", False)):
        return {"status": "disabled"}
    vault_root = Path(root).expanduser().resolve()
    resolver = scope_resolver or make_vault_scope_resolver(vault_root)
    with storage.vault_lock(vault_root, write=False):
        book = load_glossary(vault_root, now=now, scope_resolver=resolver, require_scopes=True, use_lock=False)
        _need(not book.fatal, "damaged")
        if not book.control["enabled"] or not book.control["proposals"]:
            return {"status": "disabled"}
        norm, prev_rev, conflicts, _ = prepare_proposal(book, payload["change"], resolver)
        resolve_glossary_payload_origin(payload, norm)
        return {"status": "preview", "revision": prev_rev, "dataOnly": True, "conflicts": conflicts, "change": norm}


def glossary_propose(
    root: Path | str, payload: Mapping[str, Any], *, channel: str = "cli",
    scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Submit an idempotent agent glossary proposal into proposalsQueue (never activates)."""
    vault_root = Path(root).expanduser().resolve()
    return _glossary_propose(
        vault_root, payload, channel=channel,
        scope_resolver=scope_resolver or make_vault_scope_resolver(vault_root), now=now,
    )


def glossary_receipt(
    root: Path | str, payload: Mapping[str, Any] | None = None, *, request_id: str | None = None,
    audience: str = "owner", without_personalization: bool = False, now: str | None = None,
) -> dict[str, Any]:
    """Read idempotent proposal receipt status ('proposed' | 'missing' | 'gone' | 'disabled')."""
    if payload is not None:
        _need(isinstance(payload, Mapping) and not (set(payload.keys()) - {"audience", "requestId", "request_id", "withoutPersonalization"}), "invalid_fields")
        request_id = pick_alias_key(payload, "requestId", "request_id", request_id)
        audience, without_personalization = payload.get("audience", audience), payload.get("withoutPersonalization", without_personalization)
    if not check_access(audience, without_personalization):
        return {"status": "disabled"}
    req_id = _validate_glossary_uuid(request_id)
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        book = load_glossary(vault_root, now=now, require_scopes=False, use_lock=False)
        _need(not book.fatal, "damaged")
        if not book.initialized:
            return {"status": "missing"}
        if not book.control["enabled"] or not book.control["proposals"]:
            return {"status": "disabled"}
        if (gone_at := book.control["gone"].get(req_id)) is not None and is_fresh_retention(book.now, gone_at):
            return {"status": "gone"}
        if (row := book.control["receipts"].get(req_id)) is not None and is_fresh_retention(book.now, row["createdAt"]):
            return {"status": "proposed", "id": row["id"], "action": row["action"], "revision": row["revision"], "requestId": req_id, "createdAt": row["createdAt"]}
        return {"status": "missing"}


def glossary_check(
    root: Path | str, *, scope_resolver: ScopeResolver | None = None, use_lock: bool = True, now: str | None = None,
) -> dict[str, Any]:
    """Run PII-free Glossary integrity check + legacy P5 file count."""
    vault_root = Path(root).expanduser().resolve()

    def _run() -> dict[str, Any]:
        legacy_count = count_legacy_p5_files(vault_root)
        book = load_glossary(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=(scope_resolver is not None), use_lock=False)
        issues = [{"code": code, "count": count} for code, count in sorted(book.issue_counts.items())]
        return {"status": "damaged" if book.fatal else ("needs_review" if issues else "ok"), "counts": _glossary_counts(book), "issues": issues, "legacyP5Count": legacy_count}

    if use_lock:
        with storage.vault_lock(vault_root, write=False):
            return _run()
    return _run()


def glossary_owner_view(
    root: Path | str, filters: Mapping[str, Any] | None = None, *,
    directions: Sequence[Mapping[str, Any]] = (), projects: Sequence[Mapping[str, Any]] = (),
    scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Return paginated owner Glossary table view with counts, issues, and legacyP5Count."""
    q_spec = parse_glossary_query(filters)
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        book = load_glossary(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=(scope_resolver is not None), use_lock=False)
        if book.fatal:
            raise ValueError("damaged")
        items, total, next_offset = filter_glossary_rows(book, q_spec, status_key="lifecycleStatus")
        proposal_counts = compute_glossary_proposal_counts(collect_glossary_proposal_rows(book))
        return {
            "dataOnly": True, "enabled": bool(book.control["enabled"]), "proposals": bool(book.control["proposals"]),
            "settings": book.settings(), "revision": book.revision(),
            "counts": _glossary_counts(book), "proposalCounts": proposal_counts,
            "directions": [dict(d) for d in directions], "projects": [dict(p) for p in projects],
            "issues": [{"code": c, "count": n} for c, n in sorted(book.issue_counts.items())],
            "legacyP5Count": count_legacy_p5_files(vault_root), "items": items, "total": total, "nextOffset": next_offset,
        }


def glossary_owner_proposals(
    root: Path | str, filters: Mapping[str, Any] | None = None, *,
    directions: Sequence[Mapping[str, Any]] = (), projects: Sequence[Mapping[str, Any]] = (),
    pending_triage_drafts: Sequence[Mapping[str, Any]] = (),
    scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Return paginated open glossary proposals for Inbox & owner review."""
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        book = load_glossary(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=(scope_resolver is not None), use_lock=False)
        if book.fatal:
            raise ValueError("damaged")
        items, total, offset, limit, next_offset, proposal_counts = _filter_owner_proposals(book, filters)
        return {
            "dataOnly": True, "revision": book.revision(), "enabled": bool(book.control["enabled"]),
            "proposals": bool(book.control["proposals"]), "settings": book.settings(),
            "proposalCounts": proposal_counts,
            "pendingTriageDrafts": [dict(d) for d in pending_triage_drafts],
            "directions": [dict(d) for d in directions], "projects": [dict(p) for p in projects],
            "total": total, "offset": offset, "limit": limit, "nextOffset": next_offset, "items": items,
        }


def glossary_owner_preview(
    root: Path | str, payload: Mapping[str, Any], revision: str | None = None, *,
    scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Preview an owner Glossary mutation in-memory without writing to disk."""
    _need(isinstance(payload, Mapping) and payload.get("action") in GLOSSARY_OWNER_ACTIONS, "invalid_fields")
    vault_root = Path(root).expanduser().resolve()
    resolver = scope_resolver or make_vault_scope_resolver(vault_root)
    with storage.vault_lock(vault_root, write=False):
        book = load_glossary(vault_root, now=now, scope_resolver=resolver, require_scopes=True, use_lock=False)
        _need(not book.fatal, "damaged")
        cur_rev = book.revision()
        _need(revision is None or revision == cur_rev, "stale_revision")
        action = str(payload.get("action"))
        forget_plan: dict[str, Any] | None = None
        if action == "forget":
            forget_plan = build_forget_plan(book, str(payload.get("id") or payload.get("proposalId") or ""))
            before = _before_snapshot(book, forget_plan["id"])
        elif action == "save":
            before = _before_snapshot(book, payload.get("id"))
        elif action == "merge_alias":
            before = _before_snapshot(book, payload.get("targetTermId"))
        elif action == "accept":
            raw_pid = payload.get("id") or payload.get("proposalId")
            q_hit = next((q for q in book.control["proposalsQueue"] if q.get("proposalId") == raw_pid), None)
            before = _before_snapshot(book, q_hit["targetTermId"] if (q_hit is not None and q_hit.get("targetTermId") is not None) else raw_pid)
        elif action in ("archive", "restore", "reconcile"):
            before = _before_snapshot(book, payload.get("id") or payload.get("proposalId"))
        else:
            before = None
        res = dispatch_glossary_owner_action(book, payload, "owner_web", resolver)
        out: dict[str, Any] = {
            "revision": cur_rev, "action": res["action"], "valid": True, "dataOnly": True, "before": before,
            "summary": {"changed": res["changed"], "id": res.get("id"), **({"count": res["count"]} if "count" in res else {})},
            "conflicts": [],
            **{k: res[k] for k in ("id", "item", "count", "items", "settings") if k in res},
        }
        if forget_plan is not None:
            out["forgetPlan"] = forget_plan
            out.setdefault("item", forget_plan["item"])
        return out


def glossary_owner_apply(
    root: Path | str, payload: Mapping[str, Any], revision: str, *,
    channel: str = "owner_web", scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Validate revision under write_lock, apply an owner Glossary mutation, and publish atomically."""
    _need(isinstance(payload, Mapping) and payload.get("action") in GLOSSARY_OWNER_ACTIONS, "invalid_fields")
    _need(isinstance(revision, str), "stale_revision")
    via, vault_root = map_glossary_channel(channel), Path(root).expanduser().resolve()
    resolver = scope_resolver or make_vault_scope_resolver(vault_root)
    with storage.write_lock(vault_root):
        book = load_glossary(vault_root, now=now, scope_resolver=resolver, require_scopes=True, use_lock=False)
        _need(not book.fatal, "damaged")
        _need(revision == book.revision(), "stale_revision")
        res = dispatch_glossary_owner_action(book, payload, via, resolver)
        if book.changes:
            book.publish()
        return {**res, "revision": book.revision(), "dataOnly": True}


def prepare_glossary_scope_break_changes(
    root: Path, broken_target_ids: Iterable[str], *, now: str | None = None,
    scope_resolver: ScopeResolver | None = None, channel: str = "owner_web",
) -> list[tuple[Path, bytes | None, bytes]]:
    """Return atomic publish_transaction updates marking brokenScope=True for matching glossary terms."""
    via = map_glossary_channel(channel)
    if not (broken_ids := {tid for tid in broken_target_ids if isinstance(tid, str) and tid}):
        return []
    book = load_glossary(root, now=now, require_scopes=False, use_lock=False)
    if not book.initialized or book.fatal or not book.items:
        return []
    resolver = scope_resolver or make_vault_scope_resolver(root)
    changed = False
    for rec_id, item in book.items.items():
        meta = book.control["members"].get(rec_id, {})
        scope, scope_id = meta.get("scope", "vault"), meta.get("scopeId")
        if scope == "vault" or not scope_id or item.get("brokenScope") is True:
            continue
        is_broken = scope_id in broken_ids
        if not is_broken and scope == "project":
            try:
                is_broken = resolver({"mode": "scope", "scope": "project", "scopeId": scope_id}).get("directionId") in broken_ids
            except ValueError:
                pass
        if is_broken:
            item["brokenScope"], item["updatedAt"] = True, book.now
            item["events"].append({"type": "scope_broken", "at": book.now, "via": via})
            book.stage_state(rec_id, item, scope, scope_id)
            changed = True
    return [(p, b, a) for p, b, a in book.prepare_publish()[0] if a is not None] if changed else []


def check(root: Path, *, include_context: bool = True) -> list[str]:
    """Return sorted error/drift/orphan codes for Glossary (and Context Skills when include_context=True)."""
    with storage.vault_lock(root, write=False):
        gl_report = glossary_check(root, scope_resolver=make_vault_scope_resolver(root), use_lock=False)
        codes = {str(item["code"]) for item in gl_report["issues"]}
        if not include_context:
            return sorted(codes)
        ctx_report = check_context_issues(root, use_lock=False)
        ctx_codes = {str(item["code"]) for item in ctx_report["issues"]}
        if not ctx_report["complete"]:
            ctx_codes.add("context.damaged")
        return sorted(codes | ctx_codes)


def validate_schedule_policy(data: Mapping[str, Any], *, strict_egress: bool = True) -> Row:
    """Validate and normalize a schedule policy dictionary."""
    return _validate_schedule_policy(data, strict_egress=strict_egress)


def validate_schedule_policy_bytes(raw: bytes, *, strict_egress: bool = True) -> Row:
    """Parse and validate raw Settings/Schedule.md bytes."""
    return _parse_schedule_policy_bytes(raw, strict_egress=strict_egress)


def read_schedule_policy(root: Path | str, *, strict: bool = False) -> Row:
    """Read Settings/Schedule.md under read lock, defaulting to fail-closed local_only."""
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        return _read_schedule_policy(vault_root, strict=strict)


def write_schedule_policy(root: Path | str, data: Mapping[str, Any], *, expected_revision: str | None = None) -> Row:
    """Validate and atomically write Settings/Schedule.md (owner-gated)."""
    return _write_schedule_policy(Path(root).expanduser().resolve(), data, expected_revision=expected_revision)


__all__ = [
    "APPROVED_VIA_VALUES", "AUDIENCE_VALUES",
    "CARD_FIELD_KEYS",
    "CONTEXT_DEAD_SKILL_DAYS", "CONTEXT_ISSUE_CODES", "CONTEXT_LIFECYCLE_APPLY_ACTIONS", "CONTEXT_OPERATIONS", "CONTEXT_WEB_SECTION_HASH", "COVERAGE_VALUES", "ContextBook", "EGRESS_MODES",
    "GLOSSARY_ARCHIVE_REASONS", "GLOSSARY_BULK_OWNER_ACTIONS", "GLOSSARY_CARDS_DIR", "GLOSSARY_CONTROL_PATH",
    "GLOSSARY_MAX_ALIASES", "GLOSSARY_MAX_BULK_ITEMS", "GLOSSARY_MAX_SOURCES", "GLOSSARY_ORIGINS",
    "GLOSSARY_OWNER_ACTIONS", "GLOSSARY_SCOPES", "GLOSSARY_STATE_DIR", "GLOSSARY_STATUSES",
    "GLOSSARY_TRIAGE_ACTIONS", "GLOSSARY_TRIAGE_REASON_CODES", "GLOSSARY_VISIBILITIES",
    "GlossaryBook", "GlossaryScopeResolver", "HEX64_PATTERN", "LIFECYCLE_STATUSES", "MATCH_VALUES",
    "MAX_BODY_BYTES", "MAX_CANDIDATES", "MAX_CONDITION_LEN", "MAX_GROUP_LEN", "MAX_OPEN_PROPOSALS",
    "MAX_ORDER", "MAX_PACK_ITEMS", "MAX_RECEIPTS", "MAX_SKILL_MIGRATION_OPS",
    "MAX_TITLE_LEN", "MAX_WHEN_NOT_LEN", "OPERATION_SET", "PAGE_MAX_BYTES", "PAGE_MAX_ITEMS",
    "PROPOSAL_ACTIONS", "PROPOSAL_CHANNELS", "PROPOSAL_STATUSES", "PURPOSE_VALUES", "RESOLVE_MAX_BYTES", "RESOLVE_MAX_SKILLS",
    "RETENTION_DAYS", "SCHEDULE_JOBS", "SCHEDULE_POLICY_PATH", "SKILL_MIGRATION_ACTIONS", "SPEC_VERSIONS", "STARTER_PACK_IDS", "STARTER_PACK_LANGUAGES", "ScopeResolver",
    "TARGET_KINDS", "UUIDV4_PATTERN", "VOTE_VALUES",
    "apply_glossary_triage_ops", "apply_skill_migration_ops", "approved_snapshot_card", "archive_glossary_state", "archive_proposed_ids", "build_starter_pack_changes", "card_path_for", "check", "check_context_gate_thresholds", "check_context_issues", "collect_glossary_proposal_rows", "compute_context_body_hash", "compute_dead_context_skills", "compute_glossary_proposal_counts", "compute_proposal_evidence_fingerprint",
    "context_apply_owner_action", "context_bulk_forget_proposals", "context_candidates", "context_configure", "context_digest",
    "context_forget_record", "context_lookup_reference", "context_owner_detail_data", "context_owner_proposals_data",
    "context_owner_view_data", "context_pause_record", "context_preview_proposal", "context_propose_change",
    "context_read_receipt", "context_resolve", "context_resume_record", "context_revoke_record",
    "context_save_binding", "context_save_pair", "context_save_skill", "context_verify",
    "count_context_skill_tokens", "count_glossary_triage_by_action", "count_legacy_p5_files", "count_legacy_spec_skills", "count_skill_migration_by_action", "defer_proposed_ids", "dispatch_glossary_owner_action", "drop_glossary_queue_entry", "enrich_context_gate_report", "evaluate_context_escalation_reasons", "evaluate_glossary_triage_rows", "evaluate_skill_migration_rows", "filter_glossary_rows", "find_glossary_intra_draft_conflicts",
    "get_starter_pack_skills", "glossary_check", "glossary_lookup", "glossary_migrate_v1_apply", "glossary_migrate_v1_preview",
    "glossary_migrate_v1_rollback", "glossary_owner_apply", "glossary_owner_preview",
    "glossary_owner_proposals", "glossary_owner_view", "glossary_preview", "glossary_propose",
    "glossary_receipt", "glossary_search", "glossary_settings", "glossary_unique_source_count", "inspect_context_card", "is_context_background_source", "is_context_rel_path", "is_glossary_rel_path", "lint_context_change", "list_stale_proposed_ids", "list_starter_packs", "list_vault_scopes", "load_context_book",
    "load_context_selection_book", "load_glossary", "make_vault_scope_resolver", "map_glossary_channel", "norm_term",
    "normalize_group_key", "parse_context_card", "parse_glossary_query", "parse_glossary_reject_payload", "parse_glossary_triage_payload", "parse_skill_migration_payload", "pick_alias_key", "plan_forget", "plan_pack_proposals", "prepare_glossary_scope_break_changes",
    "prepare_scope_break_changes", "proposal_evidence_fingerprint", "proposal_preview_revision",
    "proposal_references_any", "propose_pack_changes", "read_context_control_status", "read_context_usage", "read_schedule_policy", "record_context_skill_triggers", "record_revision",
    "registry_revision", "resolve_glossary_payload_origin", "resolve_glossary_scope", "scope_fingerprint", "select_glossary_triage_ops", "select_skill_migration_ops", "selection_query_revision", "serialize_context_card", "skill_migration_op_target_ids", "snapshot_card", "starter_packs_catalog", "sync_glossary_queue_from_book", "target_key", "validate_binding_fields",
    "validate_body", "validate_candidates_query", "validate_condition", "validate_context_gate_report", "validate_eval_spec", "validate_glossary_aliases", "validate_glossary_reject_item", "validate_glossary_sources", "validate_glossary_term_fields", "validate_glossary_triage_op", "validate_group", "validate_hex64",
    "validate_operations", "validate_order", "validate_proposal_change", "validate_proposal_origin", "validate_resolve_query",
    "validate_schedule_policy", "validate_schedule_policy_bytes", "validate_skill_fields", "validate_skill_migration_op", "validate_spec_version",
    "validate_target_shape", "validate_title", "validate_uuidv4", "validate_valid_until", "validate_when_not", "version_path", "write_schedule_policy",
]
