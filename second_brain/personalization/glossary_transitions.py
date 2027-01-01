"""Owner transitions, shared helpers, and forget-plan logic for Glossary v2."""
from __future__ import annotations

from typing import Any, Iterable, Mapping
import uuid

from ..core import storage
from .glossary_model import (
    CARD_FIELD_KEYS as CARD_FIELD_KEYS,
    GLOSSARY_CONTROL_PATH, GLOSSARY_OWNER_ACTIONS, GLOSSARY_RECONCILE_MODES,
    GLOSSARY_SCHEMA_VERSION, GLOSSARY_STATUSES, MAX_ALIASES, MAX_INBOX_MIN_SOURCES,
    MAX_OPEN_PROPOSALS, MAX_PROPOSED_TTL_DAYS, MAX_SOURCES, MIN_INBOX_MIN_SOURCES,
    MIN_PROPOSED_TTL_DAYS, glossary_digest, norm_term, parse_glossary_card, pick_alias_key,
    scope_fingerprint, validate_aliases, validate_scope, validate_sources,
    validate_term_fields, validate_uuidv4,
)
from .glossary_repo import GlossaryBook, ScopeResolver, card_path, state_path
from .primitives import is_fresh_retention as is_fresh_retention, need as need


def get_glossary_item(book: GlossaryBook, rec_id: str) -> dict[str, Any]:
    """Return GlossaryBook item for rec_id or raise ValueError('missing')."""
    if (item := book.items.get(rec_id)) is None:
        raise ValueError("missing")
    return item


def prune_glossary_retention(book: GlossaryBook) -> None:
    """Drop expired receipts and gone tombstones outside the retention window."""
    book.control["receipts"] = {k: v for k, v in book.control["receipts"].items() if is_fresh_retention(book.now, v["createdAt"])}
    book.control["gone"] = {k: v for k, v in book.control["gone"].items() if is_fresh_retention(book.now, v)}


def resolve_glossary_scope(resolver: ScopeResolver, scope: str, scope_id: str | None) -> str:
    """Resolve scope and scopeId to scopeFingerprint or raise ValueError('invalid_scope')."""
    try:
        return str(resolver({"mode": "scope", "scope": scope, "scopeId": scope_id})["scopeFingerprint"])
    except ValueError as exc:
        raise ValueError("invalid_scope") from exc


def try_parse_glossary_card(raw_md: bytes | None, rec_id: str) -> dict[str, Any] | None:
    """Safely parse raw Markdown bytes for rec_id, returning None if missing or invalid."""
    try:
        return parse_glossary_card(raw_md, expected_id=rec_id) if isinstance(raw_md, bytes) else None
    except ValueError:
        return None


def sync_queue_from_book(book: GlossaryBook, rec_id: str) -> bool:
    """Synchronize proposalsQueue rows from live book.cards[rec_id] after card/state reconciliation."""
    if (card := book.cards.get(rec_id)) is None:
        return False
    changed = False
    for q in book.control["proposalsQueue"]:
        if q.get("proposalId") == rec_id and q.get("action") == "save_term" and q.get("targetTermId") is None:
            for k in CARD_FIELD_KEYS:
                if q.get(k) != (val := list(card[k]) if k in ("aliases", "sources") else card[k]):
                    q[k], changed = val, True
        elif q.get("targetTermId") == rec_id and q.get("action") == "add_alias":
            for k in ("term", "definition", "outputForm", "scope", "scopeId"):
                if q.get(k) != card[k]:
                    q[k], changed = card[k], True
    if changed: book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
    return changed


