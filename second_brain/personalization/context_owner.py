"""Owner-facing read projections for situational context skills."""

from __future__ import annotations

from collections import Counter
from typing import Any, Mapping, Sequence

from .context_cards import parse_context_card
from .context_model import TARGET_KINDS, validate_uuidv4
from .context_repo import ContextBook, card_path_for, version_path

_SNIPPET_LIMIT = 200


def _step_key(step: Mapping[str, Any]) -> tuple[Any, ...]:
    return (step.get("kind"), step.get("id"), step.get("version"), step.get("sourceKey"))


def _card_or_snapshot(book: ContextBook, item: Mapping[str, Any]) -> dict[str, Any] | None:
    rec_id = str(item["id"])
    if rec_id in book.cards:
        return book.cards[rec_id]
    insp = book.inspected.get(rec_id)
    if insp and isinstance(insp.get("fields"), dict):
        return dict(insp["fields"])
    if item["kind"] in ("context_skill", "context_binding"):
        vp = version_path(book.root, rec_id, int(item["version"]))
        raw = book.changes.get(vp, book.raw.get(vp))
        if isinstance(raw, bytes):
            try:
                return parse_context_card(raw, expected_kind=item["kind"], expected_id=rec_id)
            except ValueError:
                pass
    return None


def _snippet(text: str | None) -> str:
    if not text:
        return ""
    compact = " ".join(text.split())
    if len(compact) <= _SNIPPET_LIMIT:
        return compact
    return compact[: _SNIPPET_LIMIT - 1] + "…"


