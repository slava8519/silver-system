"""Operations for Glossary v2: batch lookup, search, proposals, and owner mutations."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from ..core import storage
from .glossary_model import (
    DEFAULT_SEARCH_LIMIT, GLOSSARY_CONTROL_PATH, GLOSSARY_OWNER_ACTIONS, GLOSSARY_RECONCILE_MODES, GLOSSARY_SCHEMA_VERSION, GLOSSARY_SCOPES, GLOSSARY_STATUSES,
    MAX_ALIASES, MAX_LOOKUP_TERMS, MAX_OPEN_PROPOSALS, MAX_RECEIPTS, MAX_SEARCH_LIMIT, RETENTION_DAYS, glossary_digest, norm_term, parse_glossary_card, parse_strict_utc,
    pick_alias_key, proposal_preview_revision, validate_aliases, validate_hex64, validate_proposal_change, validate_scope, validate_term, validate_term_fields, validate_uuidv4,
)
from .glossary_repo import GlossaryBook, ScopeResolver, card_path, load_glossary, state_path

_CHANNEL_MAP = {"cli": "owner_cli", "mcp": "agent_mcp", "owner_web": "owner_web", "owner_cli": "owner_cli", "agent_cli": "agent_cli", "agent_mcp": "agent_mcp", "migration": "migration"}
_LOOKUP_KEYS = frozenset({"terms", "term", "directionId", "direction_id", "projectId", "project_id", "includeProposed", "include_proposed", "audience", "withoutPersonalization"})
_VIEW_KEYS = frozenset({"query", "scope", "scopeId", "scope_id", "status", "limit", "offset"})
_SEARCH_KEYS = _VIEW_KEYS | {"audience", "withoutPersonalization"}
_CARD_KEYS = ("term", "aliases", "definition", "outputForm", "question", "sources", "scope", "scopeId")


def _need(ok: bool, err: str = "invalid_fields") -> None:
    if not ok:
        raise ValueError(err)


def _get_item(book: GlossaryBook, rec_id: str) -> dict[str, Any]:
    if (item := book.items.get(rec_id)) is None:
        raise ValueError("missing")
    return item


def map_channel(channel: str) -> str:
    """Validate and normalize an action channel name."""
    _need(channel in _CHANNEL_MAP)
    return _CHANNEL_MAP[channel]


def is_fresh_retention(now_str: str, at_str: str) -> bool:
    """Return True iff timestamp is within the 30-day retention window relative to now_str."""
    now_dt, at_dt = parse_strict_utc(now_str), parse_strict_utc(at_str)
    return now_dt - timedelta(days=RETENTION_DAYS) < at_dt <= now_dt


def _prune_retention(book: GlossaryBook) -> None:
    book.control["receipts"] = {k: v for k, v in book.control["receipts"].items() if is_fresh_retention(book.now, v["createdAt"])}
    book.control["gone"] = {k: v for k, v in book.control["gone"].items() if is_fresh_retention(book.now, v)}


def check_access(audience: Any, without_p: Any) -> bool:
    """Validate audience/withoutPersonalization flags and return True if personalization is allowed."""
    _need(audience in ("owner", "third_party", "unknown") and type(without_p) is bool)
    return audience == "owner" and not without_p


def _resolve_scope(resolver: ScopeResolver, scope: str, scope_id: str | None) -> str:
    try:
        return str(resolver({"mode": "scope", "scope": scope, "scopeId": scope_id})["scopeFingerprint"])
    except ValueError as exc:
        raise ValueError("invalid_scope") from exc


def _try_parse_card(raw_md: bytes | None, rec_id: str) -> dict[str, Any] | None:
    try:
        return parse_glossary_card(raw_md, expected_id=rec_id) if isinstance(raw_md, bytes) else None
    except ValueError:
        return None


def _allow_empty_archived(prev_status: str, item: Mapping[str, Any]) -> bool:
    return prev_status == "proposed" or (prev_status == "archived" and item.get("approvedDigest") is None)


def _archive_state(book: GlossaryBook, rec_id: str, item: dict[str, Any], scope: str, scope_id: str | None, via: str) -> None:
    item["status"], item["updatedAt"] = "archived", book.now
    if item.get("approvedDigest") is None:
        item["reviewedDigest"] = item["digest"]
    item["events"].append({"type": "archived", "at": book.now, "via": via})
    book.stage_state(rec_id, item, scope, scope_id)


def _done(book: GlossaryBook, action: str, rec_id: str) -> dict[str, Any]:
    return {"changed": True, "action": action, "id": rec_id, "item": book.item_view(rec_id)}


def _new_item(book: GlossaryBook, rec_id: str, status: str, origin: str, fp: str, via: str, ev_type: str, **extra: Any) -> dict[str, Any]:
    return {"schema_version": GLOSSARY_SCHEMA_VERSION, "id": rec_id, "status": status, "origin": origin, "createdAt": book.now, "updatedAt": book.now,
            "approvedAt": book.now if status == "active" else None, "approvedVia": via if status == "active" else None, "digest": "",
            "approvedDigest": None, "scopeFingerprint": fp, "events": [{"type": ev_type, "at": book.now, "via": via}], **extra}


def glossary_lookup(
    root: Path | str, query: Mapping[str, Any] | None = None, *, terms: Sequence[str] | None = None,
    direction_id: str | None = None, project_id: str | None = None, include_proposed: bool = True,
    audience: str = "owner", without_personalization: bool = False, scope_resolver: ScopeResolver, now: str | None = None,
) -> dict[str, Any]:
    """Batch lookup up to 50 terms/aliases across active and proposed glossary cards."""
    if query is not None:
        _need(isinstance(query, Mapping) and not (set(query.keys()) - _LOOKUP_KEYS) and not ("terms" in query and "term" in query))
        terms = [query["term"]] if "term" in query else query.get("terms")
        direction_id, project_id, include_proposed = pick_alias_key(query, "directionId", "direction_id", direction_id), pick_alias_key(query, "projectId", "project_id", project_id), pick_alias_key(query, "includeProposed", "include_proposed", include_proposed)
        audience, without_personalization = query.get("audience", audience), query.get("withoutPersonalization", without_personalization)
    if not check_access(audience, without_personalization):
        return {"status": "disabled", "revision": None, "dataOnly": True, "matches": [], "unknown": []}
    if type(include_proposed) is not bool or not isinstance(terms, (list, tuple)) or not (1 <= len(terms) <= MAX_LOOKUP_TERMS):
        raise ValueError("invalid_fields")
    clean_terms = [validate_term(t) for t in terms]
    _need((direction_id is None or isinstance(direction_id, str)) and (project_id is None or isinstance(project_id, str)), "invalid_scope")
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        book = load_glossary(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=False, use_lock=False)
        if book.fatal or not book.initialized or not book.control["enabled"]:
            st = "damaged" if book.fatal else ("none" if not book.initialized else "disabled")
            return {"status": st, "revision": None, "dataOnly": True, "matches": [], "unknown": list(clean_terms) if st == "none" else []}
        try:
            ctx = scope_resolver({"mode": "context", "directionId": direction_id, "projectId": project_id})
        except ValueError:
            return {"status": "invalid_scope", "revision": book.revision(), "dataOnly": True, "matches": [], "unknown": []}
        chain = [*([("project", str(ctx["projectId"]))] if ctx.get("projectId") else []), *([("direction", str(ctx["directionId"]))] if ctx.get("directionId") else []), ("vault", None)]
        allowed = set(chain)
        index: dict[tuple[str, str | None], dict[str, tuple[str, str, str, Mapping[str, Any]]]] = {}
        for rid, item in book.items.items():
            if (st := book.status(item)) in ("active", "proposed") and (st == "active" or include_proposed) and not item.get("brokenScope") and rid not in book.scope_mismatches and (card := book.cards.get(rid)) is not None and (s_key := (str(card["scope"]), card.get("scopeId"))) in allowed:
                bucket: dict[str, tuple[str, str, str, Mapping[str, Any]]] = index.setdefault(s_key, {})
                for key, m_by in ((norm_term(card["term"]), "term"), *((norm_term(a), "alias") for a in card["aliases"])):
                    if (prev := bucket.get(key)) is None or (prev[2] == "proposed" and st == "active"):
                        bucket[key] = (rid, m_by, st, card)
        hits = [(idx, q_raw, next((x for sk in chain if (x := index.get(sk, {}).get(norm_term(q_raw))) is not None), None)) for idx, q_raw in enumerate(clean_terms)]
        matches = [{"index": idx, "term": h[3]["term"], "matchedBy": h[1], "status": h[2], "definition": h[3]["definition"],
                    "outputForm": h[3]["outputForm"], "question": h[3]["question"], "scope": h[3]["scope"], "scopeId": h[3]["scopeId"], "id": h[0]}
                   for idx, _, h in hits if h is not None]
        return {"status": "ok", "revision": book.revision(), "dataOnly": True, "matches": matches, "unknown": [q_raw for _, q_raw, h in hits if h is None]}


def parse_glossary_query(
    filters: Mapping[str, Any] | None = None, *, query: str | None = None, scope: str | None = None, scope_id: str | None = None,
    status: str | None = None, limit: int | None = None, offset: int | None = None, audience: str = "owner",
    without_personalization: bool = False, allowed_keys: frozenset[str] = _VIEW_KEYS,
) -> tuple[str, str, str | None, str | None, int, int, bool]:
    """Validate search/view filters and return normalized query tuple plus access flag."""
    if filters is not None:
        _need(isinstance(filters, Mapping) and not (set(filters.keys()) - allowed_keys))
        query, scope, status = filters.get("query", query), filters.get("scope", scope), filters.get("status", status)
        scope_id, limit, offset = pick_alias_key(filters, "scopeId", "scope_id", scope_id), filters.get("limit", limit), filters.get("offset", offset)
        audience, without_personalization = filters.get("audience", audience), filters.get("withoutPersonalization", without_personalization)
    allowed, eff_status = check_access(audience, without_personalization), ("active" if status is None else status)
    _need(eff_status in (*GLOSSARY_STATUSES, "all"))
    _need(scope in (None, "all", *GLOSSARY_SCOPES) and not (scope == "vault" and scope_id is not None) and (scope_id is None or isinstance(scope_id, str)), "invalid_scope")
    eff_limit, eff_offset = (DEFAULT_SEARCH_LIMIT if limit is None else limit), (0 if offset is None else offset)
    _need(type(eff_limit) is int and 1 <= eff_limit <= MAX_SEARCH_LIMIT and type(eff_offset) is int and eff_offset >= 0 and (query is None or isinstance(query, str)))
    return (norm_term(query) if isinstance(query, str) and query.strip() else ""), str(eff_status), scope, scope_id, eff_limit, eff_offset, allowed


def filter_glossary_rows(
    book: GlossaryBook, query_spec: tuple[str, str, str | None, str | None, int, int, bool], *, status_key: str = "status",
) -> tuple[list[dict[str, Any]], int, int | None]:
    """Filter, sort, and paginate glossary item views by status/lifecycleStatus, scope, and query."""
    q_norm, eff_status, scope, scope_id, eff_limit, eff_offset, _ = query_spec
    rows = [v for rid in sorted(book.items) if (v := book.item_view(rid))
            and (eff_status == "all" or v[status_key] == eff_status) and (scope in (None, "all") or v["scope"] == scope)
            and (scope_id is None or v["scopeId"] == scope_id)
            and (not q_norm or q_norm in norm_term(" ".join([v["term"], *v["aliases"], v["definition"], v["outputForm"] or "", v["question"] or ""])))]
    rows.sort(key=lambda r: (norm_term(r["term"]), r["id"]))
    total = len(rows)
    return rows[eff_offset : eff_offset + eff_limit], total, (eff_offset + eff_limit if eff_offset + eff_limit < total else None)


def glossary_search(
    root: Path | str, filters: Mapping[str, Any] | None = None, *, query: str | None = None, scope: str | None = None,
    scope_id: str | None = None, status: str | None = None, limit: int | None = None, offset: int | None = None,
    audience: str = "owner", without_personalization: bool = False, scope_resolver: ScopeResolver | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Search and paginate glossary entries across term, aliases, definition, outputForm, and question."""
    q_spec = parse_glossary_query(filters, query=query, scope=scope, scope_id=scope_id, status=status, limit=limit, offset=offset, audience=audience, without_personalization=without_personalization, allowed_keys=_SEARCH_KEYS)
    if not q_spec[6]:
        return {"status": "disabled", "items": [], "total": 0, "nextOffset": None, "dataOnly": True}
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        book = load_glossary(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=(scope_resolver is not None), use_lock=False)
        if book.fatal or not book.initialized or not book.control["enabled"]:
            return {"status": "damaged" if book.fatal else ("none" if not book.initialized else "disabled"), "items": [], "total": 0, "nextOffset": None, "dataOnly": True}
        items, total, next_offset = filter_glossary_rows(book, q_spec, status_key="status")
        return {"status": "ok", "items": items, "total": total, "nextOffset": next_offset, "dataOnly": True}


