"""Proposal reference lookup, preview, queue/receipt management, and 30-day retention."""

from __future__ import annotations

from typing import Any, Callable, Mapping
import uuid

from ..core import storage
from .context_cards import serialize_context_card
from .context_lint import compute_body_hash
from .context_model import (
    CONTEXT_SCHEMA_VERSION,
    MAX_OPEN_PROPOSALS,
    MAX_RECEIPTS,
    PROPOSAL_CHANNELS,
    context_digest,
    normalize_group_key,
    proposal_evidence_fingerprint,
    proposal_preview_revision,
    target_key,
    validate_hex64,
    validate_proposal_change,
    validate_title,
    validate_uuidv4,
)
from .context_repo import (
    CONTEXT_CONTROL_PATH,
    ContextBook,
    proposal_path,
    serialize_context_json,
    state_path,
)
from .primitives import check_personalization_access as _check_channel_access, is_fresh_retention

ScopeResolver = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def _is_fresh_retention(book: ContextBook, at: str) -> bool:
    return is_fresh_retention(book.now, at)


def count_open_proposals(book: ContextBook) -> int:
    """Count open agent proposals currently occupying the owner review queue."""
    return sum(
        1 for item in book.items.values()
        if item["kind"] == "context_proposal"
        and item["status"] == "proposed"
        and item["origin"] == "agent_proposal"
    )


def count_active_receipts(book: ContextBook) -> int:
    """Count receipts that remain active after retention pruning (without mutating book)."""
    return sum(
        1 for row in book.control["receipts"].values()
        if not (row.get("status") in ("accepted", "rejected") and not _is_fresh_retention(book, row["createdAt"]))
    )


def _card_change_without_eval(change: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in change.items() if k != "evalSpec"}


def _proposal_dedup_key(change: Mapping[str, Any]) -> tuple[Any, ...]:
    action = str(change.get("action") or "")
    sk = change.get("skill") if isinstance(change.get("skill"), Mapping) else None
    bd = change.get("binding") if isinstance(change.get("binding"), Mapping) else None
    norm_title = normalize_group_key(str(sk["title"])) if sk and isinstance(sk.get("title"), str) else ""
    if action == "save_pair" and bd is not None:
        return ("save_pair", target_key(bd["target"]), norm_title)
    if action == "save_skill" and sk is not None:
        return ("save_skill", sk.get("id") or None, norm_title)
    if action == "save_binding" and bd is not None:
        return ("save_binding", bd.get("id") or None, bd.get("skillId"), target_key(bd["target"]))
    return (action,)


def _proposal_body_hash(change: Mapping[str, Any]) -> str | None:
    sk = change.get("skill")
    if isinstance(sk, Mapping) and isinstance(sk.get("body"), str):
        return compute_body_hash(sk["body"])
    return None


def find_matching_open_proposal(
    book: ContextBook,
    norm_change: Mapping[str, Any],
    evidence_fp: str,
    base_revision: str | None = None,
    *,
    allow_semantic_update: bool = False,
) -> str | None:
    """Find an identical or semantically duplicate open agent proposal not flagged for review."""
    card_change = _card_change_without_eval(norm_change)
    cand_key = _proposal_dedup_key(card_change)
    cand_body_hash = _proposal_body_hash(card_change)
    semantic_hit: str | None = None
    for pid, p_item in sorted(book.items.items()):
        if (
            p_item["kind"] != "context_proposal"
            or p_item["status"] != "proposed"
            or p_item["origin"] != "agent_proposal"
            or pid in book.review
        ):
            continue
        p_card = book.cards.get(pid)
        if not isinstance(p_card, Mapping):
            continue
        existing_change = p_card.get("change")
        if not isinstance(existing_change, Mapping):
            continue
        if (
            existing_change == card_change
            and p_item.get("evidenceFingerprint") == evidence_fp
            and p_item.get("baseRevision") == base_revision
        ):
            return pid
        if (
            p_item.get("evidenceFingerprint") == evidence_fp
            and p_item.get("baseRevision") == base_revision
            and _proposal_dedup_key(existing_change) == cand_key
        ):
            ex_body_hash = _proposal_body_hash(existing_change)
            if (cand_body_hash is not None and ex_body_hash == cand_body_hash) or allow_semantic_update:
                if semantic_hit is None:
                    semantic_hit = pid
    return semantic_hit


