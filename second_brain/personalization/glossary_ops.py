"""Operations for Glossary v2: batch lookup, search, proposals, and re-exported transitions."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from ..core import storage
from .glossary_batch import (
    BULK_OWNER_ACTIONS as BULK_OWNER_ACTIONS,
    archive_proposed_ids as archive_proposed_ids,
    defer_proposed_ids as defer_proposed_ids,
    dispatch_owner_action as dispatch_owner_action,
    list_stale_proposed_ids as list_stale_proposed_ids,
)
from .glossary_model import (
    DEFAULT_SEARCH_LIMIT, GLOSSARY_CARDS_DIR, GLOSSARY_CONTROL_PATH, GLOSSARY_SCOPES, GLOSSARY_STATUSES,
    MAX_ALIASES, MAX_LOOKUP_TERMS, MAX_OPEN_PROPOSALS, MAX_RECEIPTS, MAX_SEARCH_LIMIT, MAX_SOURCES,
    glossary_digest, norm_term, pick_alias_key, proposal_preview_revision,
    validate_hex64, validate_proposal_change, validate_proposal_origin, validate_term, validate_uuidv4,
)
from .glossary_repo import GlossaryBook, ScopeResolver, load_glossary
from .glossary_transitions import (
    CARD_FIELD_KEYS as CARD_FIELD_KEYS,
    archive_glossary_state as archive_glossary_state,
    build_forget_plan as build_forget_plan,
    drop_queue_entry as drop_queue_entry,
    get_glossary_item as get_glossary_item,
    is_fresh_retention as is_fresh_retention,
    need as need,
    new_glossary_item as new_glossary_item,
    prune_glossary_retention as prune_glossary_retention,
    resolve_glossary_scope as resolve_glossary_scope,
    sync_queue_from_book as sync_queue_from_book,
    try_parse_glossary_card as try_parse_glossary_card,
)
from .glossary_visibility import (
    compute_proposal_counts as compute_proposal_counts,
    compute_visibility,
    enrich_item_metadata,
    matches_extended_filters,
    sort_proposed_rows,
    unique_source_count,
    validate_filter_origin,
    validate_filter_visibility,
)
from .primitives import check_personalization_access as check_access

_CHANNEL_MAP = {"cli": "owner_cli", "mcp": "agent_mcp", "owner_web": "owner_web", "owner_cli": "owner_cli", "agent_cli": "agent_cli", "agent_mcp": "agent_mcp", "migration": "migration", "scheduled": "scheduled"}
_LOOKUP_KEYS = frozenset({"terms", "term", "directionId", "direction_id", "projectId", "project_id", "includeProposed", "include_proposed", "audience", "withoutPersonalization"})
_EXT_FILTER_KEYS = frozenset({
    "visibility", "minSources", "min_sources", "maxSources", "max_sources",
    "olderThanDays", "older_than_days", "staleOnly", "stale_only",
    "hasActiveCollision", "has_active_collision", "origin",
})
_VIEW_KEYS = frozenset({"id", "query", "scope", "scopeId", "scope_id", "status", "limit", "offset"}) | _EXT_FILTER_KEYS
_PROPOSAL_VIEW_KEYS = frozenset({"query", "scope", "scopeId", "scope_id", "limit", "offset"}) | _EXT_FILTER_KEYS
_SEARCH_KEYS = _VIEW_KEYS | {"audience", "withoutPersonalization"}


def map_channel(channel: str) -> str:
    """Validate and normalize an action channel name."""
    need(channel in _CHANNEL_MAP)
    return _CHANNEL_MAP[channel]


def make_glossary_receipt(
    req_id: str, rec_id: str, action: str, revision: str, fingerprint: str, created_at: str,
    *, target_term_id: str | None = None,
) -> dict[str, Any]:
    """Build a control.json receipt entry, including targetTermId when present."""
    rc: dict[str, Any] = {"requestId": req_id, "id": rec_id, "action": action, "revision": revision, "fingerprint": fingerprint, "createdAt": created_at}
    if target_term_id is not None:
        rc["targetTermId"] = target_term_id
    return rc


def queue_proposal_view(book: GlossaryBook, q: Mapping[str, Any]) -> dict[str, Any]:
    """Render a clean, live-aware view dict for a proposalsQueue entry."""
    pid, action = str(q["proposalId"]), str(q["action"])
    tid = str(q["targetTermId"]) if q.get("targetTermId") is not None else None
    if tid is None and pid in book.items:
        return {**book.item_view(pid), "proposalId": pid, "action": action, "targetTermId": None,
                "requestId": str(q["requestId"]), "proposedAt": str(q["proposedAt"]), "targetStatus": None, "queueOnly": False, "dataOnly": True}
    t_view = book.item_view(tid) if tid is not None and tid in book.items else None
    src: Mapping[str, Any] = t_view if (action == "add_alias" and t_view is not None) else q
    synth_card = {
        "term": str(src["term"] or q["term"]),
        "aliases": list(q.get("aliases") or ()),
        "sources": list(q.get("sources") or ()),
        "question": q.get("question"),
        "scope": str(src["scope"]),
        "scopeId": src.get("scopeId"),
    }
    q_origin = str(q.get("origin") or "agent_proposal")
    synth_item = {
        "status": "proposed",
        "origin": q_origin,
        "createdAt": str(q["proposedAt"]),
        "updatedAt": str(q["proposedAt"]),
        "lastSeenAt": str(q["proposedAt"]),
    }
    extra = enrich_item_metadata(
        synth_item,
        synth_card,
        now_str=book.now,
        settings=book.settings(),
        active_index=book.active_collision_index(),
        scope_resolver=book.scope_resolver,
        exclude_id=tid,
    )
    if tid is not None:
        extra["visibility"] = "inbox"
    return {
        "id": pid, "proposalId": pid, "action": action, "targetTermId": tid, "term": synth_card["term"],
        "aliases": synth_card["aliases"], "definition": str(src.get("definition") or q.get("definition", "")),
        "outputForm": src.get("outputForm"), "question": q.get("question"), "sources": synth_card["sources"],
        "scope": synth_card["scope"], "scopeId": synth_card["scopeId"], "status": "proposed", "lifecycleStatus": "proposed",
        "targetStatus": t_view["status"] if t_view is not None else ("missing" if tid is not None else None),
        "brokenScope": bool(t_view["brokenScope"]) if t_view is not None else False, "origin": q_origin,
        "revision": book.revisions.get(tid, "") if tid is not None else "", "createdAt": str(q["proposedAt"]),
        "updatedAt": str(q["proposedAt"]), "approvedAt": None, "proposedAt": str(q["proposedAt"]),
        "requestId": str(q["requestId"]), "path": f"{GLOSSARY_CARDS_DIR}/{tid or pid}.md", "queueOnly": True, "dataOnly": True,
        **extra,
    }


def _extract_block_keys(book: GlossaryBook, rid: str, item: Mapping[str, Any], meta: Mapping[str, Any] | None) -> tuple[str, str | None, list[str]] | None:
    if item.get("verifiedScope") is False:
        return None
    snap = item.get("snapshot")
    if isinstance(snap, Mapping) and snap.get("scope") in GLOSSARY_SCOPES:
        b_scope, b_scope_id = str(snap["scope"]), snap.get("scopeId")
        raw_term, raw_aliases = snap.get("term"), snap.get("aliases")
    elif isinstance(meta, Mapping) and meta.get("scope") in GLOSSARY_SCOPES:
        b_scope, b_scope_id = str(meta["scope"]), meta.get("scopeId")
        insp = book.inspected.get(rid)
        raw_insp = insp.get("fields") if isinstance(insp, Mapping) else None
        insp_f: Mapping[str, Any] = raw_insp if isinstance(raw_insp, Mapping) else {}
        raw_term, raw_aliases = insp_f.get("term"), insp_f.get("aliases")
    else:
        return None
    if isinstance(meta, Mapping) and meta.get("scope") in GLOSSARY_SCOPES:
        b_scope, b_scope_id = str(meta["scope"]), meta.get("scopeId")
    keys = [nt] if isinstance(raw_term, str) and (nt := norm_term(raw_term)) else []
    if isinstance(raw_aliases, (list, tuple)):
        keys.extend(na for a in raw_aliases if isinstance(a, str) and (na := norm_term(a)))
    return b_scope, (str(b_scope_id) if b_scope_id is not None else None), keys


def _index_lookup_entries(book: GlossaryBook, allowed: set[tuple[str, str | None]], include_proposed: bool) -> tuple[
    dict[tuple[str, str | None], dict[str, tuple[str, str, str, Mapping[str, Any]]]],
    dict[tuple[str, str | None], dict[str, tuple[str, str, str | None]]],
    dict[tuple[str, str | None], dict[str, tuple[str, str, str | None]]],
]:
    index: dict[tuple[str, str | None], dict[str, tuple[str, str, str, Mapping[str, Any]]]] = {}
    block_active: dict[tuple[str, str | None], dict[str, tuple[str, str, str | None]]] = {}
    block_proposed: dict[tuple[str, str | None], dict[str, tuple[str, str, str | None]]] = {}
    for rid, item in book.items.items():
        st, meta = book.status(item), book.control["members"].get(rid)
        meta_st = meta.get("status") if isinstance(meta, Mapping) else None
        item_st = item.get("status")
        lifecycle = "active" if "active" in (item_st, meta_st) else ("proposed" if "proposed" in (item_st, meta_st) else str(item.get("lifecycleStatus") or item_st or "proposed"))
        is_broken = bool(item.get("brokenScope")) or rid in book.scope_mismatches
        if st in ("active", "proposed") and (st == "active" or include_proposed) and not is_broken and (card := book.cards.get(rid)) is not None:
            if (s_key := (str(card["scope"]), card.get("scopeId"))) in allowed:
                bucket = index.setdefault(s_key, {})
                for key, m_by in ((norm_term(card["term"]), "term"), *((norm_term(a), "alias") for a in card["aliases"])):
                    if (prev := bucket.get(key)) is None or (prev[2] == "proposed" and st == "active"):
                        bucket[key] = (rid, m_by, st, card)
        elif (st == "needs_review" or is_broken) and lifecycle in ("active", "proposed") and (lifecycle == "active" or include_proposed):
            if (ext := _extract_block_keys(book, rid, item, meta if isinstance(meta, Mapping) else None)) is not None and (ext[0], ext[1]) in allowed and ext[2]:
                b_bucket = (block_active if lifecycle == "active" else block_proposed).setdefault((ext[0], ext[1]), {})
                for k in ext[2]:
                    b_bucket.setdefault(k, (rid, ext[0], ext[1]))
    if include_proposed:
        for q in book.control["proposalsQueue"]:
            if q.get("action") != "add_alias":
                continue
            tid = str(q.get("targetTermId") or "")
            t_item, t_card = book.items.get(tid), book.cards.get(tid)
            if t_item is None or book.status(t_item) != "active" or t_item.get("brokenScope") or tid in book.scope_mismatches or t_card is None:
                continue
            if (s_key := (str(t_card["scope"]), t_card.get("scopeId"))) in allowed:
                a_card = {"term": t_card["term"], "definition": t_card["definition"], "outputForm": t_card["outputForm"],
                          "question": q.get("question"), "scope": t_card["scope"], "scopeId": t_card["scopeId"], "targetTermId": tid}
                bucket = index.setdefault(s_key, {})
                for alias in q.get("aliases", ()):
                    if (ak := norm_term(str(alias))) and bucket.get(ak) is None:
                        bucket[ak] = (str(q["proposalId"]), "alias", "proposed", a_card)
    return index, block_active, block_proposed


def glossary_lookup(
    root: Path | str, query: Mapping[str, Any] | None = None, *, terms: Sequence[str] | None = None,
    direction_id: str | None = None, project_id: str | None = None, include_proposed: bool = True,
    audience: str = "owner", without_personalization: bool = False, scope_resolver: ScopeResolver, now: str | None = None,
) -> dict[str, Any]:
    """Batch lookup up to 50 terms/aliases across active and proposed glossary cards."""
    if query is not None:
        need(isinstance(query, Mapping) and not (set(query.keys()) - _LOOKUP_KEYS) and not ("terms" in query and "term" in query))
        terms = [query["term"]] if "term" in query else query.get("terms")
        direction_id = pick_alias_key(query, "directionId", "direction_id", direction_id)
        project_id = pick_alias_key(query, "projectId", "project_id", project_id)
        include_proposed = pick_alias_key(query, "includeProposed", "include_proposed", include_proposed)
        audience, without_personalization = query.get("audience", audience), query.get("withoutPersonalization", without_personalization)
    if not check_access(audience, without_personalization):
        return {"status": "disabled", "revision": None, "dataOnly": True, "matches": [], "unknown": []}
    if type(include_proposed) is not bool or not isinstance(terms, (list, tuple)) or not (1 <= len(terms) <= MAX_LOOKUP_TERMS):
        raise ValueError("invalid_fields")
    clean_terms = [validate_term(t) for t in terms]
    need((direction_id is None or isinstance(direction_id, str)) and (project_id is None or isinstance(project_id, str)), "invalid_scope")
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
        index, block_active, block_proposed = _index_lookup_entries(book, set(chain), include_proposed)
        matches, unknown, needs_review = [], [], []
        for idx, q_raw in enumerate(clean_terms):
            q_norm = norm_term(q_raw)
            matched_hit: tuple[str, str, str, Mapping[str, Any]] | None = None
            blocked: tuple[str, str, str | None] | None = None
            for sk in chain:
                if (ab := block_active.get(sk, {}).get(q_norm)) is not None:
                    blocked = ab; break
                if (h := index.get(sk, {}).get(q_norm)) is not None and h[2] == "active":
                    matched_hit = h; break
                if include_proposed and (pb := block_proposed.get(sk, {}).get(q_norm)) is not None:
                    blocked = pb; break
                if h is not None:
                    matched_hit = h; break
            if blocked is not None:
                needs_review.append({"index": idx, "term": q_raw, "id": blocked[0], "scope": blocked[1], "scopeId": blocked[2], "status": "needs_review"})
            elif matched_hit is not None:
                row: dict[str, Any] = {
                    "index": idx, "term": matched_hit[3]["term"], "matchedBy": matched_hit[1], "status": matched_hit[2],
                    "definition": matched_hit[3]["definition"], "outputForm": matched_hit[3]["outputForm"], "question": matched_hit[3]["question"],
                    "scope": matched_hit[3]["scope"], "scopeId": matched_hit[3]["scopeId"], "id": matched_hit[0],
                }
                if matched_hit[3].get("targetTermId") is not None:
                    row["targetTermId"] = matched_hit[3]["targetTermId"]
                matches.append(row)
            else:
                unknown.append(q_raw)
        res: dict[str, Any] = {"status": "needs_review" if needs_review else "ok", "revision": book.revision(), "dataOnly": True, "matches": matches, "unknown": unknown}
        return {**res, "needsReview": needs_review} if needs_review else res


def _parse_nonneg_opt_int(val: Any) -> int | None:
    if val is None:
        return None
    need(type(val) is int and val >= 0)
    return int(val)


def _parse_opt_bool(val: Any) -> bool:
    if val is None:
        return False
    need(type(val) is bool)
    return bool(val)


def parse_glossary_query(
    filters: Mapping[str, Any] | None = None, *, query: str | None = None, scope: str | None = None, scope_id: str | None = None,
    status: str | None = None, limit: int | None = None, offset: int | None = None, audience: str = "owner",
    without_personalization: bool = False, allowed_keys: frozenset[str] = _VIEW_KEYS, rec_id: str | None = None,
) -> tuple[str, str, str | None, str | None, int, int, bool, str | None, dict[str, Any]]:
    """Validate search/view filters and return normalized query tuple plus access flag and extended filters."""
    ext_raw: dict[str, Any] = {}
    if filters is not None:
        need(isinstance(filters, Mapping) and not (set(filters.keys()) - allowed_keys))
        rec_id, query, scope, status = filters.get("id", rec_id), filters.get("query", query), filters.get("scope", scope), filters.get("status", status)
        scope_id, limit, offset = pick_alias_key(filters, "scopeId", "scope_id", scope_id), filters.get("limit", limit), filters.get("offset", offset)
        audience, without_personalization = filters.get("audience", audience), filters.get("withoutPersonalization", without_personalization)
        ext_raw = {
            "visibility": filters.get("visibility"),
            "minSources": pick_alias_key(filters, "minSources", "min_sources"),
            "maxSources": pick_alias_key(filters, "maxSources", "max_sources"),
            "olderThanDays": pick_alias_key(filters, "olderThanDays", "older_than_days"),
            "staleOnly": pick_alias_key(filters, "staleOnly", "stale_only"),
            "hasActiveCollision": pick_alias_key(filters, "hasActiveCollision", "has_active_collision"),
            "origin": filters.get("origin"),
        }
    allowed, eff_status = check_access(audience, without_personalization), ("active" if status is None else status)
    need(eff_status in (*GLOSSARY_STATUSES, "all"))
    need(scope in (None, "all", *GLOSSARY_SCOPES) and not (scope == "vault" and scope_id is not None) and (scope_id is None or isinstance(scope_id, str)), "invalid_scope")
    eff_limit, eff_offset = (DEFAULT_SEARCH_LIMIT if limit is None else limit), (0 if offset is None else offset)
    need(type(eff_limit) is int and 1 <= eff_limit <= MAX_SEARCH_LIMIT and type(eff_offset) is int and eff_offset >= 0 and (query is None or isinstance(query, str)))
    min_src = _parse_nonneg_opt_int(ext_raw.get("minSources"))
    max_src = _parse_nonneg_opt_int(ext_raw.get("maxSources"))
    if min_src is not None and max_src is not None:
        need(min_src <= max_src)
    ext: dict[str, Any] = {
        "visibility": validate_filter_visibility(ext_raw.get("visibility")),
        "minSources": min_src,
        "maxSources": max_src,
        "olderThanDays": _parse_nonneg_opt_int(ext_raw.get("olderThanDays")),
        "staleOnly": _parse_opt_bool(ext_raw.get("staleOnly")),
        "hasActiveCollision": _parse_opt_bool(ext_raw.get("hasActiveCollision")),
        "origin": validate_filter_origin(ext_raw.get("origin")),
    }
    return (
        norm_term(query) if isinstance(query, str) and query.strip() else "",
        str(eff_status), scope, scope_id, eff_limit, eff_offset, allowed,
        None if rec_id is None else validate_uuidv4(rec_id), ext,
    )


def _row_matches_query(v: Mapping[str, Any], q_norm: str) -> bool:
    if not q_norm:
        return True
    raw_al = v.get("aliases")
    aliases = raw_al if isinstance(raw_al, (list, tuple)) else ()
    hay = " ".join([
        str(v.get("term") or ""), *(str(a) for a in aliases),
        str(v.get("definition") or ""), str(v.get("outputForm") or ""), str(v.get("question") or ""),
    ])
    return q_norm in norm_term(hay)


def filter_glossary_rows(book: GlossaryBook, query_spec: Sequence[Any], *, status_key: str = "status") -> tuple[list[dict[str, Any]], int, int | None]:
    """Filter, sort, and paginate glossary item views and queue-only proposals."""
    q_norm, eff_status, scope, scope_id, eff_limit, eff_offset, _ = query_spec[:7]
    rec_id = query_spec[7] if len(query_spec) > 7 else None
    ext: Mapping[str, Any] = query_spec[8] if len(query_spec) > 8 and isinstance(query_spec[8], Mapping) else {}
    if rec_id is not None:
        if rec_id in book.items:
            candidates = [book.item_view(rec_id)]
        elif (q_hit := next((q for q in book.control["proposalsQueue"] if q.get("proposalId") == rec_id), None)) is not None:
            candidates = [queue_proposal_view(book, q_hit)]
        else:
            candidates = []
    else:
        candidates = [book.item_view(rid) for rid in sorted(book.items)]
        candidates.extend(queue_proposal_view(book, q) for q in book.control["proposalsQueue"] if str(q["proposalId"]) not in book.items)
    rows: list[dict[str, Any]] = []
    for v in candidates:
        if not ((eff_status == "all" or v.get(status_key) == eff_status) and (scope in (None, "all") or v.get("scope") == scope) and (scope_id is None or v.get("scopeId") == scope_id)):
            continue
        if not _row_matches_query(v, q_norm):
            continue
        if ext and not matches_extended_filters(
            v, now_str=book.now, visibility=str(ext.get("visibility", "all")),
            min_sources=ext.get("minSources"), max_sources=ext.get("maxSources"),
            older_than_days=ext.get("olderThanDays"), stale_only=bool(ext.get("staleOnly")),
            has_active_collision=bool(ext.get("hasActiveCollision")), origin=ext.get("origin"),
        ):
            continue
        rows.append(v)
    if eff_status == "proposed":
        sort_proposed_rows(rows)
    else:
        rows.sort(key=lambda r: (norm_term(str(r.get("term") or "")), str(r.get("id") or "")))
    total = len(rows)
    return rows[eff_offset : eff_offset + eff_limit], total, (eff_offset + eff_limit if eff_offset + eff_limit < total else None)


def collect_proposal_rows(book: GlossaryBook) -> list[dict[str, Any]]:
    """Collect all open proposed items (card-backed + queue-only) with conflict annotations."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for q in book.control["proposalsQueue"]:
        seen.add(pid := str(q["proposalId"]))
        tid = q.get("targetTermId")
        if q["action"] == "save_term" and tid is None and pid in book.items:
            v = book.item_view(pid)
            conflicts = book.find_conflicts(v["scope"], v["scopeId"], v["term"], v["aliases"], exclude_id=pid)
            rows.append({**v, "proposalId": pid, "action": "save_term", "targetTermId": None, "requestId": str(q["requestId"]),
                         "proposedAt": str(q["proposedAt"]), "targetStatus": None, "queueOnly": False, "conflicts": conflicts, "dataOnly": True})
        else:
            qv = queue_proposal_view(book, q)
            conflicts = book.find_conflicts(qv["scope"], qv["scopeId"], qv["term"], qv["aliases"], exclude_id=(str(tid) if tid is not None else pid))
            if q["action"] == "add_alias" and isinstance(tid, str) and (t_card := book.cards.get(tid)) is not None:
                existing = {norm_term(t_card["term"]), *(norm_term(a) for a in t_card["aliases"])}
                conflicts.extend({"code": "alias_exists", "id": tid, "term": t_card["term"], "status": "active", "matchedKey": norm_term(a)}
                                 for a in qv["aliases"] if norm_term(a) in existing)
            rows.append({**qv, "conflicts": conflicts, "dataOnly": True})
    for rid, item in sorted(book.items.items()):
        if item["status"] == "proposed" and rid not in seen:
            v = book.item_view(rid)
            rows.append({**v, "proposalId": rid, "action": "save_term", "targetTermId": None, "proposedAt": item["createdAt"],
                         "targetStatus": None, "queueOnly": False, "dataOnly": True,
                         "conflicts": book.find_conflicts(v["scope"], v["scopeId"], v["term"], v["aliases"], exclude_id=rid)})
    return rows


