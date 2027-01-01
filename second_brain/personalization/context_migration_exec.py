"""In-memory execution and live diff evaluation for skill-migration drafts on ContextBook."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .context_cards import serialize_context_card
from .context_lifecycle import accept_proposal, reject_proposal
from .context_migration_core import count_migration_by_action, resolve_migration_scope_fp
from .context_model import CONTEXT_SCHEMA_VERSION, context_digest
from .context_proposals import ScopeResolver, compute_proposal_evidence_fingerprint, extract_proposal_referenced_ids
from .context_repo import ContextBook, proposal_path, serialize_context_json, state_path
from .context_stage import approved_snapshot_card, save_binding, save_pair, save_skill, stage_state
from .context_transitions import pause_record, revoke_record


def op_is_stale(book: ContextBook, op: Mapping[str, Any]) -> bool:
    """Return True if any record referenced by a staged migration op changed on disk."""
    action = str(op["action"])
    if action == "migrate_skill":
        sid = str(op["skillId"])
        s_item = book.items.get(sid)
        if s_item is None or book.status(s_item) in ("revoked", "needs_review") or book.revisions.get(sid) != op["skillRevision"]:
            return True
        for bu in op.get("bindingsUpdates") or ():
            bid = str(bu["bindingId"])
            b_item = book.items.get(bid)
            if b_item is None or book.status(b_item) in ("revoked", "needs_review") or book.revisions.get(bid) != bu["bindingRevision"]:
                return True
        return False
    if action == "split_skill":
        sid = str(op["sourceSkillId"])
        s_item = book.items.get(sid)
        return s_item is None or book.status(s_item) in ("revoked", "needs_review") or book.revisions.get(sid) != op["sourceSkillRevision"]
    if action == "migrate_proposal":
        pid = str(op["proposalId"])
        p_item = book.items.get(pid)
        return p_item is None or book.status(p_item) != "proposed" or book.revisions.get(pid) != op["proposalRevision"]
    sid = str(op["skillId"])
    s_item = book.items.get(sid)
    mode = str(op.get("mode") or "pause")
    ok_status = (book.status(s_item) == "active") if (s_item and mode == "pause") else (s_item is not None and book.status(s_item) in ("active", "paused"))
    return not ok_status or book.revisions.get(sid) != op["skillRevision"]


def _apply_migrate_proposal(
    book: ContextBook,
    op: Mapping[str, Any],
    *,
    scope_resolver: ScopeResolver | None,
    channel: str,
) -> dict[str, Any]:
    pid = str(op["proposalId"])
    decision = str(op["decision"])
    if decision == "reject":
        reject_proposal(book, pid, channel=channel)
    elif decision == "accept":
        chg = op["change"]
        fp = resolve_migration_scope_fp(chg["binding"]["target"], scope_resolver) if chg["action"] in ("save_pair", "save_binding") else None
        res = accept_proposal(
            book, pid, edited_change=chg, scope_fingerprint=fp, scope_resolver=scope_resolver,
            channel=channel, skip_evidence_check=True,
        )
        if op.get("gateReport") is not None:
            for aff in res["affected"]:
                if aff.get("kind") == "context_skill" and aff["id"] in book.items:
                    sk_item = book.items[aff["id"]]
                    sk_item["gateReport"] = dict(op["gateReport"])
                    stage_state(book, sk_item)
    else:
        chg = op["change"]
        p_item = book.items[pid]
        card_change = {k: v for k, v in chg.items() if k != "evalSpec"}
        card = {"type": "context_proposal", "schema_version": CONTEXT_SCHEMA_VERSION, "id": pid, "change": card_change}
        md_bytes = serialize_context_card(card)
        p_item["digest"] = context_digest(md_bytes)
        p_item["evidenceFingerprint"] = compute_proposal_evidence_fingerprint(book, chg, scope_resolver=scope_resolver)
        p_item["referencedIds"] = extract_proposal_referenced_ids(card_change)
        if chg.get("evalSpec") is not None:
            p_item["evalSpec"] = chg["evalSpec"]
        if op.get("gateReport") is not None:
            p_item["gateReport"] = dict(op["gateReport"])
        p_item["events"].append({"action": "migrate_update", "at": book.now, "channel": channel})
        state_bytes = serialize_context_json(p_item)
        book.changes[proposal_path(book.root, pid)] = md_bytes
        book.changes[state_path(book.root, pid)] = state_bytes
        book.cards[pid] = card
        book.control["members"][pid] = context_digest(state_bytes)
        book.revisions[pid] = book.compute_record_revision(pid, p_item, md_bytes=md_bytes, state_bytes=state_bytes)
    return {"opKey": op["opKey"], "action": "migrate_proposal", "proposalId": pid, "decision": decision}


def apply_migration_ops_to_book(
    book: ContextBook,
    ops: Sequence[Mapping[str, Any]],
    *,
    scope_resolver: ScopeResolver | None = None,
    channel: str = "owner_web",
) -> list[dict[str, Any]]:
    """Apply validated skill-migration operations atomically in-memory onto ContextBook."""
    for op in ops:
        if op_is_stale(book, op):
            raise ValueError("stale_revision")
    applied: list[dict[str, Any]] = []
    for op in ops:
        action = str(op["action"])
        if action == "migrate_skill":
            sk = op["skill"]
            save_skill(
                book, title=sk["title"], body=sk["body"], spec_version=sk.get("specVersion"),
                eval_spec=op.get("evalSpec"), gate_report=op.get("gateReport"),
                skill_id=str(op["skillId"]), origin="owner_entry", channel=channel, approved_via="owner_web",
            )
            for bu in op.get("bindingsUpdates") or ():
                bd = bu["binding"]
                save_binding(
                    book, binding_data=bd, scope_fingerprint=resolve_migration_scope_fp(bd["target"], scope_resolver),
                    binding_id=str(bu["bindingId"]), origin="owner_entry", channel=channel, approved_via="owner_web",
                )
            applied.append({"opKey": op["opKey"], "action": action, "skillId": op["skillId"]})
        elif action == "split_skill":
            src_id = str(op["sourceSkillId"])
            src_act = str(op.get("sourceAction") or "revoke")
            fn = revoke_record if src_act == "revoke" else pause_record
            fn(book, src_id, channel=channel)
            for bid in sorted(book.items):
                b_item = book.items[bid]
                if b_item.get("kind") != "context_binding" or book.status(b_item) != "active":
                    continue
                b_card = approved_snapshot_card(book, b_item) or book.cards.get(bid)
                if isinstance(b_card, Mapping) and b_card.get("skillId") == src_id:
                    fn(book, bid, channel=channel)
            new_ids: list[str] = []
            for rep in op["replacements"]:
                fp = resolve_migration_scope_fp(rep["binding"]["target"], scope_resolver)
                sk_item, _ = save_pair(
                    book, skill_data=rep["skill"], binding_data=rep["binding"], scope_fingerprint=fp,
                    eval_spec=rep.get("evalSpec"), gate_report=rep.get("gateReport"),
                    origin="owner_entry", channel=channel, approved_via="owner_web",
                )
                new_ids.append(str(sk_item["id"]))
            applied.append({"opKey": op["opKey"], "action": action, "sourceSkillId": src_id, "createdSkillIds": new_ids})
        elif action == "migrate_proposal":
            applied.append(_apply_migrate_proposal(book, op, scope_resolver=scope_resolver, channel=channel))
        else:
            sid = str(op["skillId"])
            (revoke_record if op.get("mode") == "revoke" else pause_record)(book, sid, channel=channel)
            applied.append({"opKey": op["opKey"], "action": action, "skillId": sid, "mode": op.get("mode", "pause")})
    return applied


def evaluate_migration_rows(
    book: ContextBook,
    ops: Sequence[Mapping[str, Any]],
    *,
    target_label_fn: Callable[[Mapping[str, Any] | None], str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Evaluate live revision freshness and build structured skillMigration diff payload."""
    items: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    total_before = 0
    total_after = 0
    zero_net_lift = 0

    for op in ops:
        action = str(op["action"])
        stale = op_is_stale(book, op)
        if stale:
            conflicts.append({
                "code": "stale_revision",
                "opKey": str(op["opKey"]),
                "action": action,
                "message": f"Запись для «{op.get('originalTitle') or op['opKey']}» изменилась после подготовки миграции.",
            })
        before_tok = int(op.get("beforeTokens", 0))
        after_tok = int(op.get("afterTokens", 0))
        total_before += before_tok
        total_after += after_tok
        gate = op.get("gateReport")
        ab = gate.get("abEval") if isinstance(gate, Mapping) else None
        if op.get("reasonCode") == "zero_net_lift" or (isinstance(ab, Mapping) and float(ab.get("netLift", 1.0)) <= 0.0):
            zero_net_lift += 1

        target = op.get("target") if isinstance(op.get("target"), Mapping) else None
        target_label = target_label_fn(target) if target_label_fn else (str(target.get("kind")) if target else "vault")
        title = str(op.get("title") or (op.get("skill") or {}).get("title") or op.get("originalTitle") or op["opKey"])
        after_body = (
            str(op["skill"]["body"]) if action == "migrate_skill"
            else (str(op.get("afterBody") or "") if action == "migrate_proposal" else "")
        )
        reps_view = None
        if action == "split_skill":
            reps_view = [
                {
                    "title": str(r["skill"]["title"]),
                    "body": str(r["skill"]["body"]),
                    "bodyTokens": int(r.get("bodyTokens", 0)),
                    "target": r["binding"]["target"],
                    "when": r["binding"].get("condition"),
                    "whenNot": r["binding"].get("whenNot"),
                    "gateReport": r.get("gateReport"),
                }
                for r in (op.get("replacements") or ())
            ]
        items.append({
            "opKey": str(op["opKey"]),
            "action": action,
            "decision": op.get("decision"),
            "reasonCode": op.get("reasonCode"),
            "title": title,
            "targetLabel": target_label,
            "beforeTokens": before_tok,
            "afterTokens": after_tok,
            "beforeBody": str(op.get("beforeBody") or ""),
            "afterBody": after_body,
            "when": op.get("when"),
            "whenNot": op.get("whenNot"),
            "gateReport": gate,
            "rationale": str(op.get("rationale") or ""),
            "warnings": list(op.get("warnings") or ()),
            "stale": stale,
            "defaultSelected": not stale,
            "replacements": reps_view,
        })

    saved_pct = int(round((total_before - total_after) / total_before * 100)) if total_before > 0 else 0
    payload = {
        "summary": {
            "totalOps": len(ops),
            "byAction": count_migration_by_action(ops),
            "totalBeforeTokens": total_before,
            "totalAfterTokens": total_after,
            "tokenSavedPct": saved_pct,
            "zeroNetLiftCount": zero_net_lift,
            "conflictCount": len(conflicts),
        },
        "items": items,
    }
    return payload, conflicts
