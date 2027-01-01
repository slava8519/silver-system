"""Core staging helpers and primary save/configure transitions on ContextBook."""

from __future__ import annotations

from typing import Any, Mapping
import uuid

from ..core import storage
from .context_cards import parse_context_card, serialize_context_card
from .context_model import (
    APPROVED_VIA_VALUES,
    CHANNEL_VALUES,
    CONTEXT_SCHEMA_VERSION,
    ORIGIN_VALUES,
    context_digest,
    validate_binding_fields,
    validate_body,
    validate_eval_spec,
    validate_hex64,
    validate_skill_fields,
    validate_spec_version,
    validate_title,
    validate_uuidv4,
)
from .context_repo import (
    CONTEXT_CONTROL_PATH,
    ContextBook,
    card_path_for,
    mark_load_error,
    read_bytes_fast,
    serialize_context_json,
    state_path,
    version_path,
)


def ensure_writable(book: ContextBook) -> None:
    if book.fatal:
        raise ValueError("damaged")


def check_channel(channel: str) -> str:
    if channel not in CHANNEL_VALUES:
        raise ValueError("invalid_fields")
    return channel


def check_revision(book: ContextBook, rec_id: str, expected_revision: str | None) -> None:
    if expected_revision is not None and expected_revision != book.revisions.get(rec_id):
        raise ValueError("stale_revision")


def append_event(item: dict[str, Any], action: str, at: str, channel: str, *, version: int | None = None) -> None:
    event: dict[str, Any] = {"action": action, "at": at, "channel": channel}
    if version is not None:
        event["version"] = version
    item["events"].append(event)


def stage_state(book: ContextBook, item: dict[str, Any]) -> None:
    rec_id = str(item["id"])
    state_bytes = serialize_context_json(item)
    book.changes[state_path(book.root, rec_id)] = state_bytes
    book.control["members"][rec_id] = context_digest(state_bytes)
    book.items[rec_id] = item
    book.revisions[rec_id] = book.compute_record_revision(rec_id, item, state_bytes=state_bytes)


def stage_approved(
    book: ContextBook,
    item: dict[str, Any],
    card_dict: dict[str, Any],
    *,
    write_snapshot: bool = True,
    approved_via: str = "owner_web",
) -> None:
    if approved_via not in APPROVED_VIA_VALUES:
        raise ValueError("invalid_fields")
    rec_id = str(item["id"])
    md_bytes = serialize_context_card(card_dict)
    md_digest = context_digest(md_bytes)
    book.changes[card_path_for(book.root, item["kind"], rec_id)] = md_bytes
    book.cards[rec_id] = dict(card_dict)
    book.inspected.pop(rec_id, None)
    item["digest"] = md_digest
    item["approvedAt"] = book.now
    item["approvedDigest"] = md_digest
    item["approvedVia"] = approved_via
    item.pop("reviewedDigest", None)
    if write_snapshot:
        ver = int(item["version"])
        book.changes[version_path(book.root, rec_id, ver)] = md_bytes
        item["versions"].append({"version": ver, "digest": md_digest})
    stage_state(book, item)
    book.review.discard(rec_id)