def prepare_proposal(book: GlossaryBook, change: Any, resolver: ScopeResolver) -> tuple[dict[str, Any], str, list[dict[str, Any]], str]:
    """Validate proposal change, compute scope fingerprint, conflicts, and preview revision."""
    norm = validate_proposal_change(change)
    if norm["action"] == "save_term":
        fp = _resolve_scope(resolver, norm["scope"], norm["scopeId"])
        if norm["targetTermId"] is not None:
            t_item = _get_item(book, norm["targetTermId"])
            _need(book.status(t_item) != "needs_review", "needs_review")
        conflicts = book.find_conflicts(norm["scope"], norm["scopeId"], norm["term"], norm["aliases"], exclude_id=norm["targetTermId"])
    else:
        t_item = _get_item(book, tid := norm["targetTermId"])
        _need(book.status(t_item) != "needs_review", "needs_review")
        _need(t_item["status"] == "active" and not t_item.get("brokenScope"), "invalid_transition")
        t_card, fp = book.cards[tid], str(t_item["scopeFingerprint"])
        existing = {norm_term(t_card["term"]), *(norm_term(a) for a in t_card["aliases"])}
        conflicts = book.find_conflicts(t_card["scope"], t_card["scopeId"], t_card["term"], norm["aliases"], exclude_id=tid)
        conflicts.extend({"code": "alias_exists", "id": tid, "term": t_card["term"], "status": "active", "matchedKey": norm_term(a)} for a in norm["aliases"] if norm_term(a) in existing)
    return norm, proposal_preview_revision(book.revision(), norm, fp), conflicts, fp