def _resolve_target_evidence(
    target: Mapping[str, Any],
    scope_resolver: ScopeResolver | None,
) -> Mapping[str, Any]:
    if scope_resolver is not None:
        try:
            resolved = scope_resolver(target)
        except ValueError as exc:
            raise ValueError("invalid_scope") from exc
        if isinstance(resolved, Mapping):
            return {
                "target": resolved.get("target", dict(target)),
                "scopeFingerprint": resolved.get("scopeFingerprint"),
                "revisions": resolved.get("revisions"),
            }
        raise ValueError("invalid_scope")
    if target.get("kind") == "vault":
        return {
            "target": {"kind": "vault"},
            "scopeFingerprint": context_digest(["context-scope-v1", [{"kind": "vault"}]]),
            "revisions": [{"target": {"kind": "vault"}, "revision": None}],
        }
    return {"target": dict(target), "scopeFingerprint": None, "revisions": None}


def lookup_reference(
    book: ContextBook,
    lookup: Any,
    *,
    audience: Any = "owner",
    without_personalization: Any = False,
) -> dict[str, Any]:
    """Resolve a context_skill/context_binding ID or exact normalized skill title without returning bodies."""
    if not _check_channel_access(audience, without_personalization):
        return {"status": "disabled"}
    if book.fatal:
        raise ValueError("damaged")
    if not book.control["enabled"] or not book.control["proposals"]:
        return {"status": "disabled"}
    if not isinstance(lookup, Mapping):
        raise ValueError("invalid_fields")
    keys = set(lookup.keys())
    if keys == {"kind", "id"}:
        kind = lookup["kind"]
        if kind not in ("context_skill", "context_binding"):
            raise ValueError("invalid_fields")
        rec_id = validate_uuidv4(lookup["id"])
        item = book.items.get(rec_id)
        if item is None or item["kind"] != kind:
            return {"status": "missing"}
        st = book.status(item)
        if st == "revoked":
            return {"status": "missing"}
        if st == "needs_review":
            return {"status": "needs_review", "kind": kind, "id": rec_id}
        return {
            "status": "reference",
            "kind": kind,
            "id": rec_id,
            "recordStatus": st,
            "revision": book.revisions[rec_id],
            "version": item["version"],
        }
    if keys == {"kind", "title"}:
        if lookup["kind"] != "context_skill":
            raise ValueError("invalid_fields")
        raw_title = lookup["title"]
        if not isinstance(raw_title, str):
            raise ValueError("invalid_fields")
        title = validate_title(raw_title.strip())
        norm_q = normalize_group_key(title)
        matches: list[dict[str, Any]] = []
        for rec_id, item in book.items.items():
            if item["kind"] != "context_skill" or book.status(item) != "active":
                continue
            card = book.cards.get(rec_id)
            if card is not None and normalize_group_key(str(card["title"])) == norm_q:
                matches.append(item)
        if not matches:
            return {"status": "missing"}
        if len(matches) > 1:
            return {"status": "ambiguous"}
        only = matches[0]
        return {
            "status": "reference",
            "kind": "context_skill",
            "id": only["id"],
            "recordStatus": "active",
            "revision": book.revisions[only["id"]],
            "version": only["version"],
        }
    raise ValueError("invalid_fields")