def approved_snapshot_card(book: ContextBook, item: Mapping[str, Any]) -> dict[str, Any] | None:
    """Resolve and verify the approved immutable snapshot for a context_skill or context_binding."""
    if item.get("kind") not in ("context_skill", "context_binding"):
        return None
    rec_id = str(item["id"])
    ver = int(item["version"])
    entry = next((v for v in item.get("versions", ()) if v.get("version") == ver), None)
    if entry is None or entry.get("unavailable") is True:
        return None
    if entry.get("digest") != item.get("approvedDigest"):
        book.review.add(rec_id)
        return None
    vp = version_path(book.root, rec_id, ver)
    if vp in book.changes:
        raw = book.changes[vp]
    elif vp in book.raw:
        raw = book.raw[vp]
    elif (
        book.lazy_selection
        and rec_id not in book.review
        and item.get("digest") == item.get("approvedDigest")
        and rec_id in book.cards
    ):
        card = book.cards[rec_id]
        if (
            isinstance(card, Mapping)
            and card.get("type") == item["kind"]
            and card.get("id") == rec_id
            and card.get("version") == ver
        ):
            return dict(card)
        raw = None
    elif book.lazy_selection:
        versions: storage.PreviousVersions = book.pending_versions or {}
        try:
            raw = read_bytes_fast(vp, versions)
        except FileNotFoundError:
            raw = None
        except OSError as exc:
            mark_load_error(book, exc)
            return None
        else:
            book.raw[vp] = raw
    else:
        raw = None
    if not isinstance(raw, bytes) or context_digest(raw) != entry["digest"]:
        book.review.add(rec_id)
        return None
    try:
        return parse_context_card(raw, expected_kind=str(item["kind"]), expected_id=rec_id, expected_version=ver)
    except ValueError:
        book.review.add(rec_id)
        return None


def reserve_new_id(book: ContextBook, kind: str, candidate: str | None) -> str:
    rec_id = validate_uuidv4(candidate) if candidate is not None else str(uuid.uuid4())
    cp = card_path_for(book.root, kind, rec_id)
    sp = state_path(book.root, rec_id)
    if rec_id in book.items or cp in book.raw or sp in book.raw or cp.exists() or sp.exists():
        raise ValueError("conflict")
    return rec_id


def configure(
    book: ContextBook,
    *,
    enabled: bool,
    proposals: bool,
    allow_interactive_skills: bool | None = None,
) -> dict[str, Any]:
    """Update autonomous context-skills enabled, proposals, and optional opt-in flags without touching P5."""
    ensure_writable(book)
    if type(enabled) is not bool or type(proposals) is not bool:
        raise ValueError("invalid_fields")
    if allow_interactive_skills is not None and type(allow_interactive_skills) is not bool:
        raise ValueError("invalid_fields")
    cur_interactive = bool(book.control.get("allowInteractiveSkills", False))
    new_interactive = cur_interactive if allow_interactive_skills is None else allow_interactive_skills
    changed = (
        (not book.initialized)
        or book.control["enabled"] != enabled
        or book.control["proposals"] != proposals
        or cur_interactive != new_interactive
    )
    book.control["enabled"] = enabled
    book.control["proposals"] = proposals
    if allow_interactive_skills is not None:
        book.control["allowInteractiveSkills"] = new_interactive
    if changed:
        ctrl_path = storage.inside_vault(book.root, CONTEXT_CONTROL_PATH)
        book.changes.setdefault(ctrl_path, b"")
    return {
        "status": "configured",
        "enabled": enabled,
        "proposals": proposals,
        "allowInteractiveSkills": new_interactive,
    }