def glossary_propose(
    root: Path | str, payload: Mapping[str, Any], *, channel: str = "cli",
    scope_resolver: ScopeResolver, now: str | None = None,
) -> dict[str, Any]:
    """Submit an idempotent agent glossary proposal into proposalsQueue (never activates)."""
    _need(isinstance(payload, Mapping) and not (set(payload.keys()) - {"audience", "revision", "requestId", "request_id", "change", "withoutPersonalization"}) and "change" in payload)
    if not check_access(payload.get("audience"), payload.get("withoutPersonalization", False)):
        return {"status": "disabled"}
    req_id, rev = validate_uuidv4(pick_alias_key(payload, "requestId", "request_id")), validate_hex64(payload.get("revision"))
    via = map_channel("agent_cli" if channel == "cli" else channel)
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        book = load_glossary(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=False, use_lock=False)
        _need(not book.fatal, "damaged")
        if not book.control["enabled"] or not book.control["proposals"]:
            return {"status": "disabled"}
        if (gone_at := book.control["gone"].get(req_id)) is not None and is_fresh_retention(book.now, gone_at):
            return {"status": "gone"}
        norm, expected_rev, _, fp = prepare_proposal(book, payload["change"], scope_resolver)
        input_fp = glossary_digest({"audience": "owner", "change": norm, "revision": rev})
        if (rc := book.control["receipts"].get(req_id)) is not None:
            _need(rc["fingerprint"] == input_fp, "conflict")
            return {"status": "proposed", "id": rc["id"], "requestId": req_id, "revision": rc["revision"], "deduplicated": True}
        _need(rev == expected_rev, "stale_revision")
        _prune_retention(book)
        _need(len(book.control["receipts"]) < MAX_RECEIPTS, "queue_full")
        dedup_q = next((q for q in book.control["proposalsQueue"] if q["action"] == norm["action"] and q["targetTermId"] == norm["targetTermId"]
                        and (q["action"] == "add_alias" or (norm_term(q["term"]) == norm_term(norm["term"]) and q["scope"] == norm["scope"] and q["scopeId"] == norm["scopeId"]))
                        and [norm_term(a) for a in q["aliases"]] == [norm_term(a) for a in norm["aliases"]] and q["definition"] == norm.get("definition", q["definition"])), None)
        if dedup_q is not None:
            pid, rec_rev, dedup = str(dedup_q["proposalId"]), book.revisions.get(str(dedup_q["proposalId"]), expected_rev), True
            book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
        else:
            _need(len(book.control["proposalsQueue"]) < MAX_OPEN_PROPOSALS, "queue_full")
            pid, dedup = str(uuid.uuid4()), False
            if norm["action"] == "save_term":
                c_data = {k: norm[k] for k in _CARD_KEYS}
                book.stage_card(pid, c_data, _new_item(book, pid, "proposed", "agent_proposal", fp, via, "proposed", requestId=req_id))
                rec_rev, q_row = book.revisions[pid], {"proposalId": pid, "action": "save_term", "targetTermId": norm["targetTermId"], **c_data, "requestId": req_id, "proposedAt": book.now}
            else:
                t_card, rec_rev = book.cards[norm["targetTermId"]], book.revisions[norm["targetTermId"]]
                book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
                q_row = {"proposalId": pid, "action": "add_alias", "targetTermId": norm["targetTermId"], "term": t_card["term"], "aliases": norm["aliases"], "definition": t_card["definition"],
                         "outputForm": t_card["outputForm"], "question": norm["question"], "sources": norm["sources"], "scope": t_card["scope"], "scopeId": t_card["scopeId"], "requestId": req_id, "proposedAt": book.now}
            book.control["proposalsQueue"].append(q_row)
        book.control["receipts"][req_id] = {"requestId": req_id, "id": pid, "action": norm["action"], "revision": rec_rev, "fingerprint": input_fp, "createdAt": book.now}
        book.publish()
        return {"status": "proposed", "id": pid, "requestId": req_id, "revision": rec_rev, "deduplicated": dedup}