def context_owner_view_data(
    book: ContextBook,
    *,
    chain: Sequence[Mapping[str, Any]] | None = None,
    skill_id: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    target_kind: str | None = None,
    query: str | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict[str, Any]:
    """Build lightweight paginated library view for the owner web panel (no full bodies)."""
    if type(offset) is not int or offset < 0 or type(limit) is not int or not (1 <= limit <= 50):
        raise ValueError("invalid_fields")
    if kind is not None and kind not in ("context_skill", "context_binding"):
        raise ValueError("invalid_fields")
    if target_kind is not None and target_kind not in TARGET_KINDS:
        raise ValueError("invalid_fields")
    if skill_id is not None:
        validate_uuidv4(skill_id)
    chain_targets = {_step_key(step) for step in (chain or ())}
    self_key = _step_key(chain[0]) if chain else None
    q_norm = query.strip().casefold() if isinstance(query, str) and query.strip() else ""

    binding_counts: Counter[str] = Counter()
    for b_item in book.items.values():
        if b_item["kind"] == "context_binding":
            b_card = _card_or_snapshot(book, b_item)
            sid = b_card.get("skillId") if b_card else None
            if isinstance(sid, str):
                binding_counts[sid] += 1

    rows: list[dict[str, Any]] = []
    for rec_id, item in book.items.items():
        if item["kind"] == "context_proposal":
            continue
        if kind is not None and item["kind"] != kind:
            continue
        eff_status = book.status(item)
        if status is not None and eff_status != status:
            continue
        card = _card_or_snapshot(book, item)
        if target_kind is not None:
            if item["kind"] != "context_binding" or not card:
                continue
            t_obj = card.get("target")
            if not isinstance(t_obj, Mapping) or t_obj.get("kind") != target_kind:
                continue
        if skill_id is not None:
            if item["kind"] != "context_binding" or not card or card.get("skillId") != skill_id:
                continue
        if chain is not None:
            if item["kind"] != "context_binding" or not card:
                continue
            target = card.get("target")
            if not isinstance(target, Mapping):
                continue
            t_key = _step_key(target)
            if t_key not in chain_targets:
                continue
            if t_key != self_key and card.get("coverage") != "subtree":
                continue
        skill_item = book.items.get(str(card.get("skillId", ""))) if item["kind"] == "context_binding" and card else None
        skill_card = _card_or_snapshot(book, skill_item) if skill_item else None
        skill_title = str(skill_card.get("title", "")) if skill_card and isinstance(skill_card.get("title"), str) else ""
        title = str(card.get("title", "")) if card and item["kind"] == "context_skill" else ""
        condition = str(card.get("condition", "")) if card and item["kind"] == "context_binding" else ""
        group = str(card.get("group", "")) if card and item["kind"] == "context_binding" else ""
        if (
            q_norm
            and q_norm not in title.casefold()
            and q_norm not in skill_title.casefold()
            and q_norm not in condition.casefold()
            and q_norm not in group.casefold()
            and q_norm not in rec_id
        ):
            continue

        row: dict[str, Any] = {
            "id": rec_id,
            "kind": item["kind"],
            "status": eff_status,
            "lifecycleStatus": item["status"],
            "revision": book.revisions[rec_id],
            "version": item["version"],
            "createdAt": item["createdAt"],
            "approvedAt": item["approvedAt"],
            "origin": item["origin"],
            "brokenScope": bool(item.get("brokenScope", False)),
        }
        if item["kind"] == "context_skill":
            row["title"] = title
            row["bindingCount"] = binding_counts.get(rec_id, 0)
        else:
            row["skillId"] = card.get("skillId") if card else None
            row["skillTitle"] = skill_card.get("title") if skill_card else None
            row["skillVersion"] = skill_item["version"] if skill_item else None
            row["skillStatus"] = book.status(skill_item) if skill_item else "missing"
            row["scopeMismatch"] = rec_id in book.scope_mismatches
            row["target"] = card.get("target") if card else None
            row["coverage"] = card.get("coverage") if card else None
            row["operations"] = card.get("operations") if card else None
            row["purpose"] = card.get("purpose") if card else None
            row["match"] = card.get("match") if card else None
            row["condition"] = card.get("condition") if card else None
            row["group"] = card.get("group") if card else None
            row["order"] = card.get("order") if card else None
            row["validUntil"] = card.get("validUntil") if card else None
        rows.append(row)

    rows.sort(key=lambda r: (r["createdAt"], r["id"]), reverse=True)
    total = len(rows)
    page = rows[offset : offset + limit]
    next_offset = offset + len(page) if offset + len(page) < total else None
    out: dict[str, Any] = {
        "enabled": bool(book.control["enabled"]),
        "proposals": bool(book.control["proposals"]),
        "revision": book.revision(),
        "issues": sorted(book.issues),
        "counts": dict(sorted(book.issue_counts.items())),
        "total": total,
        "offset": offset,
        "limit": limit,
        "nextOffset": next_offset,
        "items": page,
    }
    if chain is not None:
        out["chain"] = list(chain)
    return out


def context_owner_detail_data(
    book: ContextBook,
    record_id: str,
    *,
    version: int | None = None,
) -> dict[str, Any]:
    """Build full record detail view, including historical version or diff inspection."""
    validate_uuidv4(record_id)
    item = book.items.get(record_id)
    if item is None:
        raise ValueError("missing")
    kind = item["kind"]
    card = _card_or_snapshot(book, item)
    selected_card = card
    selected_raw: bytes | None = None
    body: str | None = None

    if version is not None:
        if kind not in ("context_skill", "context_binding") or type(version) is not int or version < 1:
            raise ValueError("invalid_fields")
        entry = next((v for v in item["versions"] if v["version"] == version), None)
        if entry is None:
            raise ValueError("missing")
        if entry.get("unavailable"):
            raise ValueError("gone")
        vp = version_path(book.root, record_id, version)
        snap_raw = book.changes.get(vp, book.raw.get(vp))
        if not isinstance(snap_raw, bytes):
            raise ValueError("damaged")
        selected_raw = snap_raw
        selected_card = parse_context_card(snap_raw, expected_kind=kind, expected_id=record_id, expected_version=version)
        body = selected_card.get("body")
    elif kind == "context_skill":
        insp = book.inspected.get(record_id)
        if insp is not None:
            body = insp.get("body")
        elif card is not None:
            body = card.get("body")
    elif kind == "context_proposal":
        insp = book.inspected.get(record_id)
        if insp is not None:
            body = insp.get("body")
        elif card is not None and "skill" in card.get("change", {}):
            body = card["change"]["skill"].get("body")

    approved_raw: bytes | None = None
    if kind in ("context_skill", "context_binding"):
        vp = version_path(book.root, record_id, int(item["version"]))
        approved_raw = book.changes.get(vp, book.raw.get(vp))

    cp = card_path_for(book.root, kind, record_id)
    current_raw = book.changes.get(cp, book.raw.get(cp))
    detail: dict[str, Any] = {
        "id": record_id,
        "kind": kind,
        "status": book.status(item),
        "lifecycleStatus": item["status"],
        "revision": book.revisions[record_id],
        "createdAt": item["createdAt"],
        "origin": item["origin"],
        "events": list(item["events"]),
        "fields": selected_card,
        "body": body,
        "cardPath": cp.relative_to(book.root).as_posix(),
        "inspection": book.inspected.get(record_id),
        "approvedText": approved_raw.decode("utf-8", errors="replace") if isinstance(approved_raw, bytes) else None,
        "currentText": current_raw.decode("utf-8", errors="replace") if isinstance(current_raw, bytes) else None,
    }
    if kind in ("context_skill", "context_binding"):
        detail["version"] = item["version"]
        if version is not None:
            detail["requestedVersion"] = version
            detail["selectedText"] = selected_raw.decode("utf-8", errors="replace") if isinstance(selected_raw, bytes) else None
        detail["approvedAt"] = item["approvedAt"]
        detail["versions"] = list(item["versions"])
        if kind == "context_skill":
            count = 0
            for b_item in book.items.values():
                if b_item["kind"] == "context_binding":
                    b_card = _card_or_snapshot(book, b_item)
                    if b_card and b_card.get("skillId") == record_id:
                        count += 1
            detail["bindingCount"] = count
        else:
            detail["brokenScope"] = bool(item.get("brokenScope", False))
            detail["scopeMismatch"] = record_id in book.scope_mismatches
            detail["scopeFingerprint"] = item["scopeFingerprint"]
            src_card = card if isinstance(card, Mapping) else selected_card
            skill_ref = src_card.get("skillId") if isinstance(src_card, Mapping) else None
            skill_item = book.items.get(str(skill_ref)) if isinstance(skill_ref, str) else None
            detail["skillStatus"] = book.status(skill_item) if skill_item else "missing"
    else:
        detail["requestId"] = item.get("requestId")
        detail["baseRevision"] = item.get("baseRevision")
        detail["evidenceFingerprint"] = item["evidenceFingerprint"]
    return detail


def context_owner_proposals_data(
    book: ContextBook,
    *,
    offset: int = 0,
    limit: int = 20,
) -> dict[str, Any]:
    """Build Inbox proposals projection for context skills (separated from P5)."""
    if type(offset) is not int or offset < 0 or type(limit) is not int or not (1 <= limit <= 50):
        raise ValueError("invalid_fields")
    binding_counts: Counter[str] = Counter()
    for b_item in book.items.values():
        if b_item["kind"] == "context_binding":
            b_card = _card_or_snapshot(book, b_item)
            sid = b_card.get("skillId") if b_card else None
            if isinstance(sid, str):
                binding_counts[sid] += 1

    rows: list[dict[str, Any]] = []
    for rec_id, item in book.items.items():
        if item["kind"] != "context_proposal":
            continue
        eff_status = book.status(item)
        if eff_status not in ("proposed", "needs_review"):
            continue
        card = _card_or_snapshot(book, item)
        change = card.get("change") if isinstance(card, dict) else None
        action = change.get("action") if isinstance(change, dict) else None
        skill = change.get("skill") if isinstance(change, dict) else None
        binding = change.get("binding") if isinstance(change, dict) else None
        title = skill.get("title") if isinstance(skill, dict) else None
        body = skill.get("body") if isinstance(skill, dict) else (book.inspected.get(rec_id, {}).get("body"))
        target = binding.get("target") if isinstance(binding, dict) else None
        rows.append({
            "id": rec_id,
            "kind": "context_proposal",
            "status": eff_status,
            "revision": book.revisions[rec_id],
            "origin": item["origin"],
            "createdAt": item["createdAt"],
            "action": action,
            "target": target,
            "title": title,
            "snippet": _snippet(body if isinstance(body, str) else None),
            "requestId": item.get("requestId"),
            "baseRevision": item.get("baseRevision"),
        })
    rows.sort(key=lambda r: (r["createdAt"], r["id"]), reverse=True)
    total = len(rows)
    page = rows[offset : offset + limit]
    next_offset = offset + len(page) if offset + len(page) < total else None
    return {
        "enabled": bool(book.control["enabled"]),
        "proposals": bool(book.control["proposals"]),
        "revision": book.revision(),
        "issues": sorted(book.issues),
        "counts": dict(sorted(book.issue_counts.items())),
        "fatal": book.fatal,
        "total": total,
        "offset": offset,
        "limit": limit,
        "nextOffset": next_offset,
        "items": page,
    }