def filter_owner_proposals(
    book: GlossaryBook, filters: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int, int, int, int | None, dict[str, int]]:
    """Filter, sort, and paginate owner proposals while returning unfiltered proposalCounts."""
    flt = filters or {}
    q_spec = parse_glossary_query(
        flt, status="proposed", limit=flt.get("limit", 20) if isinstance(flt, Mapping) else 20,
        offset=flt.get("offset", 0) if isinstance(flt, Mapping) else 0, allowed_keys=_PROPOSAL_VIEW_KEYS,
    )
    q_norm, _, scope, scope_id, eff_limit, eff_offset, _, _, ext = q_spec
    all_rows = collect_proposal_rows(book)
    counts = compute_proposal_counts(all_rows)
    filtered: list[dict[str, Any]] = []
    for row in all_rows:
        if scope not in (None, "all") and row.get("scope") != scope:
            continue
        if scope_id is not None and row.get("scopeId") != scope_id:
            continue
        if not _row_matches_query(row, q_norm):
            continue
        if not matches_extended_filters(
            row, now_str=book.now, visibility=str(ext["visibility"]),
            min_sources=ext["minSources"], max_sources=ext["maxSources"],
            older_than_days=ext["olderThanDays"], stale_only=bool(ext["staleOnly"]),
            has_active_collision=bool(ext["hasActiveCollision"]), origin=ext["origin"],
        ):
            continue
        filtered.append(row)
    sort_proposed_rows(filtered)
    total = len(filtered)
    next_offset = eff_offset + eff_limit if eff_offset + eff_limit < total else None
    return filtered[eff_offset : eff_offset + eff_limit], total, eff_offset, eff_limit, next_offset, counts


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
        fp = resolve_glossary_scope(resolver, norm["scope"], norm["scopeId"])
        if (tid := norm["targetTermId"]) is not None:
            t_item = get_glossary_item(book, tid)
            need(book.status(t_item) != "needs_review", "needs_review")
            need(t_item["status"] == "active" and not t_item.get("brokenScope"), "invalid_transition")
            need(bool(norm["definition"]), "invalid_fields")
        conflicts = book.find_conflicts(norm["scope"], norm["scopeId"], norm["term"], norm["aliases"], exclude_id=norm["targetTermId"])
    else:
        t_item = get_glossary_item(book, tid := norm["targetTermId"])
        need(book.status(t_item) != "needs_review", "needs_review")
        need(t_item["status"] == "active" and not t_item.get("brokenScope"), "invalid_transition")
        t_card, fp = book.cards[tid], str(t_item["scopeFingerprint"])
        existing = {norm_term(t_card["term"]), *(norm_term(a) for a in t_card["aliases"])}
        conflicts = book.find_conflicts(t_card["scope"], t_card["scopeId"], t_card["term"], norm["aliases"], exclude_id=tid)
        conflicts.extend({"code": "alias_exists", "id": tid, "term": t_card["term"], "status": "active", "matchedKey": norm_term(a)} for a in norm["aliases"] if norm_term(a) in existing)
    return norm, proposal_preview_revision(book.revision(), norm, fp), conflicts, fp