def save_skill(
    book: ContextBook,
    *,
    title: str,
    body: str,
    spec_version: str | None = None,
    eval_spec: Mapping[str, Any] | None = None,
    gate_report: Mapping[str, Any] | None = None,
    skill_id: str | None = None,
    expected_revision: str | None = None,
    new_id: str | None = None,
    origin: str = "owner_entry",
    channel: str = "owner_web",
    approved_via: str = "owner_web",
) -> dict[str, Any]:
    """Create v1 or update an existing non-revoked, non-needs_review context_skill to v+1."""
    ensure_writable(book)
    check_channel(channel)
    if origin not in ORIGIN_VALUES or approved_via not in APPROVED_VIA_VALUES:
        raise ValueError("invalid_fields")
    clean_title = validate_title(title)
    clean_body = validate_body(body)
    clean_spec = validate_spec_version(spec_version) if spec_version is not None else None
    clean_eval = validate_eval_spec(eval_spec, require_ab=True) if eval_spec is not None else None
    clean_gate = dict(gate_report) if isinstance(gate_report, Mapping) else None

    if skill_id is None:
        sid = reserve_new_id(book, "context_skill", new_id)
        item: dict[str, Any] = {
            "schema_version": CONTEXT_SCHEMA_VERSION,
            "kind": "context_skill",
            "id": sid,
            "status": "active",
            "createdAt": book.now,
            "origin": origin,
            "digest": "",
            "events": [{"action": "save_skill", "at": book.now, "channel": channel, "version": 1}],
            "version": 1,
            "approvedAt": book.now,
            "approvedDigest": "",
            "approvedVia": approved_via,
            "versions": [],
        }
        if clean_eval is not None:
            item["evalSpec"] = clean_eval
        if clean_gate is not None:
            item["gateReport"] = clean_gate
        card: dict[str, Any] = {
            "type": "context_skill",
            "schema_version": CONTEXT_SCHEMA_VERSION,
            "id": sid,
            "version": 1,
            "title": clean_title,
            "body": clean_body,
        }
        if clean_spec is not None:
            card["specVersion"] = clean_spec
        stage_approved(book, item, card, approved_via=approved_via)
        return item

    sid = validate_uuidv4(skill_id)
    existing = book.items.get(sid)
    if existing is None or existing["kind"] != "context_skill":
        raise ValueError("missing")
    check_revision(book, sid, expected_revision)
    eff = book.status(existing)
    if eff == "needs_review":
        raise ValueError("needs_review")
    if eff == "revoked":
        raise ValueError("invalid_transition")
    cur_ver = int(existing["version"])
    prev_card = approved_snapshot_card(book, existing) or book.cards.get(sid)
    prev_spec = prev_card.get("specVersion") if isinstance(prev_card, Mapping) else None
    if clean_spec == "skill-spec/v1" and prev_spec is None:
        eff_spec: str | None = None
    elif clean_spec is not None:
        eff_spec = clean_spec
    else:
        eff_spec = prev_spec if isinstance(prev_spec, str) else None
    cur_card: dict[str, Any] = {
        "type": "context_skill",
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "id": sid,
        "version": cur_ver,
        "title": clean_title,
        "body": clean_body,
    }
    if isinstance(eff_spec, str):
        cur_card["specVersion"] = eff_spec
    card_same = context_digest(serialize_context_card(cur_card)) == existing["approvedDigest"]
    meta_same = (
        (clean_eval is None or existing.get("evalSpec") == clean_eval)
        and (clean_gate is None or existing.get("gateReport") == clean_gate)
    )
    if card_same and meta_same:
        return existing
    if clean_eval is not None:
        existing["evalSpec"] = clean_eval
    if clean_gate is not None:
        existing["gateReport"] = clean_gate
    if card_same:
        stage_state(book, existing)
        return existing
    new_ver = cur_ver + 1
    existing["version"] = new_ver
    append_event(existing, "save_skill", book.now, channel, version=new_ver)
    card = {**cur_card, "version": new_ver}
    stage_approved(book, existing, card, approved_via=approved_via)
    return existing