def _drop_q(book: GlossaryBook, pid: str) -> dict[str, Any] | None:
    return next((dict(book.control["proposalsQueue"].pop(idx)) for idx, e in enumerate(book.control["proposalsQueue"]) if e["proposalId"] == pid), None)


def _apply_save(book: GlossaryBook, payload: Mapping[str, Any], via: str, resolver: ScopeResolver) -> dict[str, Any]:
    fields = validate_term_fields(payload, allow_empty_def_with_question=False)
    fp = _resolve_scope(resolver, fields["scope"], fields["scopeId"])
    if (raw_id := payload.get("id")) is not None:
        rec_id = validate_uuidv4(raw_id)
        item, meta = _get_item(book, rec_id), book.control["members"][rec_id]
        _need(book.status(item) != "needs_review", "needs_review")
        _need(item["status"] == "active", "invalid_transition")
        _need(not (item.get("brokenScope") and fields["scope"] == meta["scope"] and fields["scopeId"] == meta["scopeId"]), "broken_scope")
        book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"], exclude_id=rec_id)
        item["updatedAt"], item["scopeFingerprint"] = book.now, fp
        item.pop("brokenScope", None); item.pop("reviewedDigest", None)
        item["events"].append({"type": "updated", "at": book.now, "via": via})
        book.stage_card(rec_id, fields, item)
        return _done(book, "save", rec_id)
    book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"])
    new_id = str(uuid.uuid4())
    book.stage_card(new_id, fields, _new_item(book, new_id, "active", "owner_entry", fp, via, "created"))
    return _done(book, "save", new_id)


