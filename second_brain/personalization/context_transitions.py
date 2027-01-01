"""Owner transitions on ContextBook (fork, pause, resume, revoke, restore, reconcile, and dispatch)."""

from __future__ import annotations

from typing import Any, Mapping

from .context_cards import inspect_context_card, parse_context_card
from .context_lifecycle import (
    accept_proposal as accept_proposal,
    bulk_forget_proposals as bulk_forget_proposals,
    forget_record as forget_record,
    prepare_scope_break_changes as prepare_scope_break_changes,
    reject_proposal as reject_proposal,
)
from .context_model import (
    CONTEXT_SCHEMA_VERSION,
    MAX_PACK_ITEMS,
    context_digest,
    validate_binding_fields,
    validate_body,
    validate_eval_spec,
    validate_hex64,
    validate_skill_fields,
    validate_spec_version,
    validate_title,
    validate_uuidv4,
    validate_valid_until,
)
from .context_owner import (
    context_owner_detail_data as context_owner_detail_data,
    context_owner_proposals_data as context_owner_proposals_data,
    context_owner_view_data as context_owner_view_data,
)
from .context_proposals import ScopeResolver
from .context_repo import ContextBook, card_path_for, version_path
from .context_stage import (
    append_event,
    approved_snapshot_card,
    check_channel,
    check_revision,
    configure as configure,
    ensure_writable,
    reserve_new_id,
    save_binding as save_binding,
    save_pair as save_pair,
    save_skill as save_skill,
    stage_approved,
    stage_state,
)

_UNSET = object()
_DISALLOWED_RECONCILE_ERRORS = frozenset({
    "bom", "nul_byte", "crlf", "invalid_encoding", "invalid_frontmatter",
    "incompatible", "kind_mismatch", "id_mismatch", "h1_mismatch", "link_mismatch",
})


def _binding_needs_scope_review(
    book: ContextBook,
    item: Mapping[str, Any],
    card: Mapping[str, Any],
    *,
    scope_resolver: ScopeResolver | None = None,
) -> bool:
    if item.get("brokenScope"):
        return True
    skill_item = book.items.get(str(card.get("skillId", "")))
    if skill_item is None or skill_item["kind"] != "context_skill":
        return True
    if item["status"] in ("active", "paused"):
        if scope_resolver is not None:
            try:
                resolved = scope_resolver(card["target"])
            except ValueError:
                return True
            if not isinstance(resolved, Mapping) or resolved.get("scopeFingerprint") != item.get("scopeFingerprint"):
                return True
        elif book.scope_checker is not None:
            try:
                res = book.scope_checker(card)
                fp = res["scopeFingerprint"] if isinstance(res, Mapping) else str(res)
                if fp != item.get("scopeFingerprint"):
                    return True
            except ValueError:
                return True
    return False


