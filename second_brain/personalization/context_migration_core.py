"""Pure skill-migration draft validation and staging helpers on ContextBook."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .context_gate import check_gate_thresholds, enrich_gate_report_with_lint, validate_gate_report
from .context_lint import count_skill_tokens, lint_context_change, scan_security_flags
from .context_model import (
    V2_MAX_CONDITION_LEN,
    V2_MAX_WHEN_NOT_LEN,
    context_digest,
    validate_binding_fields,
    validate_eval_spec,
    validate_hex64,
    validate_proposal_change,
    validate_skill_fields,
    validate_uuidv4,
)
from .context_proposals import ScopeResolver
from .context_repo import ContextBook
from .context_stage import approved_snapshot_card
from .primitives import CONTROL_CHARS_RE, check_personalization_access, need, pick_alias_key

MIGRATION_ACTIONS: tuple[str, ...] = ("migrate_skill", "split_skill", "migrate_proposal", "disable_redundant")
DISABLE_REASON_CODES: tuple[str, ...] = ("zero_net_lift", "dead_skill", "duplicate", "redundant", "superseded", "other")
PROPOSAL_DECISIONS: tuple[str, ...] = ("accept", "update_proposal", "reject")
PROPOSAL_REJECT_REASONS: tuple[str, ...] = ("zero_net_lift", "duplicate", "redundant", "failed_gate", "other")
MAX_MIGRATION_OPS = 100
MAX_RATIONALE_LEN = 500
MAX_SPLIT_REPLACEMENTS = 8


def _validate_rationale(raw: Any) -> str:
    if not isinstance(raw, str) or "\ufeff" in raw or "\r" in raw:
        raise ValueError("invalid_fields")
    cleaned = raw.strip()
    if not (1 <= len(cleaned) <= MAX_RATIONALE_LEN):
        raise ValueError("invalid_fields")
    if any(CONTROL_CHARS_RE.search(line) is not None for line in cleaned.split("\n")):
        raise ValueError("invalid_fields")
    if scan_security_flags({"rationale": cleaned}):
        raise ValueError("security_verdict_failed")
    return cleaned


def _validate_op_key(raw: Any, default: str) -> str:
    if raw is None:
        return default
    if not isinstance(raw, str) or not (1 <= len(raw.strip()) <= 128) or CONTROL_CHARS_RE.search(raw) is not None:
        raise ValueError("invalid_fields")
    return raw.strip()


def parse_migration_stage_payload(payload: Any) -> tuple[bool, str, list[Any]]:
    """Validate personalization context migration-stage stdin JSON envelope."""
    allowed_keys = {"audience", "requestId", "request_id", "operations", "withoutPersonalization"}
    need(isinstance(payload, Mapping) and not (set(payload.keys()) - allowed_keys))
    if not check_personalization_access(payload.get("audience"), payload.get("withoutPersonalization", False)):
        return False, "", []
    req_id = validate_uuidv4(pick_alias_key(payload, "requestId", "request_id"))
    raw_ops = payload.get("operations")
    need(isinstance(raw_ops, list) and bool(raw_ops))
    if len(raw_ops) > MAX_MIGRATION_OPS:
        raise ValueError("draft_size_limit_exceeded")
    return True, req_id, raw_ops


def _skill_primary_binding(book: ContextBook, skill_id: str) -> dict[str, Any] | None:
    for bid in sorted(book.items):
        b_item = book.items[bid]
        if b_item.get("kind") != "context_binding" or b_item.get("status") == "revoked":
            continue
        b_card = approved_snapshot_card(book, b_item) or book.cards.get(bid)
        if isinstance(b_card, Mapping) and b_card.get("skillId") == skill_id:
            return dict(b_card)
    return None


def resolve_migration_scope_fp(target: Mapping[str, Any], scope_resolver: ScopeResolver | None) -> str:
    """Resolve canonical 64-hex scopeFingerprint for a binding target during skill migration."""
    if scope_resolver is not None:
        res = scope_resolver(target)
        if isinstance(res, Mapping) and isinstance(res.get("scopeFingerprint"), str):
            return str(res["scopeFingerprint"])
        raise ValueError("invalid_scope")
    if target.get("kind") == "vault":
        return context_digest(["context-scope-v1", [{"kind": "vault"}]])
    raise ValueError("invalid_scope")


def _validate_binding_update(
    raw_upd: Any,
    book: ContextBook,
    skill_id: str,
    scope_resolver: ScopeResolver | None,
) -> dict[str, Any]:
    need(isinstance(raw_upd, Mapping))
    req = {"bindingId", "bindingRevision"}
    opt = {"target", "coverage", "operations", "purpose", "match", "condition", "whenNot", "when_not", "group", "order", "validUntil"}
    keys = set(raw_upd.keys())
    need(not (req - keys) and not (keys - (req | opt)))
    bid = validate_uuidv4(raw_upd["bindingId"])
    brev = validate_hex64(raw_upd["bindingRevision"])
    b_item = book.items.get(bid)
    need(b_item is not None and b_item.get("kind") == "context_binding", "missing")
    assert b_item is not None
    need(book.status(b_item) not in ("revoked", "needs_review"), "invalid_transition")
    need(book.revisions.get(bid) == brev, "stale_revision")
    b_card = approved_snapshot_card(book, b_item) or book.cards.get(bid)
    need(isinstance(b_card, Mapping) and b_card.get("skillId") == skill_id, "invalid_fields")
    assert isinstance(b_card, Mapping)

    merged: dict[str, Any] = {
        k: b_card[k]
        for k in ("skillId", "target", "coverage", "operations", "purpose", "match", "condition", "whenNot", "group", "order", "validUntil")
        if k in b_card
    }
    for k in ("target", "coverage", "operations", "purpose", "match", "condition", "group", "order", "validUntil"):
        if k in raw_upd:
            if raw_upd[k] is None:
                merged.pop(k, None)
            else:
                merged[k] = raw_upd[k]
    if "whenNot" in raw_upd or "when_not" in raw_upd:
        wn = raw_upd.get("whenNot") if raw_upd.get("whenNot") is not None else raw_upd.get("when_not")
        if wn is None:
            merged.pop("whenNot", None)
        else:
            merged["whenNot"] = wn
    if merged.get("match") == "always":
        merged.pop("condition", None)
        merged.pop("whenNot", None)
    norm = validate_binding_fields(merged, require_skill_id=True, allow_id=False, now=book.now, require_future=True)
    if norm["match"] == "when":
        if len(str(norm.get("condition") or "")) > V2_MAX_CONDITION_LEN:
            raise ValueError("layer0_failed")
        wn_val = norm.get("whenNot")
        if not isinstance(wn_val, str) or not wn_val.strip() or len(wn_val) > V2_MAX_WHEN_NOT_LEN:
            raise ValueError("layer0_failed")
    sec_in: dict[str, str] = {}
    if isinstance(norm.get("condition"), str):
        sec_in["binding.condition"] = norm["condition"]
    if isinstance(norm.get("whenNot"), str):
        sec_in["binding.whenNot"] = norm["whenNot"]
    if scan_security_flags(sec_in):
        raise ValueError("layer0_failed")
    resolve_migration_scope_fp(norm["target"], scope_resolver)
    return {"bindingId": bid, "bindingRevision": brev, "binding": norm}


def _lint_and_gate_check(
    book: ContextBook,
    change: Mapping[str, Any],
    raw_gate: Any,
    *,
    require_ab: bool,
    target_chains: Mapping[tuple[Any, ...], Sequence[Mapping[str, Any]]] | None,
    exclude_skill_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    lint_res = lint_context_change(book, change, target_chains=target_chains, exclude_skill_id=exclude_skill_id)
    if lint_res["status"] != "pass":
        raise ValueError("layer0_failed")
    gate = validate_gate_report(raw_gate, require_ab=require_ab)
    err_code, _ = check_gate_thresholds(gate, expected_body_hash=lint_res["bodyHash"], require_ab=require_ab)
    if err_code is not None:
        raise ValueError(err_code)
    return lint_res, enrich_gate_report_with_lint(gate, lint_res)


def _validate_migrate_skill_op(
    raw: Mapping[str, Any],
    book: ContextBook,
    *,
    target_chains: Mapping[tuple[Any, ...], Sequence[Mapping[str, Any]]] | None,
    scope_resolver: ScopeResolver | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    req = {"action", "skillId", "skillRevision", "skill", "evalSpec", "gateReport", "rationale"}
    need(not (req - set(raw.keys())) and not (set(raw.keys()) - (req | {"bindingsUpdates", "opKey"})))
    sid = validate_uuidv4(raw["skillId"])
    srev = validate_hex64(raw["skillRevision"])
    s_item = book.items.get(sid)
    need(s_item is not None and s_item.get("kind") == "context_skill", "missing")
    assert s_item is not None
    need(book.status(s_item) not in ("revoked", "needs_review"), "invalid_transition")
    need(book.revisions.get(sid) == srev, "stale_revision")
    s_card = approved_snapshot_card(book, s_item) or book.cards.get(sid)
    need(isinstance(s_card, Mapping), "damaged")
    assert isinstance(s_card, Mapping)

    norm_skill = validate_skill_fields(raw["skill"], allow_id=False, allow_revision=False)
    eval_spec = validate_eval_spec(raw["evalSpec"], require_ab=True)
    change = {"action": "save_skill", "skill": {**norm_skill, "id": sid, "revision": srev}, "evalSpec": eval_spec}
    lint_res, gate = _lint_and_gate_check(book, change, raw["gateReport"], require_ab=True, target_chains=target_chains)

    raw_b_upds = raw.get("bindingsUpdates") or []
    need(isinstance(raw_b_upds, list) and len(raw_b_upds) <= 20)
    b_updates: list[dict[str, Any]] = []
    seen_bids: set[str] = set()
    for bu in raw_b_upds:
        norm_bu = _validate_binding_update(bu, book, sid, scope_resolver)
        need(norm_bu["bindingId"] not in seen_bids, "duplicate_target")
        seen_bids.add(norm_bu["bindingId"])
        b_updates.append(norm_bu)

    primary_b = b_updates[0]["binding"] if b_updates else _skill_primary_binding(book, sid)
    before_body = str(s_card.get("body") or "")
    op = {
        "opKey": _validate_op_key(raw.get("opKey"), f"skill:{sid}"),
        "action": "migrate_skill",
        "skillId": sid,
        "skillRevision": srev,
        "skill": norm_skill,
        "evalSpec": eval_spec,
        "gateReport": gate,
        "bindingsUpdates": b_updates,
        "rationale": _validate_rationale(raw["rationale"]),
        "originalTitle": str(s_card.get("title") or ""),
        "beforeBody": before_body,
        "beforeTokens": count_skill_tokens(before_body),
        "afterTokens": int(lint_res["metrics"]["bodyTokens"]),
        "target": dict(primary_b["target"]) if isinstance(primary_b, Mapping) and isinstance(primary_b.get("target"), Mapping) else None,
        "when": primary_b.get("condition") if isinstance(primary_b, Mapping) else None,
        "whenNot": primary_b.get("whenNot") if isinstance(primary_b, Mapping) else None,
        "warnings": list(lint_res.get("warnings") or ()),
    }
    return op, list(lint_res.get("warnings") or ())


def _validate_split_skill_op(
    raw: Mapping[str, Any],
    book: ContextBook,
    *,
    target_chains: Mapping[tuple[Any, ...], Sequence[Mapping[str, Any]]] | None,
    scope_resolver: ScopeResolver | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    req = {"action", "sourceSkillId", "sourceSkillRevision", "replacements", "rationale"}
    need(not (req - set(raw.keys())) and not (set(raw.keys()) - (req | {"sourceAction", "opKey"})))
    sid = validate_uuidv4(raw["sourceSkillId"])
    srev = validate_hex64(raw["sourceSkillRevision"])
    source_action = str(raw.get("sourceAction") or "revoke")
    need(source_action in ("revoke", "pause"))
    s_item = book.items.get(sid)
    need(s_item is not None and s_item.get("kind") == "context_skill", "missing")
    assert s_item is not None
    need(book.status(s_item) not in ("revoked", "needs_review"), "invalid_transition")
    need(book.revisions.get(sid) == srev, "stale_revision")
    s_card = approved_snapshot_card(book, s_item) or book.cards.get(sid)
    need(isinstance(s_card, Mapping), "damaged")
    assert isinstance(s_card, Mapping)

    raw_reps = raw["replacements"]
    need(isinstance(raw_reps, list) and 2 <= len(raw_reps) <= MAX_SPLIT_REPLACEMENTS)
    reps: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    after_tokens = 0
    for rep in raw_reps:
        need(isinstance(rep, Mapping) and set(rep.keys()) == {"skill", "binding", "evalSpec", "gateReport"})
        pair_change = validate_proposal_change(
            {"action": "save_pair", "skill": rep["skill"], "binding": rep["binding"], "evalSpec": rep["evalSpec"]},
            allow_existing_id=False, require_record_revision=False, now=book.now, require_future=True,
        )
        resolve_migration_scope_fp(pair_change["binding"]["target"], scope_resolver)
        lint_res, gate = _lint_and_gate_check(
            book, pair_change, rep["gateReport"], require_ab=True, target_chains=target_chains, exclude_skill_id=sid,
        )
        toks = int(lint_res["metrics"]["bodyTokens"])
        after_tokens += toks
        warnings.extend(lint_res.get("warnings") or ())
        reps.append({
            "skill": pair_change["skill"],
            "binding": pair_change["binding"],
            "evalSpec": pair_change["evalSpec"],
            "gateReport": gate,
            "bodyTokens": toks,
        })
    before_body = str(s_card.get("body") or "")
    op = {
        "opKey": _validate_op_key(raw.get("opKey"), f"split:{sid}"),
        "action": "split_skill",
        "sourceSkillId": sid,
        "sourceSkillRevision": srev,
        "sourceAction": source_action,
        "replacements": reps,
        "rationale": _validate_rationale(raw["rationale"]),
        "originalTitle": str(s_card.get("title") or ""),
        "beforeBody": before_body,
        "beforeTokens": count_skill_tokens(before_body),
        "afterTokens": after_tokens,
        "target": dict(reps[0]["binding"]["target"]),
        "warnings": warnings,
    }
    return op, warnings


def _validate_migrate_proposal_op(
    raw: Mapping[str, Any],
    book: ContextBook,
    *,
    target_chains: Mapping[tuple[Any, ...], Sequence[Mapping[str, Any]]] | None,
    scope_resolver: ScopeResolver | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    req = {"action", "proposalId", "proposalRevision", "decision", "rationale"}
    opt = {"change", "gateReport", "reasonCode", "opKey"}
    need(not (req - set(raw.keys())) and not (set(raw.keys()) - (req | opt)))
    pid = validate_uuidv4(raw["proposalId"])
    prev = validate_hex64(raw["proposalRevision"])
    decision = raw["decision"]
    need(isinstance(decision, str) and decision in PROPOSAL_DECISIONS)
    p_item = book.items.get(pid)
    need(p_item is not None and p_item.get("kind") == "context_proposal", "missing")
    assert p_item is not None
    need(book.status(p_item) == "proposed", "invalid_transition")
    need(book.revisions.get(pid) == prev, "stale_revision")
    p_card = book.cards.get(pid)
    need(isinstance(p_card, Mapping) and isinstance(p_card.get("change"), Mapping), "damaged")
    assert isinstance(p_card, Mapping)
    orig_change = p_card["change"]
    orig_sk = orig_change.get("skill") if isinstance(orig_change.get("skill"), Mapping) else {}
    orig_bd = orig_change.get("binding") if isinstance(orig_change.get("binding"), Mapping) else {}
    before_body = str(orig_sk.get("body") or "")
    orig_title = str(orig_sk.get("title") or "")
    if not orig_title and isinstance(orig_bd.get("skillId"), str):
        ref_sk = book.items.get(orig_bd["skillId"])
        ref_card = (approved_snapshot_card(book, ref_sk) or book.cards.get(orig_bd["skillId"])) if ref_sk else None
        orig_title = str(ref_card.get("title") or "") if isinstance(ref_card, Mapping) else ""

    warnings: list[dict[str, Any]] = []
    norm_change: dict[str, Any] | None = None
    gate: dict[str, Any] | None = None
    reason_code: str | None = None
    after_tokens = 0
    if decision == "reject":
        rc = raw.get("reasonCode", "other")
        need(isinstance(rc, str) and rc in PROPOSAL_REJECT_REASONS)
        reason_code = rc
        if raw.get("gateReport") is not None:
            gate = validate_gate_report(raw["gateReport"], require_ab=False)
    else:
        need("change" in raw and "gateReport" in raw)
        norm_change = validate_proposal_change(
            raw["change"], allow_existing_id=True, require_record_revision=False, now=book.now, require_future=True,
        )
        if norm_change["action"] in ("save_pair", "save_binding"):
            resolve_migration_scope_fp(norm_change["binding"]["target"], scope_resolver)
        require_ab = norm_change["action"] in ("save_pair", "save_skill")
        lint_res, gate = _lint_and_gate_check(book, norm_change, raw["gateReport"], require_ab=require_ab, target_chains=target_chains)
        after_tokens = int(lint_res["metrics"]["bodyTokens"])
        warnings.extend(lint_res.get("warnings") or ())

    eff_bd = (norm_change.get("binding") if isinstance(norm_change, Mapping) else None) or orig_bd
    eff_sk = (norm_change.get("skill") if isinstance(norm_change, Mapping) else None) or orig_sk
    op: dict[str, Any] = {
        "opKey": _validate_op_key(raw.get("opKey"), f"proposal:{pid}"),
        "action": "migrate_proposal",
        "proposalId": pid,
        "proposalRevision": prev,
        "decision": decision,
        "reasonCode": reason_code,
        "change": norm_change,
        "gateReport": gate,
        "rationale": _validate_rationale(raw["rationale"]),
        "originalTitle": orig_title,
        "title": str(eff_sk.get("title") or orig_title),
        "beforeBody": before_body,
        "afterBody": str(eff_sk.get("body") or "") if decision != "reject" else "",
        "beforeTokens": count_skill_tokens(before_body),
        "afterTokens": after_tokens,
        "target": dict(eff_bd["target"]) if isinstance(eff_bd, Mapping) and isinstance(eff_bd.get("target"), Mapping) else None,
        "when": eff_bd.get("condition") if isinstance(eff_bd, Mapping) else None,
        "whenNot": eff_bd.get("whenNot") if isinstance(eff_bd, Mapping) else None,
        "warnings": warnings,
    }
    return op, warnings


def _validate_disable_redundant_op(raw: Mapping[str, Any], book: ContextBook) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    req = {"action", "skillId", "skillRevision", "reasonCode", "rationale"}
    need(not (req - set(raw.keys())) and not (set(raw.keys()) - (req | {"mode", "gateReport", "opKey"})))
    sid = validate_uuidv4(raw["skillId"])
    srev = validate_hex64(raw["skillRevision"])
    rc = raw["reasonCode"]
    need(isinstance(rc, str) and rc in DISABLE_REASON_CODES)
    mode = str(raw.get("mode") or "pause")
    need(mode in ("pause", "revoke"))
    s_item = book.items.get(sid)
    need(s_item is not None and s_item.get("kind") == "context_skill", "missing")
    assert s_item is not None
    eff_st = book.status(s_item)
    need((eff_st == "active") if mode == "pause" else (eff_st in ("active", "paused")), "invalid_transition")
    need(book.revisions.get(sid) == srev, "stale_revision")
    s_card = approved_snapshot_card(book, s_item) or book.cards.get(sid)
    need(isinstance(s_card, Mapping), "damaged")
    assert isinstance(s_card, Mapping)
    gate = validate_gate_report(raw["gateReport"], require_ab=False) if raw.get("gateReport") is not None else None
    primary_b = _skill_primary_binding(book, sid)
    before_body = str(s_card.get("body") or "")
    op = {
        "opKey": _validate_op_key(raw.get("opKey"), f"disable:{sid}"),
        "action": "disable_redundant",
        "skillId": sid,
        "skillRevision": srev,
        "reasonCode": rc,
        "mode": mode,
        "gateReport": gate,
        "rationale": _validate_rationale(raw["rationale"]),
        "originalTitle": str(s_card.get("title") or ""),
        "beforeBody": before_body,
        "beforeTokens": count_skill_tokens(before_body),
        "afterTokens": 0,
        "target": dict(primary_b["target"]) if isinstance(primary_b, Mapping) and isinstance(primary_b.get("target"), Mapping) else None,
        "when": primary_b.get("condition") if isinstance(primary_b, Mapping) else None,
        "whenNot": primary_b.get("whenNot") if isinstance(primary_b, Mapping) else None,
        "warnings": [],
    }
    return op, []


def validate_migration_op(
    raw: Any,
    book: ContextBook,
    *,
    target_chains: Mapping[tuple[Any, ...], Sequence[Mapping[str, Any]]] | None = None,
    scope_resolver: ScopeResolver | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validate one skill-migration operation against live ContextBook and Layer 0/3 checks."""
    need(isinstance(raw, Mapping) and raw.get("action") in MIGRATION_ACTIONS)
    action = str(raw["action"])
    if action == "migrate_skill":
        return _validate_migrate_skill_op(raw, book, target_chains=target_chains, scope_resolver=scope_resolver)
    if action == "split_skill":
        return _validate_split_skill_op(raw, book, target_chains=target_chains, scope_resolver=scope_resolver)
    if action == "migrate_proposal":
        return _validate_migrate_proposal_op(raw, book, target_chains=target_chains, scope_resolver=scope_resolver)
    return _validate_disable_redundant_op(raw, book)


