"""Data model, constants, canonical digests, revisions, and strict validators for context skills."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import unicodedata
import uuid

from ..core import environment_notes

CONTEXT_SCHEMA_VERSION = 1

CONTEXT_OPERATIONS: tuple[str, ...] = (
    "analyze",
    "answer",
    "change",
    "create",
    "intake",
    "prepare",
    "report",
)
_OPERATION_SET: frozenset[str] = frozenset(CONTEXT_OPERATIONS)

TARGET_KINDS: tuple[str, ...] = (
    "vault",
    "direction",
    "project",
    "task",
    "note",
    "source",
    "person",
    "team",
    "plan",
    "objective",
    "key_result",
    "gantt_group",
    "weekly_review",
    "report_issue",
    "report_series",
    "report_template",
)
_TARGET_KIND_SET: frozenset[str] = frozenset(TARGET_KINDS)

COVERAGE_VALUES: tuple[str, ...] = ("self", "subtree")
PURPOSE_VALUES: tuple[str, ...] = ("owner", "deliverable")
AUDIENCE_VALUES: tuple[str, ...] = ("owner", "third_party", "unknown")
VOTE_VALUES: tuple[str, ...] = ("yes", "no", "unclear")
MATCH_VALUES: tuple[str, ...] = ("always", "when")
LIFECYCLE_STATUSES: tuple[str, ...] = ("active", "paused", "revoked")
PROPOSAL_STATUSES: tuple[str, ...] = ("proposed", "accepted", "rejected")
PROPOSAL_ACTIONS: tuple[str, ...] = ("save_skill", "save_binding", "save_pair")
ORIGIN_VALUES: tuple[str, ...] = ("owner_entry", "agent_proposal", "owner_fork")
CHANNEL_VALUES: tuple[str, ...] = ("owner_web", "cli")
PROPOSAL_CHANNELS: tuple[str, ...] = ("cli", "mcp")
RECORD_KINDS: tuple[str, ...] = ("context_skill", "context_binding", "context_proposal")
CONTEXT_WEB_SECTION_HASH = "#personalization?section=context"

CONTEXT_ISSUE_CODES: tuple[str, ...] = (
    "context.missing_pair",
    "context.changed_card",
    "context.invalid_scope",
    "context.invalid_version",
    "context.unpaired",
    "context.incompatible",
    "context.damaged",
)

MAX_TITLE_LEN = 96
MAX_BODY_BYTES = 8192
MAX_CONDITION_LEN = 240
MAX_GROUP_LEN = 64
MAX_ORDER = 999
MAX_TARGET_ID_LEN = 128
MAX_CANDIDATES = 32
PAGE_MAX_ITEMS = 8
PAGE_MAX_BYTES = 4096
RESOLVE_MAX_SKILLS = 4
RESOLVE_MAX_BYTES = 40960
MAX_OPEN_PROPOSALS = 20
MAX_PACK_ITEMS = 32
MAX_RECEIPTS = 10000
RETENTION_DAYS = 30

UUIDV4_LOWER_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
UUIDV4_ANY_RE = re.compile(UUIDV4_LOWER_RE.pattern, re.IGNORECASE)
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
UUIDV4_PATTERN = UUIDV4_LOWER_RE.pattern
HEX64_PATTERN = HEX64_RE.pattern
STRICT_UTC_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
_BODY_FORBIDDEN_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def context_now_utc() -> str:
    """Return current UTC timestamp in strict YYYY-MM-DDTHH:MM:SSZ format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_strict_utc(value: Any, *, error_code: str = "invalid_fields") -> datetime:
    """Parse strict UTC timestamp YYYY-MM-DDTHH:MM:SSZ without fractional seconds."""
    if not isinstance(value, str) or STRICT_UTC_RE.fullmatch(value) is None:
        raise ValueError(error_code)
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(error_code) from exc


def context_digest(value: Any) -> str:
    """Return SHA-256 hex digest of raw bytes or compact UTF-8 JSON (NaN forbidden)."""
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid_fields") from exc
    return hashlib.sha256(encoded).hexdigest()


def record_revision(
    record_id: str,
    raw_md_digest: str,
    state_digest: str,
    version_snapshot_hashes: Sequence[Any] = (),
) -> str:
    """Compute domain-separated context-record-v1 revision hash."""
    return context_digest([
        "context-record-v1",
        record_id,
        raw_md_digest,
        state_digest,
        list(version_snapshot_hashes),
    ])


