"""Proposal acceptance/rejection, forget with lineage anonymization, and lifecycle scope-break."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping

from .context_cards import parse_context_card
from .context_model import (
    RETENTION_DAYS,
    context_digest,
    parse_strict_utc,
    validate_proposal_change,
    validate_uuidv4,
)
from .context_proposals import ScopeResolver, compute_proposal_evidence_fingerprint
from .context_repo import (
    VERSIONS_DIR,
    ContextBook,
    card_path_for,
    load_context,
    proposal_path,
    state_path,
    version_path,
)
from .context_stage import (
    append_event,
    check_channel,
    check_revision,
    ensure_writable,
    latest_snapshot_card,
    save_binding,
    save_pair,
    save_skill,
    stage_state,
)


def _prune_gone(book: ContextBook) -> None:
    cutoff = parse_strict_utc(book.now) - timedelta(days=RETENTION_DAYS)
    now_dt = parse_strict_utc(book.now)
    book.control["gone"] = {
        req_id: at
        for req_id, at in book.control["gone"].items()
        if cutoff < parse_strict_utc(at) <= now_dt
    }


def accept_proposal(
    book: ContextBook,
    proposal_id: str,
    *,
    edited_change: Mapping[str, Any] | None = None,
    scope_fingerprint: str | None = None,
    new_skill_id: str | None = None,
    new_binding_id: str | None = None,
    expected_revision: str | None = None,
    scope_resolver: ScopeResolver | None = None,
    channel: str = "owner_web",
) -> dict[str, Any]:
    """Accept an intact 'proposed' context_proposal, creating/updating the target skill/binding."""
    ensure_writable(book)
    check_channel(channel)
    pid = validate_uuidv4(proposal_id)
    p_item = book.items.get(pid)
    if p_item is None or p_item["kind"] != "context_proposal":
        raise ValueError("missing")
    check_revision(book, pid, expected_revision)
    eff = book.status(p_item)
    if eff == "needs_review":
        raise ValueError("needs_review")
    if eff != "proposed":
        raise ValueError("invalid_transition")
    p_card = book.cards.get(pid)
    if p_card is None:
        raise ValueError("needs_review")

    p_change = p_card["change"]
    stored_fp = p_item.get("evidenceFingerprint")
    current_fp = compute_proposal_evidence_fingerprint(book, p_change, scope_resolver=scope_resolver)
    if not isinstance(stored_fp, str) or current_fp != stored_fp:
        raise ValueError("stale_revision")

    base_rev = p_item.get("baseRevision")
    p_action = p_change["action"]
    if p_action == "save_skill" and "id" in p_change["skill"] and base_rev is not None:
        if book.revisions.get(p_change["skill"]["id"]) != base_rev:
            raise ValueError("stale_revision")
    elif p_action == "save_binding" and "id" in p_change["binding"] and base_rev is not None:
        if book.revisions.get(p_change["binding"]["id"]) != base_rev:
            raise ValueError("stale_revision")

    raw_change = edited_change if edited_change is not None else p_change
    change = validate_proposal_change(
        raw_change, allow_existing_id=True, require_record_revision=False, now=book.now, require_future=True,
    )
    action = change["action"]
    if action == "save_skill" and "id" in change["skill"]:
        if "revision" in change["skill"] and book.revisions.get(change["skill"]["id"]) != change["skill"]["revision"]:
            raise ValueError("stale_revision")
    elif action == "save_binding" and "id" in change["binding"]:
        if "revision" in change["binding"] and book.revisions.get(change["binding"]["id"]) != change["binding"]["revision"]:
            raise ValueError("stale_revision")

    origin = "owner_entry" if edited_change is not None else p_item["origin"]
    affected: list[dict[str, Any]] = []
    if action == "save_skill":
        sk = change["skill"]
        res_skill = save_skill(book, title=sk["title"], body=sk["body"], skill_id=sk.get("id"), new_id=new_skill_id, origin=origin, channel=channel)
        affected.append({"kind": "context_skill", "id": res_skill["id"], "version": res_skill["version"]})
    elif action == "save_binding":
        if scope_fingerprint is None:
            raise ValueError("invalid_scope")
        bd = change["binding"]
        res_bind = save_binding(
            book, binding_data={k: v for k, v in bd.items() if k not in {"id", "revision"}},
            scope_fingerprint=scope_fingerprint, binding_id=bd.get("id"), new_id=new_binding_id, origin=origin, channel=channel,
        )
        affected.append({"kind": "context_binding", "id": res_bind["id"], "version": res_bind["version"]})
    else:
        if scope_fingerprint is None:
            raise ValueError("invalid_scope")
        res_skill, res_bind = save_pair(
            book, skill_data=change["skill"], binding_data=change["binding"],
            scope_fingerprint=scope_fingerprint, new_skill_id=new_skill_id, new_binding_id=new_binding_id, origin=origin, channel=channel,
        )
        affected.append({"kind": "context_skill", "id": res_skill["id"], "version": res_skill["version"]})
        affected.append({"kind": "context_binding", "id": res_bind["id"], "version": res_bind["version"]})

    p_item["status"] = "accepted"
    p_item["affectedIds"] = list(dict.fromkeys(str(row["id"]) for row in affected))
    append_event(p_item, "accept_edited" if edited_change is not None else "accept", book.now, channel)
    for row in book.control["receipts"].values():
        if row.get("id") == pid:
            row["status"] = "accepted"
    stage_state(book, p_item)
    return {"proposal": p_item, "affected": affected}


def reject_proposal(
    book: ContextBook,
    proposal_id: str,
    *,
    expected_revision: str | None = None,
    channel: str = "owner_web",
) -> dict[str, Any]:
    """Reject an open context_proposal (permitted even when base records or proposal Markdown changed)."""
    ensure_writable(book)
    check_channel(channel)
    pid = validate_uuidv4(proposal_id)
    p_item = book.items.get(pid)
    if p_item is None or p_item["kind"] != "context_proposal":
        raise ValueError("missing")
    check_revision(book, pid, expected_revision)
    if p_item["status"] != "proposed":
        raise ValueError("invalid_transition")
    p_item["status"] = "rejected"
    pp = proposal_path(book.root, pid)
    raw_md = book.changes.get(pp, book.raw.get(pp))
    if isinstance(raw_md, bytes) and context_digest(raw_md) != p_item["digest"]:
        p_item["reviewedDigest"] = context_digest(raw_md)
    append_event(p_item, "reject", book.now, channel)
    book.review.discard(pid)
    for row in book.control["receipts"].values():
        if row.get("id") == pid:
            row["status"] = "rejected"
    stage_state(book, p_item)
    return p_item


def _proposal_references_any(book: ContextBook, pid: str, target_ids: set[str]) -> bool:
    p_item = book.items.get(pid)
    if p_item is not None and any(aid in target_ids for aid in (p_item.get("affectedIds") or ())):
        return True
    card = book.cards.get(pid)
    change = card.get("change") if card else None
    if not isinstance(change, Mapping):
        insp = book.inspected.get(pid)
        fields = insp.get("fields") if insp else None
        change = fields.get("change") if isinstance(fields, Mapping) else None
    if not isinstance(change, Mapping):
        return False
    sk = change.get("skill")
    bd = change.get("binding")
    if isinstance(sk, Mapping) and sk.get("id") in target_ids:
        return True
    return isinstance(bd, Mapping) and (bd.get("id") in target_ids or bd.get("skillId") in target_ids)


def forget_record(
    book: ContextBook,
    record_id: str,
    *,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    """Forget a skill (plus its current bindings & proposals, anonymizing prior lineage), binding, or proposal."""
    ensure_writable(book)
    rec_id = validate_uuidv4(record_id)
    item = book.items.get(rec_id)
    if item is None:
        raise ValueError("missing")
    check_revision(book, rec_id, expected_revision)

    delete_ids: set[str] = {rec_id}
    if item["kind"] == "context_skill":
        for bid, b_item in book.items.items():
            if b_item["kind"] != "context_binding":
                continue
            card = latest_snapshot_card(book, b_item)
            if card and card.get("skillId") == rec_id:
                delete_ids.add(bid)
    if item["kind"] in ("context_skill", "context_binding"):
        for pid, p_item in book.items.items():
            if p_item["kind"] == "context_proposal" and _proposal_references_any(book, pid, delete_ids):
                delete_ids.add(pid)

    anonymized_bindings: list[str] = []
    if item["kind"] == "context_skill":
        for bid, b_item in list(book.items.items()):
            if bid in delete_ids or b_item["kind"] != "context_binding":
                continue
            modified = False
            for idx, v_entry in enumerate(b_item["versions"]):
                if v_entry.get("unavailable"):
                    continue
                vp = version_path(book.root, bid, int(v_entry["version"]))
                snap_raw = book.changes.get(vp, book.raw.get(vp))
                if not isinstance(snap_raw, bytes):
                    continue
                try:
                    snap_card = parse_context_card(snap_raw, expected_kind="context_binding", expected_id=bid)
                except ValueError:
                    continue
                if snap_card.get("skillId") == rec_id:
                    if vp in book.raw:
                        book.changes[vp] = None
                    else:
                        book.changes.pop(vp, None)
                    b_item["versions"][idx] = {"version": v_entry["version"], "digest": None, "unavailable": True}
                    modified = True
            if modified:
                anonymized_bindings.append(bid)
                stage_state(book, b_item)

    for did in sorted(delete_ids):
        d_item = book.items.pop(did)
        book.cards.pop(did, None)
        book.inspected.pop(did, None)
        book.revisions.pop(did, None)
        book.review.discard(did)
        book.control["members"].pop(did, None)
        for path in (state_path(book.root, did), card_path_for(book.root, d_item["kind"], did)):
            if path in book.raw:
                book.changes[path] = None
            else:
                book.changes.pop(path, None)
        ver_dir = book.root / VERSIONS_DIR / did
        for raw_path in list(book.raw):
            if raw_path.parent == ver_dir:
                book.changes[raw_path] = None
        for staged_path in list(book.changes):
            if staged_path.parent == ver_dir and staged_path not in book.raw:
                book.changes.pop(staged_path, None)
        if ver_dir.exists():
            book.cleanup_dirs.add(ver_dir)

    receipts = book.control["receipts"]
    for req_id in list(receipts):
        if receipts[req_id]["id"] in delete_ids:
            del receipts[req_id]
            book.control["gone"][req_id] = book.now
    _prune_gone(book)
    return {"forgotten": sorted(delete_ids), "anonymizedBindings": sorted(anonymized_bindings)}


def prepare_scope_break_changes(
    root: Path,
    broken_target_ids: Iterable[str],
    *,
    now: str | None = None,
    scope_resolver: ScopeResolver | None = None,
    channel: str = "owner_web",
) -> list[tuple[Path, bytes | None, bytes]]:
    """Return atomic publish_transaction entries marking matching non-revoked bindings as brokenScope."""
    check_channel(channel)
    broken_ids = {tid for tid in broken_target_ids if isinstance(tid, str) and tid}
    if not broken_ids:
        return []
    book = load_context(root, now=now, require_scopes=False, use_lock=False)
    if not book.initialized or book.fatal or not book.items:
        return []
    changed = False
    for rec_id, item in book.items.items():
        if item["kind"] != "context_binding" or item["status"] == "revoked":
            continue
        card = latest_snapshot_card(book, item)
        if card is None:
            insp = book.inspected.get(rec_id)
            card = insp.get("fields") if insp and isinstance(insp.get("fields"), dict) else None
        target = card.get("target") if isinstance(card, Mapping) else None
        if not isinstance(target, Mapping):
            continue
        is_broken = target.get("id") in broken_ids
        if not is_broken and scope_resolver is not None:
            try:
                resolved = scope_resolver(target)
            except ValueError:
                resolved = None
            if isinstance(resolved, Mapping):
                chain = resolved.get("chain")
                if isinstance(chain, (list, tuple)) and any(
                    isinstance(node, Mapping) and node.get("id") in broken_ids
                    for node in chain
                ):
                    is_broken = True
        if not is_broken:
            continue
        item["brokenScope"] = True
        append_event(item, "scope_broken", book.now, channel)
        stage_state(book, item)
        changed = True
    if not changed:
        return []
    updates, _ = book.prepare_publish()
    return [(path, before, after) for path, before, after in updates if after is not None]