def _apply_accept(book: GlossaryBook, payload: Mapping[str, Any], via: str, resolver: ScopeResolver) -> dict[str, Any]:
    pid = validate_uuidv4(payload.get("id") or payload.get("proposalId"))
    if (q := next((row for row in book.control["proposalsQueue"] if row["proposalId"] == pid), None)) and q["action"] == "add_alias":
        return {**_apply_merge_alias(book, {"targetTermId": q["targetTermId"], "aliases": payload.get("aliases", q["aliases"]), "proposalId": pid}, via), "action": "accept"}
    item = _get_item(book, pid)
    _need(book.status(item) != "needs_review", "needs_review")
    _need(item["status"] == "proposed", "invalid_transition")
    fields = validate_term_fields({**book.cards[pid], **{k: payload[k] for k in _CARD_KEYS if k != "question" and k in payload}, "question": payload.get("question")}, allow_empty_def_with_question=False)
    fp = _resolve_scope(resolver, fields["scope"], fields["scopeId"])
    book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"], exclude_id=pid)
    _drop_q(book, pid)
    item.update({"status": "active", "updatedAt": book.now, "approvedAt": book.now, "approvedVia": via, "scopeFingerprint": fp})
    item.pop("brokenScope", None); item.pop("reviewedDigest", None)
    item["events"].append({"type": "accepted", "at": book.now, "via": via})
    book.stage_card(pid, fields, item)
    return _done(book, "accept", pid)