def _same_proposal(q: Mapping[str, Any], norm: Mapping[str, Any]) -> bool:
    if q.get("action") != norm["action"] or q.get("targetTermId") != norm["targetTermId"]:
        return False
    if [norm_term(str(a)) for a in q.get("aliases", ())] != [norm_term(a) for a in norm["aliases"]]:
        return False
    if q.get("question") != norm.get("question") or list(q.get("sources") or ()) != list(norm.get("sources") or ()):
        return False
    return True if norm["action"] == "add_alias" else (
        norm_term(str(q.get("term", ""))) == norm_term(norm["term"]) and q.get("scope") == norm["scope"]
        and q.get("scopeId") == norm["scopeId"] and q.get("definition") == norm["definition"] and q.get("outputForm") == norm.get("outputForm")
    )


def _find_matching_proposed(book: GlossaryBook, norm: Mapping[str, Any]) -> str | None:
    cand_keys = {norm_term(str(norm["term"])), *(norm_term(str(a)) for a in norm.get("aliases") or ())}
    cand_keys.discard("")
    scope, scope_id = norm["scope"], norm["scopeId"]
    for rid in sorted(book.items):
        item = book.items[rid]
        if book.status(item) != "proposed" or (card := book.cards.get(rid)) is None:
            continue
        if card["scope"] != scope or card.get("scopeId") != scope_id:
            continue
        ex_keys = {norm_term(str(card["term"])), *(norm_term(str(a)) for a in card.get("aliases") or ())}
        if cand_keys & ex_keys:
            return rid
    return None