def build_forget_plan(book: GlossaryBook, rec_id: str) -> dict[str, Any]:
    """Compute pre-mutation forget summary including dependent queue proposals."""
    rid = validate_uuidv4(rec_id)
    q_m = next((q for q in book.control["proposalsQueue"] if q.get("proposalId") == rid), None)
    need(rid in book.items or q_m is not None, "missing")
    target = book.item_view(rid) if rid in book.items else {
        "id": rid, "proposalId": rid, "action": str((q_m or {})["action"]), "targetTermId": (q_m or {}).get("targetTermId"),
        "term": str((q_m or {})["term"]), "aliases": list((q_m or {}).get("aliases") or ()), "status": "proposed", "queueOnly": True, "dataOnly": True,
    }
    dep_rows = [{"id": str(q["proposalId"]), "proposalId": str(q["proposalId"]), "action": str(q["action"]), "term": str(q["term"]),
                 "aliases": list(q.get("aliases") or ()), "question": q.get("question"), "requestId": str(q["requestId"])}
                for q in book.control["proposalsQueue"] if q.get("proposalId") != rid and q.get("targetTermId") == rid]
    seen = {d["id"] for d in dep_rows}
    for oid, o_item in sorted(book.items.items()):
        if oid != rid and o_item.get("status") == "proposed" and o_item.get("targetTermId") == rid and oid not in seen:
            ov = book.item_view(oid)
            dep_rows.append({"id": oid, "proposalId": oid, "action": "save_term", "term": ov["term"], "aliases": ov["aliases"], "question": ov["question"], "requestId": str(o_item.get("requestId") or "")})
    deleted_ids = [rid, *(d["id"] for d in dep_rows)]
    return {"id": rid, "term": str(target.get("term", "")), "item": target, "dependentProposals": dep_rows, "deletedIds": deleted_ids, "deletedCount": len(deleted_ids)}


def new_glossary_item(book: GlossaryBook, rec_id: str, status: str, origin: str, fp: str, via: str, ev_type: str, **extra: Any) -> dict[str, Any]:
    """Create a fresh Glossary v2 item state dictionary."""
    base: dict[str, Any] = {
        "schema_version": GLOSSARY_SCHEMA_VERSION, "id": rec_id, "status": status, "origin": origin,
        "createdAt": book.now, "updatedAt": book.now, "lastSeenAt": book.now,
        "approvedAt": book.now if status == "active" else None, "approvedVia": via if status == "active" else None,
        "digest": "", "approvedDigest": None, "scopeFingerprint": fp,
        "events": [{"type": ev_type, "at": book.now, "via": via}],
    }
    base.update(extra)
    return base


def drop_queue_entry(book: GlossaryBook, pid: str) -> dict[str, Any] | None:
    """Remove and return a proposalsQueue entry matching proposalId."""
    return next((dict(book.control["proposalsQueue"].pop(idx)) for idx, e in enumerate(book.control["proposalsQueue"]) if e["proposalId"] == pid), None)


def _lifecycle_status(book: GlossaryBook, rec_id: str, item: Mapping[str, Any]) -> str:
    if item.get("missingState"):
        meta = book.control["members"].get(rec_id)
        raw_st = item.get("lifecycleStatus") or (meta.get("status") if isinstance(meta, Mapping) else None) or "proposed"
        return str(raw_st) if raw_st in GLOSSARY_STATUSES else "proposed"
    return str(item["status"])


def _allow_empty_archived(prev_status: str, item: Mapping[str, Any]) -> bool:
    return prev_status == "proposed" or (prev_status == "archived" and item.get("approvedDigest") is None)


def archive_glossary_state(
    book: GlossaryBook, rec_id: str, item: dict[str, Any], scope: str, scope_id: str | None, via: str,
    *, archive_reason: str | None = "owner_archived", merged_into_id: str | None = None,
) -> None:
    """Transition a glossary state item to archived with optional archiveReason and mergedIntoId."""
    item["status"], item["updatedAt"] = "archived", book.now
    if archive_reason is not None:
        item["archiveReason"] = archive_reason
    if merged_into_id is not None:
        item["mergedIntoId"] = merged_into_id
    else:
        item.pop("mergedIntoId", None)
    if item.get("approvedDigest") is None:
        item["reviewedDigest"] = item["digest"]
    item["events"].append({"type": "archived", "at": book.now, "via": via})
    book.stage_state(rec_id, item, scope, scope_id)


def _done(book: GlossaryBook, action: str, rec_id: str) -> dict[str, Any]:
    return {"changed": True, "action": action, "id": rec_id, "item": book.item_view(rec_id), "dataOnly": True}