def registry_revision(
    root: str | Path,
    generation: str,
    enabled: bool,
    proposals: bool,
    records: Mapping[str, tuple[str, str]] | Sequence[tuple[str, str, str]],
) -> str:
    """Compute domain-separated context-registry-v1 revision hash."""
    if isinstance(records, Mapping):
        rows = sorted([rec_id, rev, status] for rec_id, (rev, status) in records.items())
    else:
        rows = sorted([rec_id, rev, status] for rec_id, rev, status in records)
    return context_digest([
        "context-registry-v1",
        str(root),
        generation,
        enabled,
        proposals,
        rows,
    ])


def proposal_evidence_fingerprint(
    affected_source_records: Sequence[Any],
    affected_binding_records: Sequence[Any],
    resolved_target_chains: Sequence[Any],
) -> str:
    """Compute domain-separated context-proposal-evidence-v1 hash (excludes generation and proposal)."""
    return context_digest([
        "context-proposal-evidence-v1",
        list(affected_source_records),
        list(affected_binding_records),
        list(resolved_target_chains),
    ])


def proposal_preview_revision(
    reg_revision: str,
    normalized_change: Mapping[str, Any],
    evidence_fingerprint: str,
) -> str:
    """Compute domain-separated context-proposal-preview-v1 revision hash."""
    return context_digest([
        "context-proposal-preview-v1",
        reg_revision,
        dict(normalized_change),
        evidence_fingerprint,
    ])


def selection_query_revision(
    root: str | Path,
    generation: str,
    enabled: bool,
    proposals: bool,
    resolved_chain_revisions: Sequence[Any],
    query_fields: Mapping[str, Any],
    applicable_records: Sequence[Any],
    expiry_boundary: Sequence[Any] = (),
) -> str:
    """Compute domain-separated context-query-v1 revision hash."""
    raw_skips = query_fields.get("skipSkillIds") or []
    norm_query = {
        "target": query_fields["target"],
        "operation": query_fields["operation"],
        "audience": query_fields["audience"],
        "purpose": query_fields["purpose"],
        "withoutPersonalization": bool(query_fields.get("withoutPersonalization", False)),
        "skipSkillIds": sorted(set(str(s) for s in raw_skips)),
    }
    return context_digest([
        "context-query-v1",
        str(root),
        generation,
        enabled,
        proposals,
        list(resolved_chain_revisions),
        norm_query,
        [list(applicable_records), list(expiry_boundary)],
    ])


def validate_uuidv4(value: Any) -> str:
    """Validate lowercase UUIDv4 string."""
    if not isinstance(value, str) or UUIDV4_LOWER_RE.fullmatch(value) is None:
        raise ValueError("invalid_fields")
    try:
        parsed = uuid.UUID(value, version=4)
    except ValueError as exc:
        raise ValueError("invalid_fields") from exc
    if str(parsed) != value:
        raise ValueError("invalid_fields")
    return value


def validate_hex64(value: Any, *, error_code: str = "invalid_fields") -> str:
    """Validate 64-char lowercase hexadecimal digest/revision string."""
    if not isinstance(value, str) or HEX64_RE.fullmatch(value) is None:
        raise ValueError(error_code)
    return value


def _check_single_line(value: Any, *, max_len: int, error_code: str = "invalid_fields", require_trimmed: bool = False) -> str:
    if not isinstance(value, str) or not value or not value.strip() or len(value) > max_len:
        raise ValueError(error_code)
    if _CONTROL_CHARS_RE.search(value) is not None or value.splitlines() != [value]:
        raise ValueError(error_code)
    if require_trimmed and value != value.strip():
        raise ValueError(error_code)
    return value


def validate_title(value: Any) -> str:
    """Validate non-empty single-line trimmed title <= 96 chars without control chars."""
    return _check_single_line(value, max_len=MAX_TITLE_LEN, require_trimmed=True)