def _collect_proposal_evidence(
    book: ContextBook,
    norm_change: Mapping[str, Any],
    *,
    scope_resolver: ScopeResolver | None = None,
    check_record_revisions: bool = True,
) -> tuple[str, int, str | None]:
    action = norm_change["action"]
    affected_sources: list[list[str]] = []
    affected_bindings: list[list[str]] = []
    resolved_targets: list[Mapping[str, Any]] = []
    base_revision: str | None = None

    if action == "save_skill":
        sk = norm_change["skill"]
        if "id" in sk:
            sid = sk["id"]
            s_item = book.items.get(sid)
            if s_item is None or s_item["kind"] != "context_skill":
                raise ValueError("missing")
            st = book.status(s_item)
            if st == "needs_review":
                raise ValueError("needs_review")
            if st == "revoked":
                raise ValueError("invalid_transition")
            if check_record_revisions and "revision" in sk and sk["revision"] != book.revisions[sid]:
                raise ValueError("stale_revision")
            base_revision = book.revisions[sid]
            affected_sources.append([sid, base_revision])
            for bid in sorted(book.items):
                b_item = book.items[bid]
                if b_item["kind"] != "context_binding" or b_item["status"] == "revoked":
                    continue
                b_card = book.cards.get(bid)
                if b_card and b_card.get("skillId") == sid:
                    affected_bindings.append([bid, book.revisions[bid]])
                    resolved_targets.append(_resolve_target_evidence(b_card["target"], scope_resolver))
    elif action == "save_binding":
        bd = norm_change["binding"]
        sid = bd["skillId"]
        s_item = book.items.get(sid)
        if s_item is None or s_item["kind"] != "context_skill":
            raise ValueError("missing")
        s_st = book.status(s_item)
        if s_st == "needs_review":
            raise ValueError("needs_review")
        if s_st == "revoked":
            raise ValueError("invalid_transition")
        affected_sources.append([sid, book.revisions[sid]])
        if "id" in bd:
            bid = bd["id"]
            existing_b = book.items.get(bid)
            if existing_b is None or existing_b["kind"] != "context_binding":
                raise ValueError("missing")
            b_st = book.status(existing_b)
            if b_st == "needs_review":
                raise ValueError("needs_review")
            if b_st == "revoked":
                raise ValueError("invalid_transition")
            if check_record_revisions and "revision" in bd and bd["revision"] != book.revisions[bid]:
                raise ValueError("stale_revision")
            base_revision = book.revisions[bid]
            affected_bindings.append([bid, base_revision])
        resolved_targets.append(_resolve_target_evidence(bd["target"], scope_resolver))
    else:
        resolved_targets.append(_resolve_target_evidence(norm_change["binding"]["target"], scope_resolver))

    evidence_fp = proposal_evidence_fingerprint(affected_sources, affected_bindings, resolved_targets)
    return evidence_fp, len(affected_bindings), base_revision


def compute_proposal_evidence_fingerprint(
    book: ContextBook,
    change: Mapping[str, Any],
    *,
    scope_resolver: ScopeResolver | None = None,
) -> str:
    """Recompute proposal evidenceFingerprint for a stored proposal change against current book/scopes."""
    norm_change = validate_proposal_change(
        change, allow_existing_id=True, require_record_revision=False, now=book.now, require_future=False,
    )
    evidence_fp, _, _ = _collect_proposal_evidence(
        book, norm_change, scope_resolver=scope_resolver, check_record_revisions=False,
    )
    return evidence_fp


def _compute_preview(
    book: ContextBook,
    change: Mapping[str, Any],
    *,
    scope_resolver: ScopeResolver | None = None,
) -> tuple[dict[str, Any], str, str | None]:
    norm_change = validate_proposal_change(
        change, allow_existing_id=True, require_record_revision=True, now=book.now, require_future=True,
    )
    evidence_fp, affected_count, base_revision = _collect_proposal_evidence(
        book, norm_change, scope_resolver=scope_resolver, check_record_revisions=True,
    )
    preview_rev = proposal_preview_revision(book.revision(), norm_change, evidence_fp)
    response = {
        "status": "preview",
        "change": norm_change,
        "revision": preview_rev,
        "affectedBindings": affected_count,
    }
    return response, evidence_fp, base_revision


def preview_proposal(
    book: ContextBook,
    *,
    change: Mapping[str, Any],
    audience: Any = "owner",
    without_personalization: Any = False,
    scope_resolver: ScopeResolver | None = None,
) -> dict[str, Any]:
    """Preview an agent proposal without creating any files or receipts."""
    if not _check_channel_access(audience, without_personalization):
        return {"status": "disabled"}
    if book.fatal:
        raise ValueError("damaged")
    if not book.control["enabled"] or not book.control["proposals"]:
        return {"status": "disabled"}
    response, _, _ = _compute_preview(book, change, scope_resolver=scope_resolver)
    return response