def fork_binding(
    book: ContextBook,
    *,
    binding_id: str,
    skill_data: Mapping[str, Any],
    new_skill_id: str | None = None,
    expected_revision: str | None = None,
    channel: str = "owner_web",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fork a binding onto a brand-new v1 skill (origin='owner_fork') without altering sibling bindings."""
    ensure_writable(book)
    check_channel(channel)
    bid = validate_uuidv4(binding_id)
    b_item = book.items.get(bid)
    if b_item is None or b_item["kind"] != "context_binding":
        raise ValueError("missing")
    check_revision(book, bid, expected_revision)
    eff = book.status(b_item)
    if eff == "needs_review":
        raise ValueError("needs_review")
    if eff == "revoked":
        raise ValueError("invalid_transition")
    b_card = approved_snapshot_card(book, b_item)
    if b_card is None:
        raise ValueError("damaged")
    norm_skill = validate_skill_fields(skill_data, allow_id=False, allow_revision=False)
    if "validUntil" in b_card:
        validate_valid_until(b_card["validUntil"], now=book.now, require_future=True)
    sid = reserve_new_id(book, "context_skill", new_skill_id)
    if sid == bid:
        raise ValueError("conflict")
    forked_skill = save_skill(
        book, title=norm_skill["title"], body=norm_skill["body"],
        spec_version=norm_skill.get("specVersion"), new_id=sid, origin="owner_fork", channel=channel,
    )
    new_ver = int(b_item["version"]) + 1
    b_item["version"] = new_ver
    append_event(b_item, "fork", book.now, channel, version=new_ver)
    updated_card = {**b_card, "version": new_ver, "skillId": sid}
    stage_approved(book, b_item, updated_card)
    return forked_skill, b_item


def pause_record(
    book: ContextBook,
    record_id: str,
    *,
    expected_revision: str | None = None,
    channel: str = "owner_web",
) -> dict[str, Any]:
    """Pause an active context_skill or context_binding without changing its version."""
    ensure_writable(book)
    check_channel(channel)
    rec_id = validate_uuidv4(record_id)
    item = book.items.get(rec_id)
    if item is None or item["kind"] not in ("context_skill", "context_binding"):
        raise ValueError("missing")
    check_revision(book, rec_id, expected_revision)
    if book.status(item) != "active":
        raise ValueError("invalid_transition")
    item["status"] = "paused"
    append_event(item, "pause", book.now, channel)
    stage_state(book, item)
    return item


def resume_record(
    book: ContextBook,
    record_id: str,
    *,
    expected_revision: str | None = None,
    channel: str = "owner_web",
) -> dict[str, Any]:
    """Resume a paused context_skill or context_binding (rejects needs_review, expired, revoked)."""
    ensure_writable(book)
    check_channel(channel)
    rec_id = validate_uuidv4(record_id)
    item = book.items.get(rec_id)
    if item is None or item["kind"] not in ("context_skill", "context_binding"):
        raise ValueError("missing")
    check_revision(book, rec_id, expected_revision)
    eff = book.status(item)
    if eff == "needs_review":
        raise ValueError("needs_review")
    if eff != "paused":
        raise ValueError("invalid_transition")
    item["status"] = "active"
    append_event(item, "resume", book.now, channel)
    stage_state(book, item)
    return item


def revoke_record(
    book: ContextBook,
    record_id: str,
    *,
    expected_revision: str | None = None,
    channel: str = "owner_web",
) -> dict[str, Any]:
    """Revoke an active, paused, expired, or needs_review skill/binding while preserving history."""
    ensure_writable(book)
    check_channel(channel)
    rec_id = validate_uuidv4(record_id)
    item = book.items.get(rec_id)
    if item is None or item["kind"] not in ("context_skill", "context_binding"):
        raise ValueError("missing")
    check_revision(book, rec_id, expected_revision)
    if book.status(item) == "revoked":
        raise ValueError("invalid_transition")
    item["status"] = "revoked"
    cp = card_path_for(book.root, item["kind"], rec_id)
    raw_md = book.changes.get(cp, book.raw.get(cp))
    if isinstance(raw_md, bytes) and context_digest(raw_md) != item["digest"]:
        item["reviewedDigest"] = context_digest(raw_md)
    append_event(item, "revoke", book.now, channel)
    book.review.discard(rec_id)
    stage_state(book, item)
    return item


def restore_record(
    book: ContextBook,
    record_id: str,
    *,
    version: int,
    valid_until: Any = _UNSET,
    scope_fingerprint: str | None = None,
    expected_revision: str | None = None,
    scope_resolver: ScopeResolver | None = None,
    channel: str = "owner_web",
) -> dict[str, Any]:
    """Restore an existing version snapshot as a new v+1 (revoked -> active; paused -> paused)."""
    ensure_writable(book)
    check_channel(channel)
    rec_id = validate_uuidv4(record_id)
    item = book.items.get(rec_id)
    if item is None or item["kind"] not in ("context_skill", "context_binding"):
        raise ValueError("missing")
    check_revision(book, rec_id, expected_revision)
    if type(version) is not int or version < 1:
        raise ValueError("invalid_fields")
    snap_entry = next((v for v in item["versions"] if v["version"] == version), None)
    if snap_entry is None:
        raise ValueError("missing")
    if snap_entry.get("unavailable"):
        raise ValueError("invalid_transition")
    vp = version_path(book.root, rec_id, version)
    snap_raw = book.changes.get(vp, book.raw.get(vp))
    if not isinstance(snap_raw, bytes) or context_digest(snap_raw) != snap_entry["digest"]:
        raise ValueError("damaged")
    snap_card = parse_context_card(snap_raw, expected_kind=item["kind"], expected_id=rec_id, expected_version=version)

    new_ver = int(item["version"]) + 1
    restored_card = dict(snap_card)
    restored_card["version"] = new_ver
    if item["kind"] == "context_skill":
        if valid_until is not _UNSET:
            raise ValueError("invalid_fields")
    elif item["kind"] == "context_binding":
        skill_item = book.items.get(snap_card["skillId"])
        if skill_item is None or skill_item["kind"] != "context_skill":
            raise ValueError("missing")
        if book.status(skill_item) in ("revoked", "needs_review"):
            raise ValueError("invalid_transition")
        _ = scope_fingerprint
        if valid_until is _UNSET:
            if "validUntil" in restored_card:
                validate_valid_until(restored_card["validUntil"], now=book.now, require_future=True)
        elif valid_until is None:
            restored_card.pop("validUntil", None)
        else:
            restored_card["validUntil"] = validate_valid_until(valid_until, now=book.now, require_future=True)

    if item["status"] == "revoked":
        item["status"] = "active"
    item["version"] = new_ver
    append_event(item, "restore", book.now, channel, version=new_ver)
    stage_approved(book, item, restored_card)
    if item["kind"] == "context_binding" and _binding_needs_scope_review(
        book, item, restored_card, scope_resolver=scope_resolver,
    ):
        book.review.add(rec_id)
    return item


def _reconcile_accept_edit(
    book: ContextBook,
    item: dict[str, Any],
    *,
    scope_fingerprint: str | None = None,
    scope_resolver: ScopeResolver | None = None,
    channel: str,
) -> dict[str, Any]:
    rec_id = str(item["id"])
    kind = item["kind"]
    cp = card_path_for(book.root, kind, rec_id)
    raw_md = book.changes.get(cp, book.raw.get(cp))
    if not isinstance(raw_md, bytes):
        raise ValueError("missing")
    insp = inspect_context_card(raw_md, kind=kind, expected_id=rec_id)
    if set(insp["errors"]) & _DISALLOWED_RECONCILE_ERRORS or not isinstance(insp.get("fields"), dict):
        raise ValueError("incompatible" if "incompatible" in insp["errors"] else "invalid_fields")
    fields = insp["fields"]
    if (
        fields.get("type") != kind
        or fields.get("id") != rec_id
        or type(fields.get("schema_version")) is not int
        or fields["schema_version"] != CONTEXT_SCHEMA_VERSION
    ):
        raise ValueError("invalid_fields")
    new_ver = int(item["version"]) + 1
    if kind == "context_skill":
        req_sk = {"type", "schema_version", "id", "version", "title"}
        if req_sk - set(fields.keys()) or set(fields.keys()) - (req_sk | {"specVersion"}):
            raise ValueError("invalid_fields")
        card: dict[str, Any] = {
            "type": "context_skill",
            "schema_version": CONTEXT_SCHEMA_VERSION,
            "id": rec_id,
            "version": new_ver,
            "title": validate_title(fields["title"]),
            "body": validate_body(insp.get("body")),
        }
        if "specVersion" in fields:
            card["specVersion"] = validate_spec_version(fields["specVersion"])
    else:
        approved_card = approved_snapshot_card(book, item)
        if approved_card is None:
            raise ValueError("damaged")
        raw_binding = {k: v for k, v in fields.items() if k not in {"type", "schema_version", "id", "version"}}
        norm = validate_binding_fields(raw_binding, require_skill_id=True, allow_id=False, now=book.now, require_future=True)
        if norm["target"] != approved_card["target"]:
            raise ValueError("invalid_scope")
        skill_item = book.items.get(norm["skillId"])
        if skill_item is None or skill_item["kind"] != "context_skill":
            raise ValueError("missing")
        if book.status(skill_item) in ("revoked", "needs_review"):
            raise ValueError("invalid_transition")
        _ = scope_fingerprint
        card = {"type": "context_binding", "schema_version": CONTEXT_SCHEMA_VERSION, "id": rec_id, "version": new_ver, **norm}
    item["version"] = new_ver
    append_event(item, "reconcile_accept", book.now, channel, version=new_ver)
    stage_approved(book, item, card)
    if kind == "context_binding" and _binding_needs_scope_review(
        book, item, card, scope_resolver=scope_resolver,
    ):
        book.review.add(rec_id)
    return item


def reconcile_record(
    book: ContextBook,
    record_id: str,
    *,
    mode: str,
    scope_fingerprint: str | None = None,
    expected_revision: str | None = None,
    scope_resolver: ScopeResolver | None = None,
    channel: str = "owner_web",
) -> dict[str, Any]:
    """Reconcile external edits or scope changes via 'accept_edit', 'return_approved', or 'confirm_scope'."""
    ensure_writable(book)
    check_channel(channel)
    if mode not in ("accept_edit", "return_approved", "confirm_scope"):
        raise ValueError("invalid_fields")
    rec_id = validate_uuidv4(record_id)
    item = book.items.get(rec_id)
    if item is None or item["kind"] not in ("context_skill", "context_binding"):
        raise ValueError("missing")
    check_revision(book, rec_id, expected_revision)

    if mode in ("accept_edit", "return_approved"):
        cp = card_path_for(book.root, item["kind"], rec_id)
        raw_md = book.changes.get(cp, book.raw.get(cp))
        has_edit = (
            not isinstance(raw_md, bytes)
            or context_digest(raw_md) != item["approvedDigest"]
            or rec_id in book.inspected
            or item["digest"] != item["approvedDigest"]
        )
        if not has_edit:
            raise ValueError("invalid_transition")

    if mode == "accept_edit":
        return _reconcile_accept_edit(
            book, item, scope_fingerprint=scope_fingerprint, scope_resolver=scope_resolver, channel=channel,
        )

    if mode == "return_approved":
        vp = version_path(book.root, rec_id, int(item["version"]))
        snap_raw = book.changes.get(vp, book.raw.get(vp))
        if not isinstance(snap_raw, bytes) or context_digest(snap_raw) != item["approvedDigest"]:
            raise ValueError("damaged")
        snap_card = parse_context_card(snap_raw, expected_kind=item["kind"], expected_id=rec_id, expected_version=int(item["version"]))
        book.changes[card_path_for(book.root, item["kind"], rec_id)] = snap_raw
        book.cards[rec_id] = snap_card
        book.inspected.pop(rec_id, None)
        item["digest"] = item["approvedDigest"]
        item.pop("reviewedDigest", None)
        append_event(item, "reconcile_return", book.now, channel)
        keep_in_review = (
            item["kind"] == "context_binding"
            and _binding_needs_scope_review(book, item, snap_card, scope_resolver=scope_resolver)
        )
        if keep_in_review:
            book.review.add(rec_id)
        else:
            book.review.discard(rec_id)
        stage_state(book, item)
        return item

    if item["kind"] != "context_binding":
        raise ValueError("invalid_transition")
    if scope_fingerprint is None:
        raise ValueError("invalid_scope")
    validate_hex64(scope_fingerprint, error_code="invalid_scope")
    cp = card_path_for(book.root, "context_binding", rec_id)
    raw_md = book.changes.get(cp, book.raw.get(cp))
    if not isinstance(raw_md, bytes) or context_digest(raw_md) != item["approvedDigest"]:
        raise ValueError("needs_review")
    if not item.get("brokenScope") and scope_fingerprint == item.get("scopeFingerprint"):
        raise ValueError("invalid_transition")
    item["scopeFingerprint"] = scope_fingerprint
    item["brokenScope"] = False
    append_event(item, "confirm_scope", book.now, channel)
    book.review.discard(rec_id)
    stage_state(book, item)
    return item


def _check_payload_keys(
    payload: Mapping[str, Any],
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
) -> None:
    keys = set(payload.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("invalid_fields")


def _unwrap_change(
    payload: Mapping[str, Any],
    action: str,
    expected_keys: frozenset[str],
    optional_keys: frozenset[str] = frozenset(),
) -> Mapping[str, Any]:
    if "change" in payload:
        _check_payload_keys(payload, frozenset({"action", "change"}))
        change = payload["change"]
        if not isinstance(change, Mapping):
            raise ValueError("invalid_fields")
        if "action" in change and change["action"] != action:
            raise ValueError("invalid_fields")
        _check_payload_keys(change, expected_keys, frozenset({"action"}) | optional_keys)
        return change
    _check_payload_keys(payload, frozenset({"action"}) | expected_keys, optional_keys)
    return payload


def _apply_save_pack(
    book: ContextBook,
    payload: Mapping[str, Any],
    *,
    scope_fingerprint: str | None,
    reserved: Mapping[str, str],
    scope_resolver: ScopeResolver | None,
    channel: str,
) -> dict[str, Any]:
    _check_payload_keys(payload, frozenset({"action", "items"}))
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not (1 <= len(raw_items) <= MAX_PACK_ITEMS):
        raise ValueError("invalid_fields")
    prepared: list[tuple[dict[str, Any], dict[str, Any], str, str | None, str | None]] = []
    seen_reserved: set[str] = set()
    first_target: Mapping[str, Any] | None = None
    for idx, entry in enumerate(raw_items):
        if not isinstance(entry, Mapping) or set(entry.keys()) != {"skill", "binding"}:
            raise ValueError("invalid_fields")
        norm_skill = validate_skill_fields(entry["skill"], allow_id=False, allow_revision=False)
        norm_binding = validate_binding_fields(
            entry["binding"], require_skill_id=False, allow_id=False, allow_revision=False,
            now=book.now, require_future=True,
        )
        if first_target is None:
            first_target = norm_binding["target"]
        if scope_resolver is not None:
            try:
                resolved = scope_resolver(norm_binding["target"])
            except ValueError as exc:
                raise ValueError("invalid_scope") from exc
            if not isinstance(resolved, Mapping) or not isinstance(resolved.get("scopeFingerprint"), str):
                raise ValueError("invalid_scope")
            item_fp = str(resolved["scopeFingerprint"])
        elif scope_fingerprint is not None and norm_binding["target"] == first_target:
            item_fp = scope_fingerprint
        else:
            raise ValueError("invalid_scope")
        new_sid, new_bid = reserved.get(f"skillId:{idx}"), reserved.get(f"bindingId:{idx}")
        for rid in (new_sid, new_bid):
            if rid is not None:
                if rid in seen_reserved:
                    raise ValueError("conflict")
                seen_reserved.add(rid)
        prepared.append((norm_skill, norm_binding, item_fp, new_sid, new_bid))
    affected: list[dict[str, Any]] = []
    for norm_skill, norm_binding, item_fp, new_sid, new_bid in prepared:
        sk_item, bd_item = save_pair(
            book, skill_data=norm_skill, binding_data=norm_binding,
            scope_fingerprint=item_fp, new_skill_id=new_sid, new_binding_id=new_bid, channel=channel,
        )
        affected.append({"kind": "context_skill", "id": sk_item["id"], "version": sk_item["version"]})
        affected.append({"kind": "context_binding", "id": bd_item["id"], "version": bd_item["version"]})
    return {"status": "active", "changed": bool(book.changes), "affected": affected, "revision": book.revision()}


def apply_owner_action(
    book: ContextBook,
    payload: Mapping[str, Any],
    *,
    scope_fingerprint: str | None = None,
    reserved_ids: Mapping[str, str] | None = None,
    scope_resolver: ScopeResolver | None = None,
    channel: str = "owner_web",
) -> dict[str, Any]:
    """Dispatch an owner panel action onto ContextBook without publishing yet."""
    ensure_writable(book)
    if not isinstance(payload, Mapping) or not isinstance(payload.get("action"), str):
        raise ValueError("invalid_fields")
    action = payload["action"]
    reserved = dict(reserved_ids or {})
    if action == "configure":
        _check_payload_keys(payload, frozenset({"action", "enabled", "proposals"}), frozenset({"allowInteractiveSkills"}))
        res = configure(
            book, enabled=payload["enabled"], proposals=payload["proposals"],
            allow_interactive_skills=payload.get("allowInteractiveSkills") if "allowInteractiveSkills" in payload else None,
        )
        return {"status": "configured", "changed": bool(book.changes), "affected": [], **res, "revision": book.revision()}
    if action == "save_skill":
        change = _unwrap_change(payload, "save_skill", frozenset({"skill"}), frozenset({"evalSpec"}))
        sk = validate_skill_fields(change["skill"], allow_id=True, allow_revision=True, require_revision_with_id=False)
        ev = validate_eval_spec(change["evalSpec"], require_ab=True) if change.get("evalSpec") is not None else None
        item = save_skill(
            book, title=sk["title"], body=sk["body"], spec_version=sk.get("specVersion"), eval_spec=ev,
            skill_id=sk.get("id"), expected_revision=sk.get("revision"), new_id=reserved.get("skillId"), channel=channel,
        )
        return {"status": book.status(item), "changed": bool(book.changes), "affected": [{"kind": "context_skill", "id": item["id"], "version": item["version"]}], "revision": book.revision()}
    if action == "save_binding":
        change = _unwrap_change(payload, "save_binding", frozenset({"binding"}), frozenset({"evalSpec"}))
        bd = validate_binding_fields(
            change["binding"], require_skill_id=True, allow_id=True, allow_revision=True,
            require_revision_with_id=False, now=book.now, require_future=True,
        )
        bid = bd.pop("id", None)
        exp_rev = bd.pop("revision", None)
        if scope_fingerprint is None:
            raise ValueError("invalid_scope")
        item = save_binding(
            book, binding_data=bd, scope_fingerprint=scope_fingerprint,
            binding_id=bid, expected_revision=exp_rev, new_id=reserved.get("bindingId"), channel=channel,
        )
        return {"status": book.status(item), "changed": bool(book.changes), "affected": [{"kind": "context_binding", "id": item["id"], "version": item["version"]}], "revision": book.revision()}
    if action == "save_pair":
        change = _unwrap_change(payload, "save_pair", frozenset({"skill", "binding"}), frozenset({"evalSpec"}))
        norm_skill = validate_skill_fields(change["skill"], allow_id=False, allow_revision=False)
        norm_binding = validate_binding_fields(
            change["binding"], require_skill_id=False, allow_id=False, allow_revision=False,
            now=book.now, require_future=True,
        )
        ev = validate_eval_spec(change["evalSpec"], require_ab=True) if change.get("evalSpec") is not None else None
        if scope_fingerprint is None:
            raise ValueError("invalid_scope")
        sk_item, bd_item = save_pair(
            book, skill_data=norm_skill, binding_data=norm_binding,
            scope_fingerprint=scope_fingerprint, eval_spec=ev, new_skill_id=reserved.get("skillId"),
            new_binding_id=reserved.get("bindingId"), channel=channel,
        )
        return {"status": "active", "changed": bool(book.changes), "affected": [
            {"kind": "context_skill", "id": sk_item["id"], "version": sk_item["version"]},
            {"kind": "context_binding", "id": bd_item["id"], "version": bd_item["version"]},
        ], "revision": book.revision()}
    if action == "save_pack":
        return _apply_save_pack(
            book, payload, scope_fingerprint=scope_fingerprint, reserved=reserved,
            scope_resolver=scope_resolver, channel=channel,
        )
    if action == "fork":
        _check_payload_keys(payload, frozenset({"action", "id", "skill"}))
        sk_item, bd_item = fork_binding(
            book, binding_id=payload["id"], skill_data=payload["skill"],
            new_skill_id=reserved.get("skillId"), channel=channel,
        )
        return {"status": book.status(bd_item), "changed": bool(book.changes), "affected": [
            {"kind": "context_skill", "id": sk_item["id"], "version": sk_item["version"]},
            {"kind": "context_binding", "id": bd_item["id"], "version": bd_item["version"]},
        ], "revision": book.revision()}
    if action in ("pause", "resume", "revoke"):
        _check_payload_keys(payload, frozenset({"action", "id"}))
        fn = {"pause": pause_record, "resume": resume_record, "revoke": revoke_record}[action]
        item = fn(book, payload["id"], channel=channel)
        return {"status": book.status(item), "changed": bool(book.changes), "affected": [{"kind": item["kind"], "id": item["id"], "version": item["version"]}], "revision": book.revision()}
    if action == "restore":
        _check_payload_keys(payload, frozenset({"action", "id", "version"}), frozenset({"validUntil"}))
        vu = payload["validUntil"] if "validUntil" in payload else _UNSET
        item = restore_record(
            book, payload["id"], version=payload["version"],
            valid_until=vu, scope_fingerprint=scope_fingerprint,
            scope_resolver=scope_resolver, channel=channel,
        )
        return {"status": book.status(item), "changed": bool(book.changes), "affected": [{"kind": item["kind"], "id": item["id"], "version": item["version"]}], "revision": book.revision()}
    if action == "reconcile":
        _check_payload_keys(payload, frozenset({"action", "id", "mode"}))
        item = reconcile_record(
            book, payload["id"], mode=payload["mode"],
            scope_fingerprint=scope_fingerprint, scope_resolver=scope_resolver, channel=channel,
        )
        return {"status": book.status(item), "changed": bool(book.changes), "affected": [{"kind": item["kind"], "id": item["id"], "version": item["version"]}], "revision": book.revision()}
    if action == "accept":
        _check_payload_keys(payload, frozenset({"action", "id"}), frozenset({"change"}))
        res = accept_proposal(
            book, payload["id"], edited_change=payload.get("change"),
            scope_fingerprint=scope_fingerprint, new_skill_id=reserved.get("skillId"),
            new_binding_id=reserved.get("bindingId"), scope_resolver=scope_resolver, channel=channel,
        )
        return {"status": "accepted", "changed": bool(book.changes), "affected": res["affected"], "revision": book.revision()}
    if action == "reject":
        _check_payload_keys(payload, frozenset({"action", "id"}))
        p_item = reject_proposal(book, payload["id"], channel=channel)
        return {"status": "rejected", "changed": bool(book.changes), "affected": [{"kind": "context_proposal", "id": p_item["id"]}], "revision": book.revision()}
    if action == "forget":
        _check_payload_keys(payload, frozenset({"action", "id"}))
        res = forget_record(book, payload["id"])
        return {"status": "forgotten", "changed": bool(book.changes), "affected": [{"id": did} for did in res["forgotten"]], **res, "revision": book.revision()}
    if action == "bulk_forget_proposals":
        _check_payload_keys(payload, frozenset({"action", "ids"}))
        res = bulk_forget_proposals(book, payload["ids"])
        return {"status": "forgotten", "changed": bool(book.changes), "affected": [{"kind": "context_proposal", "id": did} for did in res["forgotten"]], **res, "revision": book.revision()}
    raise ValueError("invalid_fields")
