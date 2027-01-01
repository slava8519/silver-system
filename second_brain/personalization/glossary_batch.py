"""In-memory batch transitions for Glossary v2: bulk_archive, bulk_defer, archive_stale, and TTL helpers."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .glossary_model import GLOSSARY_ARCHIVE_REASONS, GLOSSARY_OWNER_ACTIONS, MAX_BULK_ITEMS, pick_alias_key, validate_uuidv4
from .glossary_repo import GlossaryBook, ScopeResolver
from .glossary_transitions import (
    archive_glossary_state,
    dispatch_owner_action as _base_dispatch_owner_action,
    drop_queue_entry,
    get_glossary_item,
    mark_gone_receipts,
    need,
)
from .glossary_visibility import compute_stale, effective_last_seen_at
from .primitives import check_personalization_access

BULK_OWNER_ACTIONS = frozenset({"bulk_archive", "bulk_defer", "archive_stale"})


def _validate_id_list(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not (1 <= len(raw) <= MAX_BULK_ITEMS):
        raise ValueError("invalid_fields")
    seen: set[str] = set()
    ids: list[str] = []
    for item in raw:
        uid = validate_uuidv4(item)
        if uid in seen:
            raise ValueError("invalid_fields")
        seen.add(uid)
        ids.append(uid)
    return ids


def _item_brief(book: GlossaryBook, rec_id: str, queue_entry: Mapping[str, Any] | None = None) -> dict[str, Any]:
    if rec_id in book.items:
        view = book.item_view(rec_id)
        return {
            "id": rec_id,
            "term": str(view["term"]),
            "status": str(view["status"]),
            "scope": str(view["scope"]),
            "scopeId": view.get("scopeId"),
        }
    assert queue_entry is not None
    return {
        "id": rec_id,
        "term": str(queue_entry.get("term") or ""),
        "status": "proposed",
        "scope": str(queue_entry.get("scope") or "vault"),
        "scopeId": queue_entry.get("scopeId"),
    }


def list_stale_proposed_ids(book: GlossaryBook) -> list[str]:
    """Return sorted IDs of non-needs_review proposed items exceeding proposedTtlDays."""
    settings = book.settings()
    if settings["proposedTtlDays"] <= 0:
        return []
    stale_ids: list[str] = []
    for rid in sorted(book.items):
        item = book.items[rid]
        if book.status(item) != "proposed":
            continue
        if compute_stale("proposed", effective_last_seen_at(item), book.now, settings):
            stale_ids.append(rid)
    return stale_ids


def archive_proposed_ids(
    book: GlossaryBook,
    rec_ids: Sequence[str],
    *,
    via: str,
    archive_reason: str,
) -> list[dict[str, Any]]:
    """Archive validated proposed (or active/queue-only if allowed) entries in-memory on GlossaryBook."""
    items_meta: list[dict[str, Any]] = []
    for rid in rec_ids:
        if rid not in book.items:
            q_hit = drop_queue_entry(book, rid)
            need(q_hit is not None, "missing")
            assert q_hit is not None
            items_meta.append(_item_brief(book, rid, q_hit))
            mark_gone_receipts(book, (rid,), (str(q_hit["requestId"]),) if q_hit.get("requestId") else ())
            continue
        item = get_glossary_item(book, rid)
        need(book.status(item) != "needs_review", "needs_review")
        need(item["status"] != "archived", "invalid_transition")
        card = book.cards[rid]
        items_meta.append(_item_brief(book, rid))
        drop_queue_entry(book, rid)
        if dep_qs := [q for q in book.control["proposalsQueue"] if q.get("targetTermId") == rid]:
            book.control["proposalsQueue"] = [q for q in book.control["proposalsQueue"] if q.get("targetTermId") != rid]
            mark_gone_receipts(
                book,
                {str(q["proposalId"]) for q in dep_qs},
                {str(q["requestId"]) for q in dep_qs if q.get("requestId")},
            )
        archive_glossary_state(book, rid, item, card["scope"], card["scopeId"], via, archive_reason=archive_reason)
    return items_meta


def defer_proposed_ids(
    book: GlossaryBook,
    rec_ids: Sequence[str],
    *,
    via: str,
) -> list[dict[str, Any]]:
    """Move proposed glossary entries to manual backlog without archiving."""
    items_meta: list[dict[str, Any]] = []
    for rid in rec_ids:
        item = get_glossary_item(book, rid)
        need(book.status(item) != "needs_review", "needs_review")
        need(item["status"] == "proposed", "invalid_transition")
        card = book.cards[rid]
        items_meta.append(_item_brief(book, rid))
        item["visibility"] = "backlog"
        item["visibilityManual"] = True
        item["updatedAt"] = book.now
        item["events"].append({"type": "deferred", "at": book.now, "via": via})
        book.stage_state(rid, item, card["scope"], card["scopeId"])
    return items_meta


def apply_bulk_archive(book: GlossaryBook, payload: Mapping[str, Any], via: str) -> dict[str, Any]:
    """Preview/apply owner bulk_archive over 1..200 IDs."""
    need(not (set(payload.keys()) - {"action", "ids", "reason"}))
    raw_reason = payload.get("reason")
    reason = "owner_archived" if raw_reason is None else raw_reason
    need(isinstance(reason, str) and reason in GLOSSARY_ARCHIVE_REASONS)
    ids = _validate_id_list(payload.get("ids"))
    items_meta = archive_proposed_ids(book, ids, via=via, archive_reason=reason)
    return {
        "changed": bool(items_meta), "action": "bulk_archive",
        "count": len(items_meta), "archivedCount": len(items_meta),
        "items": items_meta, "dataOnly": True,
    }


def apply_bulk_defer(book: GlossaryBook, payload: Mapping[str, Any], via: str) -> dict[str, Any]:
    """Preview/apply owner bulk_defer over 1..200 proposed IDs."""
    need(not (set(payload.keys()) - {"action", "ids"}))
    ids = _validate_id_list(payload.get("ids"))
    items_meta = defer_proposed_ids(book, ids, via=via)
    return {
        "changed": bool(items_meta), "action": "bulk_defer",
        "count": len(items_meta), "deferredCount": len(items_meta),
        "items": items_meta, "dataOnly": True,
    }


def apply_archive_stale(book: GlossaryBook, payload: Mapping[str, Any], via: str) -> dict[str, Any]:
    """Preview/apply owner archive_stale over all stale proposed entries."""
    need(not (set(payload.keys()) - {"action"}))
    stale_ids = list_stale_proposed_ids(book)
    if not stale_ids:
        return {"changed": False, "action": "archive_stale", "count": 0, "archivedCount": 0, "items": [], "dataOnly": True}
    items_meta = archive_proposed_ids(book, stale_ids, via=via, archive_reason="expired_unreviewed")
    return {
        "changed": True, "action": "archive_stale",
        "count": len(items_meta), "archivedCount": len(items_meta),
        "items": items_meta, "dataOnly": True,
    }


def dispatch_owner_action(
    book: GlossaryBook,
    payload: Mapping[str, Any],
    via: str,
    resolver: ScopeResolver,
) -> dict[str, Any]:
    """Apply any owner Glossary action (including bulk_archive, bulk_defer, archive_stale) in-memory."""
    need((action := payload.get("action")) in GLOSSARY_OWNER_ACTIONS)
    if action == "bulk_archive":
        return apply_bulk_archive(book, payload, via)
    if action == "bulk_defer":
        return apply_bulk_defer(book, payload, via)
    if action == "archive_stale":
        return apply_archive_stale(book, payload, via)
    return _base_dispatch_owner_action(book, payload, via, resolver)


def parse_triage_stage_payload(payload: Any) -> tuple[bool, str, list[Any]]:
    """Validate glossary triage-stage stdin envelope; return (allowed, request_id, raw_ops)."""
    allowed_keys = {"audience", "requestId", "request_id", "operations", "withoutPersonalization"}
    need(isinstance(payload, Mapping) and not (set(payload.keys()) - allowed_keys))
    if not check_personalization_access(payload.get("audience"), payload.get("withoutPersonalization", False)):
        return False, "", []
    req_id = validate_uuidv4(pick_alias_key(payload, "requestId", "request_id"))
    raw_ops = payload.get("operations")
    need(isinstance(raw_ops, list) and bool(raw_ops))
    if len(raw_ops) > MAX_BULK_ITEMS:
        raise ValueError("draft_size_limit_exceeded")
    return True, req_id, raw_ops


def select_triage_ops(
    all_ops: Sequence[Mapping[str, Any]],
    selected_ids: Sequence[str] | None,
    overrides: Mapping[str, Mapping[str, Any]] | None,
) -> tuple[list[dict[str, Any]], dict[str, Mapping[str, Any]]]:
    """Validate selective commit selectedIds and overrides against staged triage operations."""
    ops_by_id = {str(op["proposedId"]): dict(op) for op in all_ops}
    if selected_ids is None:
        selected_ops = [dict(op) for op in all_ops]
    else:
        need(isinstance(selected_ids, (list, tuple)) and bool(selected_ids))
        seen: set[str] = set()
        selected_ops = []
        for raw_sid in selected_ids:
            need(isinstance(raw_sid, str) and raw_sid in ops_by_id and raw_sid not in seen)
            seen.add(raw_sid)
            selected_ops.append(ops_by_id[raw_sid])
    clean_ov: dict[str, Mapping[str, Any]] = {}
    if overrides is not None:
        need(isinstance(overrides, Mapping))
        sel_set = {str(op["proposedId"]) for op in selected_ops}
        for oid, ov in overrides.items():
            need(isinstance(oid, str) and oid in sel_set and isinstance(ov, Mapping))
            clean_ov[oid] = ov
    return selected_ops, clean_ov


def parse_reject_proposed_payload(
    payload: Any,
    item_validator: Any,
) -> tuple[bool, bool, str | None, list[dict[str, Any]]]:
    """Validate glossary reject-proposed stdin envelope; return (allowed, do_apply, request_id, items)."""
    allowed_keys = {"audience", "apply", "dryRun", "requestId", "request_id", "items", "withoutPersonalization"}
    need(isinstance(payload, Mapping) and not (set(payload.keys()) - allowed_keys))
    if not check_personalization_access(payload.get("audience"), payload.get("withoutPersonalization", False)):
        return False, False, None, []
    raw_apply, raw_dry = payload.get("apply"), payload.get("dryRun")
    need((raw_apply is None or type(raw_apply) is bool) and (raw_dry is None or type(raw_dry) is bool))
    need(not (raw_apply is not None and raw_dry is not None and raw_apply == raw_dry))
    do_apply = bool(raw_apply) if raw_apply is not None else False
    raw_items = payload.get("items")
    need(isinstance(raw_items, list) and 1 <= len(raw_items) <= MAX_BULK_ITEMS)
    items: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw_item in raw_items:
        norm = item_validator(raw_item)
        if norm["proposedId"] in seen_ids:
            raise ValueError("duplicate_target")
        seen_ids.add(norm["proposedId"])
        items.append(norm)
    raw_req = pick_alias_key(payload, "requestId", "request_id")
    req_id = validate_uuidv4(raw_req) if (do_apply or raw_req is not None) else None
    return True, do_apply, req_id, items