def mark_gone_receipts(book: GlossaryBook, ids: Iterable[str], req_ids: Iterable[str] = ()) -> None:
    """Mark proposal/term IDs and related receipts as gone inside control.json."""
    id_set = set(ids)
    for gid in (*id_set, *req_ids):
        book.control["gone"][gid] = book.now
    for req_id in [k for k, v in book.control["receipts"].items() if v.get("id") in id_set or v.get("targetTermId") in id_set or k in req_ids]:
        book.control["gone"][req_id] = book.now
        del book.control["receipts"][req_id]
    prune_glossary_retention(book)
    book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")


def _merge_accept_fields(base: Mapping[str, Any], payload: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {k: payload[k] if k in payload else base[k] for k in CARD_FIELD_KEYS if k not in ("question", "scopeId", "outputForm")}
    merged["scopeId"] = pick_alias_key(payload, "scopeId", "scope_id") if ("scopeId" in payload or "scope_id" in payload) else (None if "scope" in payload else base.get("scopeId"))
    merged["outputForm"] = pick_alias_key(payload, "outputForm", "output_form") if ("outputForm" in payload or "output_form" in payload) else base.get("outputForm")
    merged["question"] = payload.get("question")
    return validate_term_fields(merged, allow_empty_def_with_question=False)


def _apply_save(book: GlossaryBook, payload: Mapping[str, Any], via: str, resolver: ScopeResolver) -> dict[str, Any]:
    fields = validate_term_fields(payload, allow_empty_def_with_question=False)
    fp = resolve_glossary_scope(resolver, fields["scope"], fields["scopeId"])
    if (raw_id := payload.get("id")) is not None:
        rec_id = validate_uuidv4(raw_id)
        item, meta = get_glossary_item(book, rec_id), book.control["members"][rec_id]
        need(book.status(item) != "needs_review", "needs_review"); need(item["status"] == "active", "invalid_transition")
        need(not (item.get("brokenScope") and fields["scope"] == meta["scope"] and fields["scopeId"] == meta["scopeId"]), "broken_scope")
        book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"], exclude_id=rec_id)
        item["updatedAt"], item["scopeFingerprint"] = book.now, fp
        item.pop("brokenScope", None); item.pop("reviewedDigest", None); item["events"].append({"type": "updated", "at": book.now, "via": via})
        book.stage_card(rec_id, fields, item); sync_queue_from_book(book, rec_id)
        return _done(book, "save", rec_id)
    book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"])
    new_id = str(uuid.uuid4())
    book.stage_card(new_id, fields, new_glossary_item(book, new_id, "active", "owner_entry", fp, via, "created"))
    return _done(book, "save", new_id)


def _apply_accept(book: GlossaryBook, payload: Mapping[str, Any], via: str, resolver: ScopeResolver) -> dict[str, Any]:
    pid = validate_uuidv4(payload.get("id") or payload.get("proposalId"))
    q = next((row for row in book.control["proposalsQueue"] if row["proposalId"] == pid), None)
    if q is not None and q["action"] == "add_alias":
        mp = {"targetTermId": q["targetTermId"], "aliases": payload.get("aliases", q["aliases"]), "sources": payload.get("sources", q.get("sources", [])), "proposalId": pid}
        return {**_apply_merge_alias(book, mp, via), "action": "accept"}
    is_edit = q is not None and q["action"] == "save_term" and q.get("targetTermId") is not None
    tid = str(q["targetTermId"]) if (is_edit and q is not None) else pid
    item, meta = get_glossary_item(book, tid), book.control["members"].get(tid, {})
    need(book.status(item) != "needs_review", "needs_review"); need(item["status"] == ("active" if is_edit else "proposed"), "invalid_transition")
    fields = _merge_accept_fields(q if (is_edit and q is not None) else book.cards[tid], payload)
    need(not (is_edit and item.get("brokenScope") and fields["scope"] == meta.get("scope") and fields["scopeId"] == meta.get("scopeId")), "broken_scope")
    fp = resolve_glossary_scope(resolver, fields["scope"], fields["scopeId"])
    book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"], exclude_id=tid)
    drop_queue_entry(book, pid)
    item.update({"updatedAt": book.now, "scopeFingerprint": fp, **({} if is_edit else {"status": "active", "approvedAt": book.now, "approvedVia": via})})
    for k in ("brokenScope", "reviewedDigest", "visibility", "visibilityManual", "archiveReason", "mergedIntoId"):
        item.pop(k, None)
    item["events"].append({"type": "updated" if is_edit else "accepted", "at": book.now, "via": via})
    book.stage_card(tid, fields, item)
    if is_edit:
        sync_queue_from_book(book, tid)
    return _done(book, "accept", tid)


def _apply_merge_alias(book: GlossaryBook, payload: Mapping[str, Any], via: str) -> dict[str, Any]:
    tid = validate_uuidv4(payload.get("targetTermId"))
    item = get_glossary_item(book, tid)
    need(book.status(item) != "needs_review", "needs_review"); need(item["status"] == "active", "invalid_transition")
    need(bool(new_aliases := validate_aliases(payload.get("aliases"))))
    extra_sources = validate_sources(payload.get("sources")) if "sources" in payload else []
    card, merged = dict(book.cards[tid]), list(book.cards[tid]["aliases"])
    t_norm, seen = norm_term(card["term"]), {norm_term(card["term"]), *(norm_term(a) for a in merged)}
    for alias in new_aliases:
        need((ak := norm_term(alias)) != t_norm)
        if ak not in seen:
            seen.add(ak); merged.append(alias)
    merged_sources = list(dict.fromkeys([*(card.get("sources") or ()), *extra_sources]))
    need(len(merged) <= MAX_ALIASES and len(merged_sources) <= MAX_SOURCES)
    src_id = validate_uuidv4(raw_src) if (raw_src := payload.get("sourceId") or payload.get("proposalId")) is not None else None
    book.assert_unique_active(card["scope"], card["scopeId"], card["term"], merged, exclude_id=tid)
    card["aliases"], card["sources"], item["updatedAt"] = merged, merged_sources, book.now
    item.pop("reviewedDigest", None); item["events"].append({"type": "merged_alias", "at": book.now, "via": via})
    book.stage_card(tid, {k: card[k] for k in CARD_FIELD_KEYS}, item); sync_queue_from_book(book, tid)
    if src_id is not None and src_id != tid:
        drop_queue_entry(book, src_id)
        if src_id in book.items and book.items[src_id]["status"] == "proposed":
            s_card = book.card_fields(src_id)
            archive_glossary_state(
                book, src_id, book.items[src_id], s_card.get("scope", "vault"), s_card.get("scopeId"), via,
                archive_reason="merged_into_active", merged_into_id=tid,
            )
    return _done(book, "merge_alias", tid)


def _apply_archive_or_restore(book: GlossaryBook, payload: Mapping[str, Any], action: str, via: str, resolver: ScopeResolver) -> dict[str, Any]:
    rec_id = validate_uuidv4(payload.get("id") or payload.get("proposalId"))
    if action == "archive" and rec_id not in book.items and (q := drop_queue_entry(book, rec_id)) is not None:
        mark_gone_receipts(book, (rec_id,), (str(q["requestId"]),) if q.get("requestId") else ())
        return {"changed": True, "action": "archive", "id": rec_id, "dataOnly": True}
    item = get_glossary_item(book, rec_id)
    need(book.status(item) != "needs_review", "needs_review")
    card = book.cards[rec_id]
    if action == "archive":
        need(item["status"] != "archived", "invalid_transition")
        drop_queue_entry(book, rec_id)
        if dep_qs := [q for q in book.control["proposalsQueue"] if q.get("targetTermId") == rec_id]:
            book.control["proposalsQueue"] = [q for q in book.control["proposalsQueue"] if q.get("targetTermId") != rec_id]
            mark_gone_receipts(book, {str(q["proposalId"]) for q in dep_qs}, {str(q["requestId"]) for q in dep_qs if q.get("requestId")})
        archive_glossary_state(book, rec_id, item, card["scope"], card["scopeId"], via, archive_reason="owner_archived")
        return _done(book, "archive", rec_id)
    need(item["status"] == "archived", "invalid_transition"); need(not item.get("brokenScope"), "broken_scope")
    fp = resolve_glossary_scope(resolver, card["scope"], card["scopeId"])
    if item.get("approvedDigest") is not None and item.get("approvedAt") is not None:
        validate_term_fields(card, allow_empty_def_with_question=False)
        book.assert_unique_active(card["scope"], card["scopeId"], card["term"], card["aliases"], exclude_id=rec_id)
        item.update({"status": "active", "updatedAt": book.now, "approvedAt": book.now, "approvedVia": via, "approvedDigest": item["digest"], "scopeFingerprint": fp})
    else:
        item.update({"status": "proposed", "updatedAt": book.now, "lastSeenAt": book.now, "approvedAt": None, "approvedVia": None, "approvedDigest": None, "scopeFingerprint": fp})
        item.pop("visibility", None)
        item.pop("visibilityManual", None)
        if not any(q.get("proposalId") == rec_id for q in book.control["proposalsQueue"]):
            need(len(book.control["proposalsQueue"]) < MAX_OPEN_PROPOSALS, "queue_full")
            c_data = {k: (list(card[k]) if k in ("aliases", "sources") else card[k]) for k in CARD_FIELD_KEYS}
            book.control["proposalsQueue"].append({"proposalId": rec_id, "action": "save_term", "targetTermId": None, **c_data,
                                                  "requestId": str(item.get("requestId") or uuid.uuid4()), "proposedAt": str(item.get("createdAt") or book.now)})
    for k in ("reviewedDigest", "archiveReason", "mergedIntoId"):
        item.pop(k, None)
    item["events"].append({"type": "restored", "at": book.now, "via": via})
    book.stage_state(rec_id, item, card["scope"], card["scopeId"])
    return _done(book, "restore", rec_id)


def _apply_reconcile(book: GlossaryBook, payload: Mapping[str, Any], via: str, resolver: ScopeResolver) -> dict[str, Any]:
    rec_id, mode = validate_uuidv4(payload.get("id")), payload.get("mode")
    need(mode in GLOSSARY_RECONCILE_MODES)
    item = get_glossary_item(book, rec_id)
    need(rec_id in book.review or bool(item.get("brokenScope")) or rec_id in book.scope_mismatches, "invalid_transition")
    raw_md = book.changes.get(cp := card_path(book.root, rec_id), book.raw.get(cp))
    is_missing, lifecycle = bool(item.get("missingState")), _lifecycle_status(book, rec_id, item)
    if mode == "accept_card":
        need(isinstance(raw_md, bytes), "missing"); assert isinstance(raw_md, bytes)
        parsed = parse_glossary_card(raw_md, expected_id=rec_id)
        target_st = lifecycle if (is_missing and rec_id in book.control["members"]) else ("proposed" if is_missing else lifecycle)
        fields = validate_term_fields(parsed, allow_empty_def_with_question=(target_st != "active"))
        fp, md_dig = resolve_glossary_scope(resolver, parsed["scope"], parsed["scopeId"]), glossary_digest(raw_md)
        if target_st == "active":
            book.assert_unique_active(parsed["scope"], parsed["scopeId"], parsed["term"], parsed["aliases"], exclude_id=rec_id)
        item = new_glossary_item(book, rec_id, target_st, "owner_entry", fp, via, "reconciled") if is_missing else item
        item.update({"digest": md_dig, "scopeFingerprint": fp, "updatedAt": book.now, "snapshot": fields}); item.pop("brokenScope", None)
        if target_st == "active":
            item.update({"approvedDigest": md_dig, "approvedAt": book.now, "approvedVia": via}); item.pop("reviewedDigest", None)
        else:
            item["reviewedDigest"] = md_dig
        if not is_missing:
            item["events"].append({"type": "reconciled", "at": book.now, "via": via})
        book.review.discard(rec_id); book.scope_mismatches.discard(rec_id); book.cards[rec_id] = parsed
        book.stage_state(rec_id, item, parsed["scope"], parsed["scopeId"]); sync_queue_from_book(book, rec_id)
    elif mode in ("restore_state", "rebind_scope"):
        need(not is_missing, "invalid_transition")
        if mode == "restore_state":
            need(isinstance(snap := item.get("snapshot"), dict), "damaged"); assert isinstance(snap, dict)
            fields = validate_term_fields(snap, allow_empty_def_with_question=_allow_empty_archived(item["status"], item))
            try:
                item["scopeFingerprint"] = resolve_glossary_scope(resolver, fields["scope"], fields["scopeId"])
                item.pop("brokenScope", None); book.scope_mismatches.discard(rec_id)
            except ValueError:
                item["brokenScope"] = True; book.scope_mismatches.add(rec_id)
        else:
            scope, scope_id = validate_scope(payload.get("scope", "vault"), pick_alias_key(payload, "scopeId", "scope_id"))
            item["scopeFingerprint"] = resolve_glossary_scope(resolver, scope, scope_id)
            card = dict(book.cards.get(rec_id) or (try_parse_glossary_card(raw_md, rec_id) or {})); need(bool(card), "missing")
            fields = {**{k: card[k] for k in CARD_FIELD_KEYS[:6]}, "scope": scope, "scopeId": scope_id}
            item.pop("brokenScope", None); book.scope_mismatches.discard(rec_id)
        if item["status"] == "active":
            book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"], exclude_id=rec_id)
        book.review.discard(rec_id); item.pop("reviewedDigest", None); item["updatedAt"] = book.now
        item["events"].append({"type": "reconciled", "at": book.now, "via": via}); book.stage_card(rec_id, fields, item)
        if item["status"] == "archived" and item.get("approvedDigest") is None:
            item["reviewedDigest"] = item["digest"]; book.stage_state(rec_id, item, fields["scope"], fields["scopeId"])
        sync_queue_from_book(book, rec_id)
    else:
        drop_queue_entry(book, rec_id); book.review.discard(rec_id); book.scope_mismatches.discard(rec_id); item.pop("brokenScope", None)
        if isinstance(raw_md, bytes) and (pa := try_parse_glossary_card(raw_md, rec_id)) is not None:
            md_dig = glossary_digest(raw_md)
            item = new_glossary_item(book, rec_id, "archived", "owner_entry", scope_fingerprint(pa["scope"], pa["scopeId"]), via, "archived") if is_missing else item
            if not is_missing:
                item.update({"status": "archived", "updatedAt": book.now}); item["events"].append({"type": "archived", "at": book.now, "via": via})
            if item.get("approvedDigest") is not None and item["approvedDigest"] != md_dig:
                item["approvedDigest"] = item["approvedAt"] = item["approvedVia"] = None
            item.update({"digest": md_dig, "reviewedDigest": md_dig, "snapshot": {k: (list(pa[k]) if k in ("aliases", "sources") else pa[k]) for k in CARD_FIELD_KEYS}})
            book.cards[rec_id] = pa; book.stage_state(rec_id, item, pa["scope"], pa["scopeId"])
        else:
            need(not is_missing and isinstance(snap := item.get("snapshot"), dict), "damaged"); assert isinstance(snap, dict)
            fields = validate_term_fields(snap, allow_empty_def_with_question=_allow_empty_archived(item["status"], item))
            item.update({"status": "archived", "updatedAt": book.now}); item["events"].append({"type": "archived", "at": book.now, "via": via})
            book.stage_card(rec_id, fields, item); item["reviewedDigest"] = item["digest"]; book.stage_state(rec_id, item, fields["scope"], fields["scopeId"])
    return _done(book, "reconcile", rec_id)


def _apply_forget(book: GlossaryBook, payload: Mapping[str, Any]) -> dict[str, Any]:
    rec_id = validate_uuidv4(payload.get("id") or payload.get("proposalId")); plan = build_forget_plan(book, rec_id)
    dropped_qs = [q for q in book.control["proposalsQueue"] if q.get("proposalId") == rec_id or q.get("targetTermId") == rec_id]
    book.control["proposalsQueue"] = [q for q in book.control["proposalsQueue"] if q.get("proposalId") != rec_id and q.get("targetTermId") != rec_id]
    dropped_pids = {str(q["proposalId"]) for q in dropped_qs} | {oid for oid, it in book.items.items() if oid != rec_id and it.get("status") == "proposed" and it.get("targetTermId") == rec_id}
    for gid in (rec_id, *dropped_pids):
        for store in (book.items, book.cards, book.inspected, book.revisions, book.control["members"]): store.pop(gid, None)
        book.review.discard(gid); book.scope_mismatches.discard(gid)
        for p in (card_path(book.root, gid), state_path(book.root, gid)):
            book.changes.pop(p, None)
            if p in book.raw: book.changes[p] = None
    book.invalidate_collision_cache()
    mark_gone_receipts(book, (rec_id, *dropped_pids), {str(q["requestId"]) for q in dropped_qs if q.get("requestId")})
    return {"changed": True, "action": "forget", "id": rec_id, "deletedIds": plan["deletedIds"], "deletedCount": plan["deletedCount"], "dataOnly": True}


def _apply_configure(book: GlossaryBook, payload: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"enabled", "proposals", "inboxMinSources", "proposedTtlDays", "autoArchiveExpired", "allowAgentRejectProposed"}
    keys = set(payload.keys()) - {"action"}
    need(bool(keys) and not (keys - allowed))
    cur_settings = book.settings()
    changed = False
    for flag in ("enabled", "proposals"):
        if flag in payload:
            need(type(payload[flag]) is bool)
            changed = changed or (book.control[flag] != payload[flag])
            book.control[flag] = payload[flag]
    if "inboxMinSources" in payload:
        val = payload["inboxMinSources"]
        need(type(val) is int and MIN_INBOX_MIN_SOURCES <= val <= MAX_INBOX_MIN_SOURCES)
        changed = changed or (cur_settings["inboxMinSources"] != val or "inboxMinSources" not in book.control)
        book.control["inboxMinSources"] = val
    if "proposedTtlDays" in payload:
        val = payload["proposedTtlDays"]
        need(type(val) is int and MIN_PROPOSED_TTL_DAYS <= val <= MAX_PROPOSED_TTL_DAYS)
        changed = changed or (cur_settings["proposedTtlDays"] != val or "proposedTtlDays" not in book.control)
        book.control["proposedTtlDays"] = val
    for bflag in ("autoArchiveExpired", "allowAgentRejectProposed"):
        if bflag in payload:
            val = payload[bflag]
            need(type(val) is bool)
            changed = changed or (cur_settings[bflag] != val or bflag not in book.control)
            book.control[bflag] = val
    if changed or not book.initialized:
        book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
    return {
        "changed": changed,
        "action": "configure",
        "enabled": bool(book.control["enabled"]),
        "proposals": bool(book.control["proposals"]),
        "settings": book.settings(),
        "dataOnly": True,
    }


def dispatch_owner_action(book: GlossaryBook, payload: Mapping[str, Any], via: str, resolver: ScopeResolver) -> dict[str, Any]:
    """Apply an owner Glossary mutation in-memory onto GlossaryBook."""
    need((action := payload.get("action")) in GLOSSARY_OWNER_ACTIONS)
    if action == "configure":
        return _apply_configure(book, payload)
    dispatch = {"save": lambda: _apply_save(book, payload, via, resolver), "accept": lambda: _apply_accept(book, payload, via, resolver),
                "merge_alias": lambda: _apply_merge_alias(book, payload, via), "reconcile": lambda: _apply_reconcile(book, payload, via, resolver), "forget": lambda: _apply_forget(book, payload)}
    return dispatch[str(action)]() if str(action) in dispatch else _apply_archive_or_restore(book, payload, str(action), via, resolver)