def _apply_merge_alias(book: GlossaryBook, payload: Mapping[str, Any], via: str) -> dict[str, Any]:
    tid = validate_uuidv4(payload.get("targetTermId"))
    item = _get_item(book, tid)
    _need(book.status(item) != "needs_review", "needs_review")
    _need(item["status"] == "active", "invalid_transition")
    _need(bool(new_aliases := validate_aliases(payload.get("aliases"))))
    card, merged = dict(book.cards[tid]), list(book.cards[tid]["aliases"])
    t_norm, seen = norm_term(card["term"]), {norm_term(card["term"]), *(norm_term(a) for a in merged)}
    for alias in new_aliases:
        _need((ak := norm_term(alias)) != t_norm)
        if ak not in seen:
            seen.add(ak); merged.append(alias)
    _need(len(merged) <= MAX_ALIASES)
    src_id = validate_uuidv4(raw_src) if (raw_src := payload.get("sourceId") or payload.get("proposalId")) is not None else None
    book.assert_unique_active(card["scope"], card["scopeId"], card["term"], merged, exclude_id=tid)
    card["aliases"], item["updatedAt"] = merged, book.now
    item.pop("reviewedDigest", None)
    item["events"].append({"type": "merged_alias", "at": book.now, "via": via})
    book.stage_card(tid, {k: card[k] for k in _CARD_KEYS}, item)
    if src_id is not None and src_id != tid:
        _drop_q(book, src_id)
        if src_id in book.items and book.items[src_id]["status"] == "proposed":
            s_card = book.card_fields(src_id)
            _archive_state(book, src_id, book.items[src_id], s_card.get("scope", "vault"), s_card.get("scopeId"), via)
    return _done(book, "merge_alias", tid)