def validate_body(value: Any) -> str:
    """Validate non-empty UTF-8 Markdown body <= 8192 bytes without NUL, CR, controls, or trailing LF."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("invalid_fields")
    if _BODY_FORBIDDEN_CHARS_RE.search(value) is not None or "\r" in value:
        raise ValueError("invalid_fields")
    if "\u0085" in value or "\u2028" in value or "\u2029" in value:
        raise ValueError("invalid_fields")
    if value.endswith("\n"):
        raise ValueError("invalid_fields")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("invalid_fields") from exc
    if len(encoded) > MAX_BODY_BYTES:
        raise ValueError("invalid_fields")
    return value


def validate_condition(value: Any) -> str:
    """Validate non-empty single-line condition <= 240 chars without control chars."""
    return _check_single_line(value, max_len=MAX_CONDITION_LEN, require_trimmed=False)


def normalize_group_key(value: str) -> str:
    """Return NFKC + whitespace-collapsed + casefolded group comparison key."""
    return unicodedata.normalize("NFKC", " ".join(value.split())).casefold()


def validate_group(value: Any) -> str:
    """Validate explicit group (1..64 chars single-line, non-empty after NFKC collapse, not UUIDv4)."""
    text = _check_single_line(value, max_len=MAX_GROUP_LEN, require_trimmed=False)
    collapsed = unicodedata.normalize("NFKC", " ".join(text.split()))
    if not (1 <= len(collapsed) <= MAX_GROUP_LEN):
        raise ValueError("invalid_fields")
    if UUIDV4_ANY_RE.fullmatch(text.strip()) is not None or UUIDV4_ANY_RE.fullmatch(collapsed) is not None:
        raise ValueError("invalid_fields")
    return text


def validate_order(value: Any) -> int:
    """Validate binding order as strict int (not bool) in 0..999."""
    if type(value) is not int or not (0 <= value <= MAX_ORDER):
        raise ValueError("invalid_fields")
    return value


def validate_valid_until(value: Any, *, now: str | None = None, require_future: bool = False) -> str:
    """Validate strict UTC validUntil and optionally reject <= now."""
    dt = parse_strict_utc(value, error_code="invalid_fields")
    if require_future:
        ref = parse_strict_utc(now if now is not None else context_now_utc(), error_code="invalid_fields")
        if dt <= ref:
            raise ValueError("invalid_fields")
    return str(value)


def validate_operations(value: Any, *, require_sorted: bool = False) -> list[str]:
    """Validate operations as non-empty unique subset of CONTEXT_OPERATIONS or ['*']."""
    if not isinstance(value, list) or not value or any(not isinstance(op, str) for op in value):
        raise ValueError("invalid_fields")
    if value == ["*"]:
        return ["*"]
    if any(op not in _OPERATION_SET for op in value):
        raise ValueError("invalid_fields")
    if len(set(value)) != len(value):
        raise ValueError("invalid_fields")
    sorted_ops = sorted(value)
    if require_sorted and value != sorted_ops:
        raise ValueError("invalid_fields")
    return sorted_ops


def validate_target_shape(target: Any) -> dict[str, Any]:
    """Validate Target JSON shape for all 16 TargetKinds without touching the vault."""
    if not isinstance(target, Mapping):
        raise ValueError("invalid_scope")
    kind = target.get("kind")
    if not isinstance(kind, str) or kind not in _TARGET_KIND_SET:
        raise ValueError("invalid_scope")
    keys = set(target.keys())
    if kind == "vault":
        if keys != {"kind"}:
            raise ValueError("invalid_scope")
        return {"kind": "vault"}
    if kind == "source":
        if keys != {"kind", "id", "sourceKey"}:
            raise ValueError("invalid_scope")
        clean_id = _check_single_line(target["id"], max_len=MAX_TARGET_ID_LEN, error_code="invalid_scope")
        try:
            source_key = environment_notes.validate_source_key(target["sourceKey"])
        except ValueError as exc:
            raise ValueError("invalid_scope") from exc
        return {"kind": "source", "id": clean_id, "sourceKey": source_key}
    if kind == "report_template":
        if keys != {"kind", "id", "version"}:
            raise ValueError("invalid_scope")
        clean_id = _check_single_line(target["id"], max_len=MAX_TARGET_ID_LEN, error_code="invalid_scope")
        ver = target["version"]
        if type(ver) is not int or ver < 1:
            raise ValueError("invalid_scope")
        return {"kind": "report_template", "id": clean_id, "version": ver}
    if keys != {"kind", "id"}:
        raise ValueError("invalid_scope")
    clean_id = _check_single_line(target["id"], max_len=MAX_TARGET_ID_LEN, error_code="invalid_scope")
    return {"kind": kind, "id": clean_id}


def validate_skill_fields(
    data: Any,
    *,
    require_id: bool = False,
    allow_id: bool = True,
    allow_revision: bool = False,
    require_revision_with_id: bool = False,
) -> dict[str, Any]:
    """Validate skill payload fields."""
    if not isinstance(data, Mapping):
        raise ValueError("invalid_fields")
    allowed = {"title", "body"}
    if allow_id:
        allowed.add("id")
    if allow_revision:
        allowed.add("revision")
    keys = set(data.keys())
    if keys - allowed or not {"title", "body"} <= keys:
        raise ValueError("invalid_fields")
    if require_id and "id" not in keys:
        raise ValueError("invalid_fields")
    if "revision" in keys and "id" not in keys:
        raise ValueError("invalid_fields")
    if require_revision_with_id and "id" in keys and "revision" not in keys:
        raise ValueError("invalid_fields")
    out: dict[str, Any] = {
        "title": validate_title(data["title"]),
        "body": validate_body(data["body"]),
    }
    if "id" in data:
        out["id"] = validate_uuidv4(data["id"])
    if "revision" in data:
        out["revision"] = validate_hex64(data["revision"])
    return out


def validate_binding_fields(
    data: Any,
    *,
    require_skill_id: bool = True,
    allow_id: bool = False,
    allow_revision: bool = False,
    require_revision_with_id: bool = False,
    require_sorted_ops: bool = False,
    now: str | None = None,
    require_future: bool = False,
) -> dict[str, Any]:
    """Validate and normalize binding payload fields."""
    if not isinstance(data, Mapping):
        raise ValueError("invalid_fields")
    required = {"target", "operations", "match"}
    if require_skill_id:
        required.add("skillId")
    optional = {"coverage", "purpose", "order", "condition", "group", "validUntil"}
    if allow_id:
        optional.add("id")
    if allow_revision:
        optional.add("revision")
    keys = set(data.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("invalid_fields")
    if "revision" in keys and "id" not in keys:
        raise ValueError("invalid_fields")
    if require_revision_with_id and "id" in keys and "revision" not in keys:
        raise ValueError("invalid_fields")

    coverage = data.get("coverage", "self")
    purpose = data.get("purpose", "owner")
    match_mode = data.get("match")
    if coverage not in COVERAGE_VALUES or purpose not in PURPOSE_VALUES or match_mode not in MATCH_VALUES:
        raise ValueError("invalid_fields")
    order = validate_order(data["order"] if "order" in data else 100)
    ops = validate_operations(data["operations"], require_sorted=require_sorted_ops)
    target = validate_target_shape(data["target"])

    out: dict[str, Any] = {}
    if "id" in data:
        out["id"] = validate_uuidv4(data["id"])
    if "revision" in data:
        out["revision"] = validate_hex64(data["revision"])
    if require_skill_id:
        out["skillId"] = validate_uuidv4(data["skillId"])
    out["target"] = target
    out["coverage"] = coverage
    out["operations"] = ops
    out["purpose"] = purpose
    out["match"] = match_mode
    if match_mode == "always":
        if "condition" in data:
            raise ValueError("invalid_fields")
    else:
        if "condition" not in data:
            raise ValueError("invalid_fields")
        out["condition"] = validate_condition(data["condition"])
    if "group" in data:
        out["group"] = validate_group(data["group"])
    out["order"] = order
    if "validUntil" in data:
        out["validUntil"] = validate_valid_until(data["validUntil"], now=now, require_future=require_future)
    return out


def validate_proposal_change(
    change: Any,
    *,
    allow_existing_id: bool = True,
    require_record_revision: bool = True,
    now: str | None = None,
    require_future: bool = False,
) -> dict[str, Any]:
    """Validate and normalize a proposal/save change object."""
    if not isinstance(change, Mapping):
        raise ValueError("invalid_fields")
    action = change.get("action")
    if not isinstance(action, str) or action not in PROPOSAL_ACTIONS:
        raise ValueError("invalid_fields")
    keys = set(change.keys())
    if action == "save_skill":
        if keys != {"action", "skill"}:
            raise ValueError("invalid_fields")
        skill = validate_skill_fields(
            change["skill"],
            allow_id=allow_existing_id,
            allow_revision=allow_existing_id,
            require_revision_with_id=require_record_revision,
        )
        return {"action": "save_skill", "skill": skill}
    if action == "save_binding":
        if keys != {"action", "binding"}:
            raise ValueError("invalid_fields")
        binding = validate_binding_fields(
            change["binding"],
            require_skill_id=True,
            allow_id=allow_existing_id,
            allow_revision=allow_existing_id,
            require_revision_with_id=require_record_revision,
            now=now,
            require_future=require_future,
        )
        return {"action": "save_binding", "binding": binding}
    if keys != {"action", "skill", "binding"}:
        raise ValueError("invalid_fields")
    skill = validate_skill_fields(change["skill"], allow_id=False, allow_revision=False)
    binding = validate_binding_fields(
        change["binding"],
        require_skill_id=False,
        allow_id=False,
        allow_revision=False,
        now=now,
        require_future=require_future,
    )
    return {"action": "save_pair", "skill": skill, "binding": binding}
