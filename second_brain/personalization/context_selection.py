"""Pure situational context selection engine (query validation, candidates, resolve, and verify)."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import storage
from .context_cards import parse_context_card
from .context_model import (
    CONTEXT_OPERATIONS, MAX_CANDIDATES, PAGE_MAX_BYTES, PAGE_MAX_ITEMS, PURPOSE_VALUES,
    RESOLVE_MAX_BYTES, RESOLVE_MAX_SKILLS, context_digest, normalize_group_key,
    parse_strict_utc, selection_query_revision, validate_hex64, validate_target_shape, validate_uuidv4,
)
from .context_repo import ContextBook, card_path_for, mark_load_error, read_bytes_fast, verify_card_bytes, version_path

_OPERATION_SET: frozenset[str] = frozenset(CONTEXT_OPERATIONS)
_AUDIENCE_SET: frozenset[str] = frozenset(("owner", "third_party", "unknown"))
_PURPOSE_SET: frozenset[str] = frozenset(PURPOSE_VALUES)
_VOTE_SET: frozenset[str] = frozenset(("yes", "no", "unclear"))
_CandidateRow = tuple[int, int, str, dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]


def _compact_json_bytes(payload: Mapping[str, Any]) -> int:
    return len(json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _target_key(target: Mapping[str, Any]) -> tuple[Any, ...]:
    kind = target.get("kind")
    if kind == "vault":
        return ("vault",)
    if kind == "source":
        return ("source", target.get("id"), target.get("sourceKey"))
    if kind == "report_template":
        return ("report_template", target.get("id"), target.get("version"))
    return (kind, target.get("id"), None)


def _validate_common_query_fields(query: Mapping[str, Any]) -> dict[str, Any]:
    target = validate_target_shape(query["target"])
    operation, audience, purpose = query["operation"], query["audience"], query["purpose"]
    if not isinstance(operation, str) or operation not in _OPERATION_SET:
        raise ValueError("invalid_fields")
    if not isinstance(audience, str) or audience not in _AUDIENCE_SET:
        raise ValueError("invalid_fields")
    if not isinstance(purpose, str) or purpose not in _PURPOSE_SET:
        raise ValueError("invalid_fields")
    without_p = query["withoutPersonalization"] if "withoutPersonalization" in query else False
    if type(without_p) is not bool:
        raise ValueError("invalid_fields")
    skip_ids: tuple[str, ...] = ()
    if "skipSkillIds" in query:
        raw_skips = query["skipSkillIds"]
        if isinstance(raw_skips, (str, bytes, bytearray)) or not isinstance(raw_skips, Sequence):
            raise ValueError("invalid_fields")
        validated = [validate_uuidv4(item) for item in raw_skips]
        if len(set(validated)) != len(validated):
            raise ValueError("invalid_fields")
        skip_ids = tuple(sorted(validated))
    return {
        "target": target, "operation": operation, "audience": audience,
        "purpose": purpose, "withoutPersonalization": without_p, "skipSkillIds": skip_ids,
    }


def validate_candidates_query(query: Any) -> dict[str, Any]:
    """Validate and normalize a situational context `candidates` query."""
    if not isinstance(query, Mapping):
        raise ValueError("invalid_fields")
    required, optional = {"target", "operation", "audience", "purpose"}, {"withoutPersonalization", "skipSkillIds", "offset", "revision"}
    keys = set(query.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("invalid_fields")
    base = _validate_common_query_fields(query)
    offset = query["offset"] if "offset" in query else 0
    if type(offset) is not int or offset < 0:
        raise ValueError("invalid_fields")
    revision = query.get("revision")
    if offset > 0 and revision is None:
        raise ValueError("invalid_fields")
    if revision is not None:
        revision = validate_hex64(revision, error_code="invalid_fields")
    return {**base, "offset": offset, "revision": revision}


def validate_resolve_query(query: Any) -> dict[str, Any]:
    """Validate and normalize a situational context `resolve` / `verify` query."""
    if not isinstance(query, Mapping):
        raise ValueError("invalid_fields")
    required, optional = {"target", "operation", "audience", "purpose", "revision", "votes"}, {"withoutPersonalization", "skipSkillIds"}
    keys = set(query.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("invalid_fields")
    base = _validate_common_query_fields(query)
    revision = validate_hex64(query["revision"], error_code="invalid_fields")
    votes = query["votes"]
    if not isinstance(votes, Mapping) or not all(isinstance(k, str) for k in votes.keys()):
        raise ValueError("invalid_fields")
    return {**base, "revision": revision, "votes": dict(votes)}


def _fatal_status(book: ContextBook) -> str:
    if "context.incompatible" in book.issues and not (book.issues & {"context.damaged", "context.missing_pair", "context.unpaired"}):
        return "incompatible"
    return "damaged"


def _read_lazy_bytes(book: ContextBook, path: Path) -> tuple[bytes | None, bool]:
    if path in book.changes:
        return book.changes[path], False
    if path in book.raw:
        return book.raw[path], False
    if not book.lazy_selection:
        return None, False
    versions: storage.PreviousVersions = book.pending_versions or {}
    try:
        raw = read_bytes_fast(path, versions)
    except FileNotFoundError:
        return None, False
    except OSError as exc:
        mark_load_error(book, exc)
        return None, True
    book.raw[path] = raw
    return raw, False


def _ensure_skill_for_selection(book: ContextBook, skill_id: str, s_item: Mapping[str, Any]) -> dict[str, Any] | None:
    if not book.lazy_selection or skill_id in book.cards or skill_id in book.review:
        return _approved_snapshot(book, skill_id, s_item)
    cp = card_path_for(book.root, "context_skill", skill_id)
    md_raw, io_err = _read_lazy_bytes(book, cp)
    if io_err:
        return None
    if md_raw is None:
        book.add_issue("context.missing_pair")
        book.review.add(skill_id)
        parsed: dict[str, Any] | None = None
    else:
        parsed = verify_card_bytes(book, skill_id, s_item, md_raw)
    if parsed is not None:
        return parsed
    vp = version_path(book.root, skill_id, int(s_item["version"]))
    _, snap_err = _read_lazy_bytes(book, vp)
    if snap_err:
        return None
    return _approved_snapshot(book, skill_id, s_item)


def _ensure_record_revision(book: ContextBook, rec_id: str, item: Mapping[str, Any]) -> str:
    rev = book.revisions.get(rec_id)
    if rev is not None:
        return rev
    rev = book.compute_record_revision(rec_id, item)
    book.revisions[rec_id] = rev
    return rev


def _approved_snapshot(book: ContextBook, rec_id: str, item: Mapping[str, Any]) -> dict[str, Any] | None:
    ver = int(item["version"])
    vp = version_path(book.root, rec_id, ver)
    snap_raw = book.changes.get(vp, book.raw.get(vp))
    ver_entry = next((v for v in item.get("versions", []) if v.get("version") == ver), None)
    if isinstance(snap_raw, bytes):
        if (
            ver_entry is None or ver_entry.get("unavailable")
            or context_digest(snap_raw) != ver_entry.get("digest")
            or ver_entry.get("digest") != item.get("approvedDigest")
        ):
            return None
        try:
            return parse_context_card(snap_raw, expected_kind=str(item["kind"]), expected_id=rec_id, expected_version=ver)
        except ValueError:
            return None
    card = book.cards.get(rec_id)
    if isinstance(card, Mapping) and card.get("type") == item["kind"] and card.get("id") == rec_id and card.get("version") == ver:
        return dict(card)
    return None


def _build_chain_lookup(
    norm_query: Mapping[str, Any], target_resolution: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[tuple[Any, ...], int], list[Any]] | None:
    if not isinstance(target_resolution, Mapping):
        return None
    chain, revisions = target_resolution.get("chain"), target_resolution.get("revisions")
    if isinstance(chain, (str, bytes)) or not isinstance(chain, Sequence) or not chain:
        return None
    if isinstance(revisions, (str, bytes)) or not isinstance(revisions, Sequence):
        return None
    chain_depth: dict[tuple[Any, ...], int] = {}
    chain_public: list[dict[str, Any]] = []
    for depth, step in enumerate(chain):
        if not isinstance(step, Mapping):
            return None
        key = _target_key(step)
        if key in chain_depth:
            return None
        chain_depth[key] = depth
        chain_public.append(dict(step))
    if _target_key(chain[0]) != _target_key(norm_query["target"]):
        return None
    return chain_public, chain_depth, list(revisions)


def _inspected_may_match(
    book: ContextBook,
    rec_id: str,
    b_card: Mapping[str, Any],
    chain_depth: Mapping[tuple[Any, ...], int],
    op: str,
    purpose: str,
    skip_ids: set[str],
    now_dt: datetime,
) -> bool:
    insp = book.inspected.get(rec_id)
    if insp is None:
        return rec_id not in book.cards
    wf = insp.get("fields") if isinstance(insp, Mapping) else None
    if not isinstance(wf, Mapping):
        return True
    try:
        norm_w_target = validate_target_shape(wf.get("target"))
    except ValueError:
        return True
    w_depth = chain_depth.get(_target_key(norm_w_target))
    if w_depth is None:
        return False
    if wf.get("coverage") == "self" and w_depth != 0:
        return False
    w_ops = wf.get("operations")
    if (
        isinstance(w_ops, list)
        and bool(w_ops)
        and all(isinstance(x, str) for x in w_ops)
        and w_ops != ["*"]
        and op not in w_ops
    ):
        return False
    w_purpose = wf.get("purpose")
    if isinstance(w_purpose, str) and w_purpose in _PURPOSE_SET and w_purpose != purpose:
        return False
    if "validUntil" in wf:
        try:
            if parse_strict_utc(wf["validUntil"]) <= now_dt:
                return False
        except ValueError:
            pass
    w_skill_id = wf.get("skillId")
    if isinstance(w_skill_id, str) and w_skill_id == b_card["skillId"]:
        w_s_item = book.items.get(w_skill_id)
        if w_skill_id in skip_ids or (
            isinstance(w_s_item, Mapping) and w_s_item.get("status") in ("paused", "revoked")
        ):
            return False
    return True


def _evaluate_applicable(
    book: ContextBook, norm_query: Mapping[str, Any], target_resolution: Mapping[str, Any],
) -> dict[str, Any]:
    if norm_query["audience"] != "owner" or norm_query["withoutPersonalization"] or not book.control["enabled"]:
        return {"status": "disabled"}
    if book.fatal:
        return {"status": _fatal_status(book)}
    parsed_chain = _build_chain_lookup(norm_query, target_resolution)
    if parsed_chain is None:
        return {"status": "invalid_scope"}
    chain_public, chain_depth, chain_revisions = parsed_chain
    now_dt = parse_strict_utc(book.now)
    skip_ids, op, purpose = set(norm_query["skipSkillIds"]), norm_query["operation"], norm_query["purpose"]

    applicable: list[_CandidateRow] = []
    expiry_boundary: list[list[Any]] = []
    for rec_id, b_item in sorted(book.items.items()):
        if b_item["kind"] != "context_binding" or b_item["status"] != "active":
            continue
        b_card = _approved_snapshot(book, rec_id, b_item)
        if b_card is None:
            return {"status": "needs_review"}
        if rec_id in book.review and _inspected_may_match(
            book, rec_id, b_card, chain_depth, op, purpose, skip_ids, now_dt,
        ):
            return {"status": "needs_review"}
        depth = chain_depth.get(_target_key(b_card["target"]))
        if depth is None or (b_card["coverage"] == "self" and depth != 0):
            continue
        ops = b_card["operations"]
        if (ops != ["*"] and op not in ops) or b_card["purpose"] != purpose:
            continue
        skill_id = str(b_card["skillId"])
        if skill_id in skip_ids:
            continue
        s_item = book.items.get(skill_id)
        if s_item is None or s_item["kind"] != "context_skill":
            return {"status": "needs_review"}
        if s_item["status"] != "active":
            continue

        valid_until = b_card.get("validUntil")
        if isinstance(valid_until, str):
            is_expired = parse_strict_utc(valid_until) <= now_dt
            expiry_boundary.append(["validUntil", rec_id, valid_until, is_expired])
            if is_expired:
                continue
        b_approved_at, s_approved_at = str(b_item["approvedAt"]), str(s_item["approvedAt"])
        if parse_strict_utc(b_approved_at) > now_dt:
            expiry_boundary.append(["approvedAt", rec_id, b_approved_at, False])
            continue
        if parse_strict_utc(s_approved_at) > now_dt:
            expiry_boundary.append(["approvedAt", skill_id, s_approved_at, False])
            continue
        s_card = _ensure_skill_for_selection(book, skill_id, s_item)
        if book.fatal:
            return {"status": _fatal_status(book)}
        if s_card is None:
            return {"status": "needs_review"}
        if rec_id in book.review or skill_id in book.review or b_item.get("brokenScope"):
            return {"status": "needs_review"}
        if book.lazy_selection and book.scope_checker is not None:
            try:
                res = book.scope_checker(b_card)
                fp = res["scopeFingerprint"] if isinstance(res, Mapping) else str(res)
                if fp != b_item.get("scopeFingerprint"):
                    return {"status": "needs_review"}
            except ValueError:
                return {"status": "needs_review"}
        applicable.append((depth, int(b_card["order"]), rec_id, b_item, b_card, s_item, s_card))

    applicable.sort(key=lambda row: (row[0], row[1], row[2]))
    applicable_records = [
        [r[3]["id"], _ensure_record_revision(book, r[3]["id"], r[3]), r[5]["id"], _ensure_record_revision(book, r[5]["id"], r[5])]
        for r in applicable
    ]
    expiry_boundary.sort()
    rev = selection_query_revision(
        book.root, book.control["generation"], book.control["enabled"], book.control["proposals"],
        chain_revisions, norm_query, applicable_records, expiry_boundary,
    )
    return {"status": "ok", "revision": rev, "chain": chain_public, "applicable": applicable}


def _candidate_entry(row: _CandidateRow) -> dict[str, Any]:
    depth, order, binding_id, _b_item, b_card, s_item, s_card = row
    entry: dict[str, Any] = {
        "bindingId": binding_id, "skillId": str(s_item["id"]), "version": int(s_item["version"]),
        "title": str(s_card["title"]), "scope": dict(b_card["target"]), "depth": depth, "match": b_card["match"],
    }
    if b_card["match"] == "when":
        entry["condition"] = str(b_card["condition"])
    entry["group"] = b_card.get("group", None)
    entry["order"] = order
    return entry


def context_candidates(
    book: ContextBook, query: Mapping[str, Any], target_resolution: Mapping[str, Any],
) -> dict[str, Any]:
    """Select, sort, and paginate short situational skill candidates without loading bodies."""
    norm_query = validate_candidates_query(query)
    evaluated = _evaluate_applicable(book, norm_query, target_resolution)
    if evaluated["status"] != "ok":
        return {"status": evaluated["status"], "candidates": []}
    if book.fatal:
        return {"status": _fatal_status(book), "candidates": []}

    rev: str = evaluated["revision"]
    if norm_query["revision"] is not None and norm_query["revision"] != rev:
        return {"status": "stale_revision", "revision": rev, "candidates": []}

    chain_public: list[dict[str, Any]] = evaluated["chain"]
    applicable: list[_CandidateRow] = evaluated["applicable"]
    total, offset = len(applicable), norm_query["offset"]
    all_candidates = [_candidate_entry(row) for row in applicable]

    if total > MAX_CANDIDATES:
        full_bytes = _compact_json_bytes({
            "status": "ok", "revision": rev, "chain": chain_public,
            "total": total, "offset": offset, "nextOffset": None, "candidates": all_candidates,
        })
        return {
            "status": "over_budget", "revision": rev, "count": total, "limit": MAX_CANDIDATES,
            "bytes": full_bytes, "byteLimit": PAGE_MAX_BYTES, "hint": "narrow_scope", "candidates": [],
        }
    if total == 0:
        if offset > 0:
            raise ValueError("invalid_fields")
        return {
            "status": "none", "revision": rev, "chain": chain_public,
            "total": 0, "offset": 0, "nextOffset": None, "candidates": [],
        }
    if offset >= total:
        raise ValueError("invalid_fields")

    for k in range(min(PAGE_MAX_ITEMS, total - offset), 0, -1):
        resp: dict[str, Any] = {
            "status": "ok", "revision": rev, "chain": chain_public, "total": total,
            "offset": offset, "nextOffset": (offset + k if offset + k < total else None),
            "candidates": all_candidates[offset : offset + k],
        }
        if _compact_json_bytes(resp) <= PAGE_MAX_BYTES:
            return resp

    single_bytes = _compact_json_bytes({
        "status": "ok", "revision": rev, "chain": chain_public, "total": total,
        "offset": offset, "nextOffset": (offset + 1 if offset + 1 < total else None),
        "candidates": all_candidates[offset : offset + 1],
    })
    return {
        "status": "over_budget", "revision": rev, "count": 1, "limit": PAGE_MAX_ITEMS,
        "bytes": single_bytes, "byteLimit": PAGE_MAX_BYTES, "hint": "narrow_scope", "candidates": [],
    }


def _verify_record_pair_bytes(book: ContextBook, item: Mapping[str, Any], kind: str) -> str | None:
    rec_id, ver = str(item["id"]), int(item["version"])
    if item.get("status") != "active":
        return "needs_review"
    if item.get("approvedVia") != "owner_web":
        return "damaged"
    versions = item.get("versions")
    if (
        not isinstance(versions, Sequence) or not versions or versions[-1].get("version") != ver
        or versions[-1].get("digest") != item.get("approvedDigest") or versions[-1].get("unavailable")
    ):
        return "damaged"
    cp, vp = card_path_for(book.root, kind, rec_id), version_path(book.root, rec_id, ver)
    card_raw, card_err = _read_lazy_bytes(book, cp)
    if card_err:
        return "damaged"
    snap_raw, snap_err = _read_lazy_bytes(book, vp)
    if snap_err:
        return "damaged"
    if not isinstance(card_raw, bytes) or not isinstance(snap_raw, bytes):
        return "needs_review"
    approved_digest = item["approvedDigest"]
    if context_digest(snap_raw) != approved_digest or context_digest(card_raw) != item["digest"] or card_raw != snap_raw:
        return "needs_review"
    cached_card = book.cards.get(rec_id)
    if not (isinstance(cached_card, Mapping) and cached_card.get("version") == ver and context_digest(card_raw) == approved_digest):
        try:
            parse_context_card(snap_raw, expected_kind=kind, expected_id=rec_id, expected_version=ver)
        except ValueError:
            return "needs_review"
    return None


def _verify_winners_integrity(book: ContextBook, winners: Sequence[_CandidateRow]) -> str | None:
    for _d, _o, binding_id, b_item, b_card, s_item, _s_card in winners:
        if binding_id in book.review or str(s_item["id"]) in book.review or b_item.get("brokenScope"):
            return "needs_review"
        if b_card.get("skillId") != s_item.get("id"):
            return "damaged"
        for item, kind in ((b_item, "context_binding"), (s_item, "context_skill")):
            err = _verify_record_pair_bytes(book, item, kind)
            if err is not None:
                return err
    return None


def _resolve_groups_and_dedup(
    applicable: Sequence[_CandidateRow], votes: Mapping[str, str],
) -> tuple[list[_CandidateRow], list[dict[str, str]], list[dict[str, str]]]:
    omitted_reason: dict[str, str] = {}
    matched: list[_CandidateRow] = []
    for row in applicable:
        if row[4]["match"] == "when" and votes[row[2]] == "no":
            omitted_reason[row[2]] = "condition_false"
        else:
            matched.append(row)

    groups: dict[tuple[str, str], list[_CandidateRow]] = defaultdict(list)
    for row in matched:
        grp = row[4].get("group")
        groups[("explicit", normalize_group_key(str(grp))) if grp is not None else ("skill", str(row[5]["id"]))].append(row)

    winner_ids: set[str] = set()
    conflict_ids: set[str] = set()
    for grp_rows in groups.values():
        min_depth = min(row[0] for row in grp_rows)
        at_min = [row for row in grp_rows if row[0] == min_depth]
        if len({str(row[5]["id"]) for row in at_min}) > 1:
            conflict_ids.update(row[2] for row in at_min)
        else:
            winner_ids.add(at_min[0][2])
            for row in at_min[1:]:
                omitted_reason[row[2]] = "duplicate"
            for row in grp_rows:
                if row[0] > min_depth:
                    omitted_reason[row[2]] = "shadowed"
    if conflict_ids:
        return [], [], [{"bindingId": row[2], "reason": "conflict"} for row in applicable if row[2] in conflict_ids]

    winners: list[_CandidateRow] = []
    seen_skills: set[str] = set()
    for row in matched:
        bid, sid = row[2], str(row[5]["id"])
        if bid not in winner_ids:
            continue
        if sid in seen_skills:
            omitted_reason[bid] = "duplicate"
            continue
        seen_skills.add(sid)
        winners.append(row)
    omitted = [{"bindingId": row[2], "reason": omitted_reason[row[2]]} for row in applicable if row[2] in omitted_reason]
    return winners, omitted, []


def context_resolve(
    book: ContextBook, query: Mapping[str, Any], target_resolution: Mapping[str, Any], *, include_bodies: bool = True,
) -> dict[str, Any]:
    """Resolve votes against current applicable candidates, enforcing shadowing, conflicts, and budgets."""
    norm_query = validate_resolve_query(query)
    evaluated = _evaluate_applicable(book, norm_query, target_resolution)
    if evaluated["status"] != "ok":
        return {"status": evaluated["status"], "selected": [], "omitted": []}
    if book.fatal:
        return {"status": _fatal_status(book), "selected": [], "omitted": []}

    rev: str = evaluated["revision"]
    if norm_query["revision"] != rev:
        return {"status": "stale_revision", "revision": rev, "selected": [], "omitted": []}

    applicable: list[_CandidateRow] = evaluated["applicable"]
    if len(applicable) > MAX_CANDIDATES:
        full_bytes = _compact_json_bytes({
            "status": "ok",
            "revision": rev,
            "chain": evaluated["chain"],
            "total": len(applicable),
            "offset": 0,
            "nextOffset": None,
            "candidates": [_candidate_entry(row) for row in applicable],
        })
        return {
            "status": "over_budget",
            "revision": rev,
            "count": len(applicable),
            "limit": MAX_CANDIDATES,
            "bytes": full_bytes,
            "byteLimit": PAGE_MAX_BYTES,
            "hint": "narrow_scope",
            "selected": [],
            "omitted": [],
        }
    raw_votes: Mapping[str, Any] = norm_query["votes"]
    required_when_ids = {row[2] for row in applicable if row[4]["match"] == "when"}
    if set(raw_votes.keys()) != required_when_ids or any(
        not isinstance(v, str) or v not in _VOTE_SET for v in raw_votes.values()
    ):
        raise ValueError("invalid_decisions")
    votes: dict[str, str] = {k: str(v) for k, v in raw_votes.items()}

    uncertain = [{"bindingId": r[2], "reason": "uncertain"} for r in applicable if r[4]["match"] == "when" and votes[r[2]] == "unclear"]
    if uncertain:
        return {"status": "uncertain", "revision": rev, "selected": [], "omitted": uncertain}

    winners, omitted, conflicts = _resolve_groups_and_dedup(applicable, votes)
    if conflicts:
        return {"status": "conflict", "revision": rev, "selected": [], "omitted": conflicts}
    if not winners:
        return {"status": "none", "revision": rev, "selected": [], "omitted": omitted}

    integrity_err = _verify_winners_integrity(book, winners)
    if integrity_err is not None:
        return {"status": integrity_err, "selected": [], "omitted": []}

    selected_full = [
        {
            "skillId": str(r[5]["id"]), "version": int(r[5]["version"]), "bindingId": r[2],
            "scope": dict(r[4]["target"]), "title": str(r[6]["title"]),
            "reason": ("always" if r[4]["match"] == "always" else "condition_met"), "body": str(r[6]["body"]),
        }
        for r in winners
    ]
    full_bytes = _compact_json_bytes({"status": "ok", "revision": rev, "selected": selected_full, "omitted": omitted})
    if len(winners) > RESOLVE_MAX_SKILLS or full_bytes > RESOLVE_MAX_BYTES:
        return {
            "status": "over_budget", "revision": rev, "count": len(winners), "limit": RESOLVE_MAX_SKILLS,
            "bytes": full_bytes, "byteLimit": RESOLVE_MAX_BYTES, "hint": "reduce_selected", "selected": [],
        }
    if include_bodies:
        return {"status": "ok", "revision": rev, "selected": selected_full, "omitted": omitted}
    return {
        "status": "ok", "revision": rev,
        "selected": [{"skillId": e["skillId"], "version": e["version"], "bindingId": e["bindingId"]} for e in selected_full],
        "omitted": omitted,
    }


def context_verify(book: ContextBook, query: Mapping[str, Any], target_resolution: Mapping[str, Any]) -> dict[str, Any]:
    """Re-verify selected situational context skills and budgets without returning bodies."""
    return context_resolve(book, query, target_resolution, include_bodies=False)