def _apply_archive_or_restore(book: GlossaryBook, payload: Mapping[str, Any], action: str, via: str, resolver: ScopeResolver) -> dict[str, Any]:
    rec_id = validate_uuidv4(payload.get("id") or payload.get("proposalId"))
    if action == "archive" and (q := _drop_q(book, rec_id)) is not None and q["action"] == "add_alias" and rec_id not in book.items:
        book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
        return {"changed": True, "action": "archive", "id": rec_id}
    item = _get_item(book, rec_id)
    _need(book.status(item) != "needs_review", "needs_review")
    card = book.cards[rec_id]
    if action == "archive":
        _need(item["status"] != "archived", "invalid_transition")
        _drop_q(book, rec_id)
        _archive_state(book, rec_id, item, card["scope"], card["scopeId"], via)
        return _done(book, "archive", rec_id)
    _need(item["status"] == "archived", "invalid_transition")
    _need(not item.get("brokenScope"), "broken_scope")
    fp = _resolve_scope(resolver, card["scope"], card["scopeId"])
    book.assert_unique_active(card["scope"], card["scopeId"], card["term"], card["aliases"], exclude_id=rec_id)
    item.update({"status": "active", "updatedAt": book.now, "approvedAt": book.now, "approvedVia": via, "approvedDigest": item["digest"], "scopeFingerprint": fp})
    item.pop("reviewedDigest", None)
    item["events"].append({"type": "restored", "at": book.now, "via": via})
    book.stage_state(rec_id, item, card["scope"], card["scopeId"])
    return _done(book, "restore", rec_id)


def _apply_reconcile(book: GlossaryBook, payload: Mapping[str, Any], via: str, resolver: ScopeResolver) -> dict[str, Any]:
    rec_id, mode = validate_uuidv4(payload.get("id")), payload.get("mode")
    _need(mode in GLOSSARY_RECONCILE_MODES)
    item = _get_item(book, rec_id)
    _need(rec_id in book.review or bool(item.get("brokenScope")) or rec_id in book.scope_mismatches, "invalid_transition")
    raw_md = book.changes.get(cp := card_path(book.root, rec_id), book.raw.get(cp))
    item.pop("brokenScope", None); book.review.discard(rec_id); book.scope_mismatches.discard(rec_id)
    if mode == "accept_card":
        if not isinstance(raw_md, bytes):
            raise ValueError("missing")
        parsed = parse_glossary_card(raw_md, expected_id=rec_id)
        fields = validate_term_fields(parsed, allow_empty_def_with_question=(item["status"] != "active"))
        fp, md_dig = _resolve_scope(resolver, parsed["scope"], parsed["scopeId"]), glossary_digest(raw_md)
        if item["status"] == "active":
            book.assert_unique_active(parsed["scope"], parsed["scopeId"], parsed["term"], parsed["aliases"], exclude_id=rec_id)
            item.update({"approvedDigest": md_dig, "approvedAt": book.now, "approvedVia": via})
            item.pop("reviewedDigest", None)
        else:
            item["reviewedDigest"] = md_dig
        item.update({"digest": md_dig, "scopeFingerprint": fp, "updatedAt": book.now, "snapshot": fields})
        item["events"].append({"type": "reconciled", "at": book.now, "via": via})
        book.cards[rec_id] = parsed
        book.stage_state(rec_id, item, parsed["scope"], parsed["scopeId"])
    elif mode in ("restore_state", "rebind_scope"):
        if mode == "restore_state":
            if not isinstance(snap := item.get("snapshot"), dict):
                raise ValueError("damaged")
            fields = validate_term_fields(snap, allow_empty_def_with_question=_allow_empty_archived(item["status"], item))
        else:
            scope, scope_id = validate_scope(payload.get("scope", "vault"), pick_alias_key(payload, "scopeId", "scope_id"))
            item["scopeFingerprint"] = _resolve_scope(resolver, scope, scope_id)
            card = dict(book.cards.get(rec_id) or (_try_parse_card(raw_md, rec_id) or {}))
            _need(bool(card), "missing")
            fields = {**{k: card[k] for k in _CARD_KEYS[:6]}, "scope": scope, "scopeId": scope_id}
        if item["status"] == "active":
            book.assert_unique_active(fields["scope"], fields["scopeId"], fields["term"], fields["aliases"], exclude_id=rec_id)
        item.pop("reviewedDigest", None); item["updatedAt"] = book.now
        item["events"].append({"type": "reconciled", "at": book.now, "via": via})
        book.stage_card(rec_id, fields, item)
        if item["status"] == "archived" and item.get("approvedDigest") is None:
            item["reviewedDigest"] = item["digest"]
            book.stage_state(rec_id, item, fields["scope"], fields["scopeId"])
    else:
        _drop_q(book, rec_id)
        prev_status, item["status"], item["updatedAt"] = item["status"], "archived", book.now
        item["events"].append({"type": "archived", "at": book.now, "via": via})
        if isinstance(raw_md, bytes) and (parsed_arch := _try_parse_card(raw_md, rec_id)) is not None:
            item["digest"] = item["reviewedDigest"] = glossary_digest(raw_md)
            item["snapshot"], book.cards[rec_id] = {k: parsed_arch[k] for k in _CARD_KEYS}, parsed_arch
            book.stage_state(rec_id, item, parsed_arch["scope"], parsed_arch["scopeId"])
        elif isinstance(snap := item.get("snapshot"), dict):
            fields = validate_term_fields(snap, allow_empty_def_with_question=_allow_empty_archived(prev_status, item))
            book.stage_card(rec_id, fields, item)
            item["reviewedDigest"] = item["digest"]
            book.stage_state(rec_id, item, fields["scope"], fields["scopeId"])
        else:
            raise ValueError("damaged")
    return _done(book, "reconcile", rec_id)