def _prune_expired_receipts_and_gone(book: ContextBook) -> None:
    receipts = book.control["receipts"]
    for req_id in list(receipts):
        row = receipts[req_id]
        if row.get("status") in ("accepted", "rejected") and not _is_fresh_retention(book, row["createdAt"]):
            del receipts[req_id]
    book.control["gone"] = {
        req_id: at for req_id, at in book.control["gone"].items() if _is_fresh_retention(book, at)
    }


def extract_proposal_referenced_ids(change: Mapping[str, Any]) -> list[str]:
    """Return sorted context record IDs referenced by a proposal change payload."""
    refs: set[str] = set()
    sk = change.get("skill")
    if isinstance(sk, Mapping) and isinstance(sk.get("id"), str):
        refs.add(sk["id"])
    bd = change.get("binding")
    if isinstance(bd, Mapping):
        if isinstance(bd.get("id"), str):
            refs.add(bd["id"])
        if isinstance(bd.get("skillId"), str):
            refs.add(bd["skillId"])
    return sorted(refs)


def propose_change(
    book: ContextBook,
    *,
    change: Mapping[str, Any],
    revision: Any,
    request_id: Any,
    audience: Any = "owner",
    without_personalization: Any = False,
    scope_resolver: ScopeResolver | None = None,
    channel: str = "cli",
    gate_report: Mapping[str, Any] | None = None,
    escalation_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Submit an agent proposal idempotently into Settings/Workflows/Context/Proposals."""
    if not _check_channel_access(audience, without_personalization):
        return {"status": "disabled"}
    if channel not in PROPOSAL_CHANNELS:
        raise ValueError("invalid_fields")
    persisted_channel = "cli" if channel == "mcp" else channel
    req_id = validate_uuidv4(request_id)
    rev = validate_hex64(revision)
    if book.fatal:
        raise ValueError("damaged")
    if not book.control["enabled"] or not book.control["proposals"]:
        return {"status": "disabled"}

    norm_change = validate_proposal_change(
        change, allow_existing_id=True, require_record_revision=True, now=book.now, require_future=False,
    )
    input_fp = context_digest({"audience": audience, "change": norm_change, "revision": rev})

    gone_at = book.control["gone"].get(req_id)
    if gone_at is not None and _is_fresh_retention(book, gone_at):
        return {"status": "gone"}
    existing_receipt = book.control["receipts"].get(req_id)
    if existing_receipt is not None:
        if existing_receipt["fingerprint"] != input_fp:
            raise ValueError("conflict")
        return {
            "status": "proposed",
            "proposalId": existing_receipt["id"],
            "requestId": req_id,
            "revision": existing_receipt["revision"],
        }

    preview_res, evidence_fp, base_revision = _compute_preview(book, norm_change, scope_resolver=scope_resolver)
    if rev != preview_res["revision"]:
        raise ValueError("stale_revision")

    _prune_expired_receipts_and_gone(book)
    if len(book.control["receipts"]) >= MAX_RECEIPTS:
        raise ValueError("queue_full")

    matching_id = find_matching_open_proposal(
        book, norm_change, evidence_fp, base_revision, allow_semantic_update=(gate_report is not None),
    )
    card_change = _card_change_without_eval(norm_change)
    eval_spec = norm_change.get("evalSpec")
    deduplicated = matching_id is not None

    if matching_id is not None:
        pid = matching_id
        p_item = book.items[pid]
        p_card = book.cards.get(pid)
        card_changed = not isinstance(p_card, Mapping) or p_card.get("change") != card_change
        meta_changed = (
            (eval_spec is not None and p_item.get("evalSpec") != eval_spec)
            or (gate_report is not None and p_item.get("gateReport") != dict(gate_report))
            or (escalation_reasons is not None and p_item.get("escalationReasons") != list(escalation_reasons))
        )
        if card_changed or meta_changed:
            updated_card = {"type": "context_proposal", "schema_version": CONTEXT_SCHEMA_VERSION, "id": pid, "change": card_change}
            md_bytes = serialize_context_card(updated_card)
            p_item["digest"] = context_digest(md_bytes)
            p_item["evidenceFingerprint"] = evidence_fp
            p_item["referencedIds"] = extract_proposal_referenced_ids(card_change)
            if base_revision is not None:
                p_item["baseRevision"] = base_revision
            else:
                p_item.pop("baseRevision", None)
            if eval_spec is not None:
                p_item["evalSpec"] = eval_spec
            if gate_report is not None:
                p_item["gateReport"] = dict(gate_report)
            if escalation_reasons is not None:
                p_item["escalationReasons"] = list(escalation_reasons)
            p_item["events"].append({"action": "propose_update", "at": book.now, "channel": persisted_channel})
            state_bytes = serialize_context_json(p_item)
            book.changes[proposal_path(book.root, pid)] = md_bytes
            book.changes[state_path(book.root, pid)] = state_bytes
            book.cards[pid] = updated_card
            book.control["members"][pid] = context_digest(state_bytes)
            book.revisions[pid] = book.compute_record_revision(pid, p_item, md_bytes=md_bytes, state_bytes=state_bytes)
        else:
            ctrl_path = storage.inside_vault(book.root, CONTEXT_CONTROL_PATH)
            book.changes.setdefault(ctrl_path, b"")
    else:
        if count_open_proposals(book) >= MAX_OPEN_PROPOSALS:
            raise ValueError("queue_full")
        pid = str(uuid.uuid4())
        card = {"type": "context_proposal", "schema_version": CONTEXT_SCHEMA_VERSION, "id": pid, "change": card_change}
        md_bytes = serialize_context_card(card)
        item: dict[str, Any] = {
            "schema_version": CONTEXT_SCHEMA_VERSION,
            "kind": "context_proposal",
            "id": pid,
            "status": "proposed",
            "createdAt": book.now,
            "origin": "agent_proposal",
            "digest": context_digest(md_bytes),
            "events": [{"action": "propose", "at": book.now, "channel": persisted_channel}],
            "evidenceFingerprint": evidence_fp,
            "referencedIds": extract_proposal_referenced_ids(card_change),
            "requestId": req_id,
        }
        if base_revision is not None:
            item["baseRevision"] = base_revision
        if eval_spec is not None:
            item["evalSpec"] = eval_spec
        if gate_report is not None:
            item["gateReport"] = dict(gate_report)
        if escalation_reasons is not None:
            item["escalationReasons"] = list(escalation_reasons)
        state_bytes = serialize_context_json(item)
        book.changes[proposal_path(book.root, pid)] = md_bytes
        book.changes[state_path(book.root, pid)] = state_bytes
        book.cards[pid] = card
        book.items[pid] = item
        book.control["members"][pid] = context_digest(state_bytes)
        book.revisions[pid] = book.compute_record_revision(pid, item, md_bytes=md_bytes, state_bytes=state_bytes)

    book.control["receipts"][req_id] = {
        "id": pid,
        "revision": book.revisions[pid],
        "fingerprint": input_fp,
        "createdAt": book.now,
        "status": "proposed",
    }
    out: dict[str, Any] = {
        "status": "proposed",
        "proposalId": pid,
        "requestId": req_id,
        "revision": book.revisions[pid],
    }
    if deduplicated:
        out["deduplicated"] = True
    return out


def read_receipt(
    book: ContextBook,
    *,
    request_id: Any,
    audience: Any = "owner",
    without_personalization: Any = False,
) -> dict[str, Any]:
    """Read receipt status ('proposed' | 'missing' | 'gone' | 'disabled')."""
    if not _check_channel_access(audience, without_personalization):
        return {"status": "disabled"}
    req_id = validate_uuidv4(request_id)
    if book.fatal:
        raise ValueError("damaged")
    if not book.control["enabled"] or not book.control["proposals"]:
        return {"status": "disabled"}
    gone_at = book.control["gone"].get(req_id)
    if gone_at is not None and _is_fresh_retention(book, gone_at):
        return {"status": "gone"}
    row = book.control["receipts"].get(req_id)
    if row is not None:
        return {
            "status": "proposed",
            "proposalId": row["id"],
            "requestId": req_id,
            "revision": row["revision"],
        }
    return {"status": "missing"}