def _merge_into_existing_proposed(
    book: GlossaryBook, existing_id: str, norm: Mapping[str, Any], *, eff_origin: str, via: str,
) -> tuple[str, int, str, bool]:
    ex_item = book.items[existing_id]
    ex_card = dict(book.cards[existing_id])
    settings = book.settings()
    was_vis = compute_visibility(ex_item, ex_card, settings)

    seen_src: set[str] = set()
    merged_sources: list[str] = []
    for raw_s in (*(ex_card.get("sources") or ()), *(norm.get("sources") or ())):
        if isinstance(raw_s, str) and (clean_s := raw_s.strip()) and clean_s not in seen_src:
            seen_src.add(clean_s)
            merged_sources.append(clean_s)
    merged_sources = merged_sources[:MAX_SOURCES]

    canon_norm = norm_term(str(ex_card["term"]))
    seen_al: set[str] = {canon_norm}
    merged_aliases: list[str] = []
    for raw_a in (*(ex_card.get("aliases") or ()), norm["term"], *(norm.get("aliases") or ())):
        if isinstance(raw_a, str) and (ak := norm_term(raw_a)) and ak not in seen_al:
            seen_al.add(ak)
            merged_aliases.append(raw_a.strip())
    merged_aliases = merged_aliases[:MAX_ALIASES]

    new_card = {
        "term": ex_card["term"],
        "aliases": merged_aliases,
        "definition": ex_card["definition"] or norm["definition"],
        "outputForm": ex_card["outputForm"] if ex_card.get("outputForm") is not None else norm.get("outputForm"),
        "question": ex_card["question"] if ex_card.get("question") is not None else norm.get("question"),
        "sources": merged_sources,
        "scope": ex_card["scope"],
        "scopeId": ex_card.get("scopeId"),
    }
    ex_item["lastSeenAt"] = book.now
    ex_item["updatedAt"] = book.now
    if eff_origin == "owner_direct":
        ex_item["origin"] = "owner_direct"
        ex_item.pop("visibilityManual", None)
    src_count = unique_source_count(merged_sources)
    if src_count >= settings["inboxMinSources"] or ex_item.get("origin") == "owner_direct":
        ex_item.pop("visibilityManual", None)
        ex_item["visibility"] = "inbox"
    new_vis = compute_visibility(ex_item, new_card, settings) or "backlog"
    ex_item["visibility"] = new_vis
    promoted = was_vis == "backlog" and new_vis == "inbox"
    ex_item["events"].append({"type": "updated", "at": book.now, "via": via})
    book.stage_card(existing_id, new_card, ex_item)
    sync_queue_from_book(book, existing_id)
    return book.revisions[existing_id], src_count, new_vis, promoted