def _apply_forget(book: GlossaryBook, payload: Mapping[str, Any]) -> dict[str, Any]:
    rec_id = validate_uuidv4(payload.get("id") or payload.get("proposalId"))
    q_removed = _drop_q(book, rec_id)
    _need(rec_id in book.items or q_removed is not None, "missing")
    for store in (book.items, book.cards, book.inspected, book.revisions, book.control["members"]):
        store.pop(rec_id, None)
    book.review.discard(rec_id)
    for p in (card_path(book.root, rec_id), state_path(book.root, rec_id)):
        book.changes.pop(p, None)
        if p in book.raw:
            book.changes[p] = None
    book.control["gone"][rec_id] = book.now
    for req_id in [k for k, v in book.control["receipts"].items() if v["id"] == rec_id]:
        book.control["gone"][req_id] = book.now
        del book.control["receipts"][req_id]
    _prune_retention(book)
    book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
    return {"changed": True, "action": "forget", "id": rec_id}


def dispatch_owner_action(book: GlossaryBook, payload: Mapping[str, Any], via: str, resolver: ScopeResolver) -> dict[str, Any]:
    """Apply an owner Glossary mutation in-memory onto GlossaryBook."""
    _need((action := payload.get("action")) in GLOSSARY_OWNER_ACTIONS)
    if action != "configure":
        dispatch = {"save": lambda: _apply_save(book, payload, via, resolver), "accept": lambda: _apply_accept(book, payload, via, resolver),
                    "merge_alias": lambda: _apply_merge_alias(book, payload, via), "reconcile": lambda: _apply_reconcile(book, payload, via, resolver), "forget": lambda: _apply_forget(book, payload)}
        return dispatch[str(action)]() if str(action) in dispatch else _apply_archive_or_restore(book, payload, str(action), via, resolver)
    keys = set(payload.keys()) - {"action"}
    _need(bool(keys) and not (keys - {"enabled", "proposals"}))
    changed = False
    for flag in ("enabled", "proposals"):
        if flag in payload:
            _need(type(payload[flag]) is bool)
            changed = changed or (book.control[flag] != payload[flag])
            book.control[flag] = payload[flag]
    if changed or not book.initialized:
        book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
    return {"changed": changed, "action": "configure", "enabled": bool(book.control["enabled"]), "proposals": bool(book.control["proposals"])}