def op_target_ids(op: Mapping[str, Any]) -> list[str]:
    """Return all primary record IDs targeted by a migration operation for dedup and guards."""
    action = str(op["action"])
    if action == "migrate_skill":
        ids = [str(op["skillId"])]
        ids.extend(str(bu["bindingId"]) for bu in (op.get("bindingsUpdates") or ()))
        return ids
    if action == "split_skill":
        return [str(op["sourceSkillId"])]
    if action == "migrate_proposal":
        return [str(op["proposalId"])]
    return [str(op["skillId"])]


def count_migration_by_action(ops: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Return {migrate_skill, split_skill, migrate_proposal, disable_redundant} counts."""
    counts = {act: 0 for act in MIGRATION_ACTIONS}
    for op in ops:
        act = str(op.get("action") or "")
        if act in counts:
            counts[act] += 1
    return counts


def select_migration_ops(
    all_ops: Sequence[Mapping[str, Any]],
    selected_ids: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """Validate selective commit selectedIds (by opKey) against staged skill-migration ops."""
    by_key = {str(op["opKey"]): dict(op) for op in all_ops}
    if selected_ids is None:
        return [dict(op) for op in all_ops]
    need(isinstance(selected_ids, (list, tuple)) and bool(selected_ids))
    seen: set[str] = set()
    chosen: list[dict[str, Any]] = []
    for raw_key in selected_ids:
        need(isinstance(raw_key, str) and raw_key in by_key and raw_key not in seen)
        seen.add(raw_key)
        chosen.append(by_key[raw_key])
    return chosen