def save_binding(
    book: ContextBook,
    *,
    binding_data: Mapping[str, Any],
    scope_fingerprint: str,
    binding_id: str | None = None,
    expected_revision: str | None = None,
    new_id: str | None = None,
    origin: str = "owner_entry",
    channel: str = "owner_web",
    approved_via: str = "owner_web",
) -> dict[str, Any]:
    """Create v1 or update an existing non-revoked, non-needs_review context_binding to v+1."""
    ensure_writable(book)
    check_channel(channel)
    if origin not in ORIGIN_VALUES or approved_via not in APPROVED_VIA_VALUES:
        raise ValueError("invalid_fields")
    validate_hex64(scope_fingerprint, error_code="invalid_scope")
    norm = validate_binding_fields(binding_data, require_skill_id=True, allow_id=False, now=book.now, require_future=True)
    skill_item = book.items.get(norm["skillId"])
    if skill_item is None or skill_item["kind"] != "context_skill":
        raise ValueError("missing")
    skill_status = book.status(skill_item)
    if skill_status == "needs_review":
        raise ValueError("needs_review")
    if skill_status == "revoked":
        raise ValueError("invalid_transition")

    if binding_id is None:
        bid = reserve_new_id(book, "context_binding", new_id)
        item: dict[str, Any] = {
            "schema_version": CONTEXT_SCHEMA_VERSION,
            "kind": "context_binding",
            "id": bid,
            "status": "active",
            "createdAt": book.now,
            "origin": origin,
            "digest": "",
            "events": [{"action": "save_binding", "at": book.now, "channel": channel, "version": 1}],
            "version": 1,
            "approvedAt": book.now,
            "approvedDigest": "",
            "approvedVia": approved_via,
            "versions": [],
            "scopeFingerprint": scope_fingerprint,
            "brokenScope": False,
        }
        card = {"type": "context_binding", "schema_version": CONTEXT_SCHEMA_VERSION, "id": bid, "version": 1, **norm}
        stage_approved(book, item, card, approved_via=approved_via)
        return item

    bid = validate_uuidv4(binding_id)
    existing = book.items.get(bid)
    if existing is None or existing["kind"] != "context_binding":
        raise ValueError("missing")
    check_revision(book, bid, expected_revision)
    eff = book.status(existing)
    if eff == "needs_review":
        raise ValueError("needs_review")
    if eff == "revoked":
        raise ValueError("invalid_transition")
    cur_ver = int(existing["version"])
    cur_card = {"type": "context_binding", "schema_version": CONTEXT_SCHEMA_VERSION, "id": bid, "version": cur_ver, **norm}
    if (
        not existing.get("brokenScope")
        and scope_fingerprint == existing.get("scopeFingerprint")
        and context_digest(serialize_context_card(cur_card)) == existing["approvedDigest"]
    ):
        return existing
    new_ver = cur_ver + 1
    existing["version"] = new_ver
    existing["scopeFingerprint"] = scope_fingerprint
    existing["brokenScope"] = False
    append_event(existing, "save_binding", book.now, channel, version=new_ver)
    card = {"type": "context_binding", "schema_version": CONTEXT_SCHEMA_VERSION, "id": bid, "version": new_ver, **norm}
    stage_approved(book, existing, card, approved_via=approved_via)
    return existing


def save_pair(
    book: ContextBook,
    *,
    skill_data: Mapping[str, Any],
    binding_data: Mapping[str, Any],
    scope_fingerprint: str,
    eval_spec: Mapping[str, Any] | None = None,
    gate_report: Mapping[str, Any] | None = None,
    new_skill_id: str | None = None,
    new_binding_id: str | None = None,
    origin: str = "owner_entry",
    channel: str = "owner_web",
    approved_via: str = "owner_web",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Atomically create a new context_skill v1 and context_binding v1 in one transaction."""
    ensure_writable(book)
    norm_skill = validate_skill_fields(skill_data, allow_id=False, allow_revision=False)
    norm_binding = validate_binding_fields(
        binding_data, require_skill_id=False, allow_id=False, allow_revision=False, now=book.now, require_future=True,
    )
    sid = reserve_new_id(book, "context_skill", new_skill_id)
    bid = reserve_new_id(book, "context_binding", new_binding_id)
    if sid == bid:
        raise ValueError("conflict")
    skill_item = save_skill(
        book,
        title=norm_skill["title"],
        body=norm_skill["body"],
        spec_version=norm_skill.get("specVersion"),
        eval_spec=eval_spec,
        gate_report=gate_report,
        new_id=sid,
        origin=origin,
        channel=channel,
        approved_via=approved_via,
    )
    binding_item = save_binding(
        book,
        binding_data={**norm_binding, "skillId": sid},
        scope_fingerprint=scope_fingerprint,
        new_id=bid,
        origin=origin,
        channel=channel,
        approved_via=approved_via,
    )
    return skill_item, binding_item
