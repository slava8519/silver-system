"""JSON schema validators and serializers for context skills state and control."""

from __future__ import annotations

from typing import Any

from .context_model import (
    APPROVED_VIA_VALUES,
    CHANNEL_VALUES,
    CONTEXT_SCHEMA_VERSION,
    LIFECYCLE_STATUSES,
    ORIGIN_VALUES,
    PROPOSAL_STATUSES,
    RECORD_KINDS,
    context_digest,
    parse_strict_utc,
    validate_hex64,
    validate_uuidv4,
)
from .primitives import (
    parse_json_bytes as parse_json_bytes,
    serialize_pretty_json as serialize_context_json,
)


def default_context_control() -> dict[str, Any]:
    """Return initial in-memory defaults for context/control.json."""
    return {
        "schema_version": CONTEXT_SCHEMA_VERSION,
        "enabled": True,
        "proposals": True,
        "generation": "",
        "members": {},
        "receipts": {},
        "gone": {},
        "seal": "",
    }


def validate_control_dict(ctrl: dict[str, Any]) -> None:
    """Validate context/control.json structure and cryptographic seal."""
    required = {"schema_version", "enabled", "proposals", "generation", "members", "receipts", "gone", "seal"}
    optional = {"allowInteractiveSkills"}
    keys = set(ctrl.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("damaged")
    sv = ctrl["schema_version"]
    if type(sv) is not int:
        raise ValueError("damaged")
    if sv != CONTEXT_SCHEMA_VERSION:
        raise ValueError("incompatible")
    if type(ctrl["enabled"]) is not bool or type(ctrl["proposals"]) is not bool:
        raise ValueError("damaged")
    if "allowInteractiveSkills" in ctrl and type(ctrl["allowInteractiveSkills"]) is not bool:
        raise ValueError("damaged")
    validate_uuidv4(ctrl["generation"])
    for key in ("members", "receipts", "gone"):
        if not isinstance(ctrl[key], dict):
            raise ValueError("damaged")
    for member_id, fp in ctrl["members"].items():
        validate_uuidv4(member_id)
        validate_hex64(fp, error_code="damaged")
    for req_id, receipt in ctrl["receipts"].items():
        validate_uuidv4(req_id)
        if not isinstance(receipt, dict):
            raise ValueError("damaged")
        r_keys = set(receipt.keys())
        if not {"id", "revision", "fingerprint", "createdAt"} <= r_keys or r_keys - {"id", "revision", "fingerprint", "createdAt", "status"}:
            raise ValueError("damaged")
        validate_uuidv4(receipt["id"])
        validate_hex64(receipt["revision"], error_code="damaged")
        validate_hex64(receipt["fingerprint"], error_code="damaged")
        parse_strict_utc(receipt["createdAt"], error_code="damaged")
        if "status" in receipt and receipt["status"] not in PROPOSAL_STATUSES:
            raise ValueError("damaged")
    for req_id, at in ctrl["gone"].items():
        validate_uuidv4(req_id)
        parse_strict_utc(at, error_code="damaged")
    validate_hex64(ctrl["seal"], error_code="damaged")
    expected_seal = context_digest({k: v for k, v in ctrl.items() if k != "seal"})
    if ctrl["seal"] != expected_seal:
        raise ValueError("damaged")


def validate_state_item(item: dict[str, Any], expected_id: str) -> None:
    """Validate Settings/State/preferences/context/<id>.json schema."""
    sv = item.get("schema_version")
    if type(sv) is not int:
        raise ValueError("damaged")
    if sv != CONTEXT_SCHEMA_VERSION:
        raise ValueError("incompatible")
    kind = item.get("kind")
    if kind not in RECORD_KINDS:
        raise ValueError("damaged")
    if item.get("id") != expected_id:
        raise ValueError("damaged")
    validate_uuidv4(expected_id)
    parse_strict_utc(item.get("createdAt"), error_code="damaged")
    if item.get("origin") not in ORIGIN_VALUES:
        raise ValueError("damaged")
    validate_hex64(item.get("digest"), error_code="damaged")
    events = item.get("events")
    if not isinstance(events, list) or not events:
        raise ValueError("damaged")
    for ev in events:
        if not isinstance(ev, dict):
            raise ValueError("damaged")
        ek = set(ev.keys())
        if not {"action", "at", "channel"} <= ek or ek - {"action", "at", "channel", "version"}:
            raise ValueError("damaged")
        if not isinstance(ev["action"], str) or not ev["action"].strip():
            raise ValueError("damaged")
        parse_strict_utc(ev["at"], error_code="damaged")
        if ev["channel"] not in CHANNEL_VALUES:
            raise ValueError("damaged")
        if "version" in ev and (type(ev["version"]) is not int or ev["version"] < 1):
            raise ValueError("damaged")
    if "reviewedDigest" in item:
        validate_hex64(item["reviewedDigest"], error_code="damaged")

    keys = set(item.keys())
    if kind == "context_proposal":
        req = {"schema_version", "kind", "id", "status", "createdAt", "origin", "digest", "events", "evidenceFingerprint"}
        opt = {"requestId", "baseRevision", "reviewedDigest", "affectedIds", "referencedIds", "evalSpec", "gateReport", "escalationReasons"}
        if req - keys or keys - (req | opt) or item["status"] not in PROPOSAL_STATUSES:
            raise ValueError("damaged")
        validate_hex64(item["evidenceFingerprint"], error_code="damaged")
        if "requestId" in item:
            validate_uuidv4(item["requestId"])
        if "baseRevision" in item:
            validate_hex64(item["baseRevision"], error_code="damaged")
        if "evalSpec" in item and item["evalSpec"] is not None and not isinstance(item["evalSpec"], dict):
            raise ValueError("damaged")
        if "gateReport" in item and item["gateReport"] is not None and not isinstance(item["gateReport"], dict):
            raise ValueError("damaged")
        if "escalationReasons" in item:
            reasons = item["escalationReasons"]
            if not isinstance(reasons, list) or not all(isinstance(r, str) and bool(r.strip()) for r in reasons):
                raise ValueError("damaged")
        if "affectedIds" in item:
            affected_ids = item["affectedIds"]
            if not isinstance(affected_ids, list) or not affected_ids:
                raise ValueError("damaged")
            for aid in affected_ids:
                validate_uuidv4(aid)
        if "referencedIds" in item:
            ref_ids = item["referencedIds"]
            if not isinstance(ref_ids, list):
                raise ValueError("damaged")
            for rid in ref_ids:
                try:
                    validate_uuidv4(rid)
                except ValueError as exc:
                    raise ValueError("damaged") from exc
            if len(set(ref_ids)) != len(ref_ids):
                raise ValueError("damaged")
        return

    req = {"schema_version", "kind", "id", "status", "createdAt", "origin", "digest", "events",
           "version", "approvedAt", "approvedDigest", "approvedVia", "versions"}
    opt = {"reviewedDigest"}
    if kind == "context_skill":
        opt = opt | {"evalSpec", "gateReport"}
    if kind == "context_binding":
        req = req | {"scopeFingerprint"}
        opt = opt | {"brokenScope"}
    if req - keys or keys - (req | opt) or item["status"] not in LIFECYCLE_STATUSES:
        raise ValueError("damaged")
    if type(item["version"]) is not int or item["version"] < 1:
        raise ValueError("damaged")
    parse_strict_utc(item["approvedAt"], error_code="damaged")
    validate_hex64(item["approvedDigest"], error_code="damaged")
    if item["approvedVia"] not in APPROVED_VIA_VALUES:
        raise ValueError("damaged")
    if kind == "context_skill":
        if "evalSpec" in item and item["evalSpec"] is not None and not isinstance(item["evalSpec"], dict):
            raise ValueError("damaged")
        if "gateReport" in item and item["gateReport"] is not None and not isinstance(item["gateReport"], dict):
            raise ValueError("damaged")
    if kind == "context_binding":
        validate_hex64(item["scopeFingerprint"], error_code="damaged")
        if "brokenScope" in item and type(item["brokenScope"]) is not bool:
            raise ValueError("damaged")
    versions = item["versions"]
    if not isinstance(versions, list) or not versions:
        raise ValueError("damaged")
    prev_v = 0
    for entry in versions:
        if not isinstance(entry, dict) or type(entry.get("version")) is not int or entry["version"] <= prev_v:
            raise ValueError("damaged")
        prev_v = entry["version"]
        if entry.get("unavailable") is True:
            if set(entry.keys()) != {"version", "digest", "unavailable"} or entry["digest"] is not None:
                raise ValueError("damaged")
        else:
            if set(entry.keys()) != {"version", "digest"}:
                raise ValueError("damaged")
            validate_hex64(entry["digest"], error_code="damaged")
    if prev_v != item["version"] or versions[-1].get("unavailable") is True:
        raise ValueError("damaged")