def resolve_payload_origin(payload: Mapping[str, Any], norm: Mapping[str, Any]) -> str:
    """Resolve optional origin from payload or change, rejecting mismatched values."""
    top_origin = validate_proposal_origin(payload.get("origin"))
    chg_origin = validate_proposal_origin(norm.get("origin"))
    if top_origin is not None and chg_origin is not None and top_origin != chg_origin:
        raise ValueError("invalid_fields")
    return top_origin or chg_origin or "agent_proposal"


def glossary_propose(
    root: Path | str, payload: Mapping[str, Any], *, channel: str = "cli",
    scope_resolver: ScopeResolver, now: str | None = None,
) -> dict[str, Any]:
    """Submit an idempotent agent glossary proposal into proposalsQueue (never activates)."""
    need(isinstance(payload, Mapping) and not (set(payload.keys()) - {"audience", "revision", "requestId", "request_id", "change", "withoutPersonalization", "origin"}) and "change" in payload)
    if not check_access(payload.get("audience"), payload.get("withoutPersonalization", False)):
        return {"status": "disabled"}
    req_id, rev = validate_uuidv4(pick_alias_key(payload, "requestId", "request_id")), validate_hex64(payload.get("revision"))
    via = map_channel("agent_cli" if channel == "cli" else channel)
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        book = load_glossary(vault_root, now=now, scope_resolver=scope_resolver, require_scopes=False, use_lock=False)
        need(not book.fatal, "damaged")
        if not book.control["enabled"] or not book.control["proposals"]:
            return {"status": "disabled"}
        if (gone_at := book.control["gone"].get(req_id)) is not None and is_fresh_retention(book.now, gone_at):
            return {"status": "gone"}
        norm = validate_proposal_change(payload["change"])
        eff_origin = resolve_payload_origin(payload, norm)
        top_origin = validate_proposal_origin(payload.get("origin"))
        fp_obj: dict[str, Any] = {"audience": "owner", "change": norm, "revision": rev}
        if top_origin is not None:
            fp_obj["origin"] = top_origin
        input_fp = glossary_digest(fp_obj)
        if (rc := book.control["receipts"].get(req_id)) is not None:
            need(rc["fingerprint"] == input_fp, "conflict")
            return {"status": "proposed", "id": rc["id"], "requestId": req_id, "revision": rc["revision"], "deduplicated": True, "dataOnly": True}
        norm, expected_rev, _, fp = prepare_proposal(book, payload["change"], scope_resolver)
        need(rev == expected_rev, "stale_revision"); prune_glossary_retention(book)
        need(len(book.control["receipts"]) < MAX_RECEIPTS, "queue_full")
        if norm["action"] == "save_term" and norm["targetTermId"] is None and (existing_id := _find_matching_proposed(book, norm)) is not None:
            rec_rev, src_count, vis, promoted = _merge_into_existing_proposed(book, existing_id, norm, eff_origin=eff_origin, via=via)
            book.control["receipts"][req_id] = make_glossary_receipt(req_id, existing_id, norm["action"], rec_rev, input_fp, book.now, target_term_id=None)
            book.publish()
            return {
                "status": "proposed", "id": existing_id, "requestId": req_id, "revision": rec_rev,
                "deduplicated": True, "merged": True, "sourceCount": src_count,
                "visibility": vis, "promotedToInbox": promoted, "dataOnly": True,
            }
        if (dedup_q := next((q for q in book.control["proposalsQueue"] if _same_proposal(q, norm)), None)) is not None:
            pid = str(dedup_q["proposalId"])
            rec_rev, dedup = book.revisions.get(str(dedup_q["targetTermId"]) if dedup_q.get("targetTermId") is not None else pid, expected_rev), True
            book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
            extra_res: dict[str, Any] = {}
        else:
            need(len(book.control["proposalsQueue"]) < MAX_OPEN_PROPOSALS, "queue_full")
            pid, dedup = str(uuid.uuid4()), False
            extra_res = {}
            if norm["action"] == "save_term" and norm["targetTermId"] is None:
                c_data = {k: norm[k] for k in CARD_FIELD_KEYS}
                new_item = new_glossary_item(book, pid, "proposed", eff_origin, fp, via, "proposed", requestId=req_id)
                vis = compute_visibility(new_item, c_data, book.settings()) or "backlog"
                new_item["visibility"] = vis
                book.stage_card(pid, c_data, new_item)
                rec_rev = book.revisions[pid]
                q_row = {"proposalId": pid, "action": "save_term", "targetTermId": None, **c_data, "requestId": req_id, "proposedAt": book.now}
                extra_res = {"sourceCount": unique_source_count(c_data["sources"]), "visibility": vis}
            elif norm["action"] == "save_term":
                c_data, rec_rev = {k: norm[k] for k in CARD_FIELD_KEYS}, book.revisions[norm["targetTermId"]]
                book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
                q_row = {"proposalId": pid, "action": "save_term", "targetTermId": norm["targetTermId"], **c_data, "requestId": req_id, "proposedAt": book.now}
            else:
                t_card, rec_rev = book.cards[norm["targetTermId"]], book.revisions[norm["targetTermId"]]
                book.changes.setdefault(storage.inside_vault(book.root, GLOSSARY_CONTROL_PATH), b"")
                q_row = {"proposalId": pid, "action": "add_alias", "targetTermId": norm["targetTermId"], "term": t_card["term"],
                         "aliases": norm["aliases"], "definition": t_card["definition"], "outputForm": t_card["outputForm"],
                         "question": norm["question"], "sources": norm["sources"], "scope": t_card["scope"], "scopeId": t_card["scopeId"],
                         "requestId": req_id, "proposedAt": book.now}
            book.control["proposalsQueue"].append(q_row)
        book.control["receipts"][req_id] = make_glossary_receipt(req_id, pid, norm["action"], rec_rev, input_fp, book.now, target_term_id=norm["targetTermId"])
        book.publish()
        return {"status": "proposed", "id": pid, "requestId": req_id, "revision": rec_rev, "deduplicated": dedup, "dataOnly": True, **extra_res}
