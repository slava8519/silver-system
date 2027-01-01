"""Data model, constants, canonical digests, revisions, and strict validators for context skills."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import unicodedata

from ..core import environment_notes
from .primitives import (
    AUDIENCE_VALUES as AUDIENCE_VALUES,
    CONTROL_CHARS_RE as _CONTROL_CHARS_RE,
    HEX64_PATTERN as HEX64_PATTERN,
    HEX64_RE as HEX64_RE,
    MAX_RECEIPTS as MAX_RECEIPTS,
    RETENTION_DAYS as RETENTION_DAYS,
    STRICT_UTC_RE as STRICT_UTC_RE,
    UUIDV4_ANY_RE as UUIDV4_ANY_RE,
    UUIDV4_LOWER_RE as UUIDV4_LOWER_RE,
    UUIDV4_PATTERN as UUIDV4_PATTERN,
    digest_value as context_digest,
    parse_strict_utc as parse_strict_utc,
    validate_hex64 as validate_hex64,
    validate_uuidv4 as validate_uuidv4,
)


def context_now_utc() -> str:
    """Return strict UTC timestamp using module datetime for test clock patching."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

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
OPERATION_SET: frozenset[str] = frozenset(CONTEXT_OPERATIONS)
_OPERATION_SET: frozenset[str] = OPERATION_SET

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
VOTE_VALUES: tuple[str, ...] = ("yes", "no", "unclear")
MATCH_VALUES: tuple[str, ...] = ("always", "when")
LIFECYCLE_STATUSES: tuple[str, ...] = ("active", "paused", "revoked")
PROPOSAL_STATUSES: tuple[str, ...] = ("proposed", "accepted", "rejected")
PROPOSAL_ACTIONS: tuple[str, ...] = ("save_skill", "save_binding", "save_pair")
ORIGIN_VALUES: tuple[str, ...] = ("owner_entry", "agent_proposal", "owner_fork")
CHANNEL_VALUES: tuple[str, ...] = ("owner_web", "cli")
PROPOSAL_CHANNELS: tuple[str, ...] = ("cli", "mcp")
RECORD_KINDS: tuple[str, ...] = ("context_skill", "context_binding", "context_proposal")
SPEC_VERSIONS: tuple[str, ...] = ("skill-spec/v1", "skill-spec/v2")
APPROVED_VIA_VALUES: tuple[str, ...] = ("owner_web", "chat_gate_verified")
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
MAX_WHEN_NOT_LEN = 240
V2_MAX_CONDITION_LEN = 180
V2_MAX_WHEN_NOT_LEN = 180
V2_MAX_BODY_TOKENS = 500
V2_WARN_BODY_TOKENS = 350
V2_MAX_ATOMIC_RULES = 7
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

_BODY_FORBIDDEN_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def target_key(target: Mapping[str, Any]) -> tuple[Any, ...]:
    """Return a canonical hashable comparison tuple for any Target mapping."""
    kind = target.get("kind")
    if kind == "vault":
        return ("vault",)
    if kind == "source":
        return ("source", target.get("id"), target.get("sourceKey"))
    if kind == "report_template":
        return ("report_template", target.get("id"), target.get("version"))
    return (kind, target.get("id"), None)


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
    *,
    allow_interactive: bool = False,
) -> str:
    """Compute domain-separated context-registry-v1 revision hash."""
    if isinstance(records, Mapping):
        rows = sorted([rec_id, rev, status] for rec_id, (rev, status) in records.items())
    else:
        rows = sorted([rec_id, rev, status] for rec_id, rev, status in records)
    payload: list[Any] = [
        "context-registry-v1",
        str(root),
        generation,
        enabled,
        proposals,
        rows,
    ]
    if allow_interactive:
        payload.append(True)
    return context_digest(payload)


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


def validate_when_not(value: Any, *, max_len: int = MAX_WHEN_NOT_LEN) -> str:
    """Validate non-empty single-line negative trigger boundary (whenNot) without control chars."""
    return _check_single_line(value, max_len=max_len, require_trimmed=False)


def validate_spec_version(value: Any) -> str:
    """Validate skill specVersion ('skill-spec/v1' | 'skill-spec/v2')."""
    if not isinstance(value, str) or value not in SPEC_VERSIONS:
        raise ValueError("invalid_fields")
    return value


def _validate_eval_str(value: Any, *, max_len: int = 500) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        raise ValueError("invalid_fields")
    if _BODY_FORBIDDEN_CHARS_RE.search(value) is not None or "\r" in value:
        raise ValueError("invalid_fields")
    return value.strip()


def validate_eval_spec(value: Any, *, require_ab: bool = True) -> dict[str, Any]:
    """Validate external Level 3 evalSpec ({triggerTests, abScenarios}) for metadata storage."""
    if not isinstance(value, Mapping):
        raise ValueError("invalid_fields")
    keys = set(value.keys())
    allowed = {"triggerTests", "abScenarios"}
    if keys - allowed or "triggerTests" not in keys:
        raise ValueError("invalid_fields")
    raw_tt = value["triggerTests"]
    if not isinstance(raw_tt, Mapping) or set(raw_tt.keys()) != {"should", "shouldNot"}:
        raise ValueError("invalid_fields")
    should_raw, should_not_raw = raw_tt["should"], raw_tt["shouldNot"]
    if not isinstance(should_raw, list) or not isinstance(should_not_raw, list):
        raise ValueError("invalid_fields")
    if not (2 <= len(should_raw) <= 20) or not (2 <= len(should_not_raw) <= 20):
        raise ValueError("invalid_fields")
    should = [_validate_eval_str(item, max_len=400) for item in should_raw]
    should_not = [_validate_eval_str(item, max_len=400) for item in should_not_raw]
    raw_ab = value.get("abScenarios")
    if raw_ab is None:
        if require_ab:
            raise ValueError("invalid_fields")
        ab_scenarios: list[dict[str, Any]] = []
    else:
        if not isinstance(raw_ab, list) or len(raw_ab) > 10 or (require_ab and not raw_ab):
            raise ValueError("invalid_fields")
        ab_scenarios = []
        for scen in raw_ab:
            if not isinstance(scen, Mapping) or set(scen.keys()) != {"given", "when", "then", "assertions"}:
                raise ValueError("invalid_fields")
            raw_asserts = scen["assertions"]
            if not isinstance(raw_asserts, list) or not (1 <= len(raw_asserts) <= 20):
                raise ValueError("invalid_fields")
            ab_scenarios.append({
                "given": _validate_eval_str(scen["given"]),
                "when": _validate_eval_str(scen["when"]),
                "then": _validate_eval_str(scen["then"]),
                "assertions": [_validate_eval_str(a, max_len=400) for a in raw_asserts],
            })
    return {
        "triggerTests": {"should": should, "shouldNot": should_not},
        "abScenarios": ab_scenarios,
    }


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
    allowed = {"title", "body", "specVersion"}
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
    if "specVersion" in data and data["specVersion"] is not None:
        out["specVersion"] = validate_spec_version(data["specVersion"])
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
    optional = {"coverage", "purpose", "order", "condition", "whenNot", "when_not", "group", "validUntil"}
    if allow_id:
        optional.add("id")
    if allow_revision:
        optional.add("revision")
    keys = set(data.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("invalid_fields")
    if "whenNot" in keys and "when_not" in keys:
        if data["whenNot"] is not None and data["when_not"] is not None and data["whenNot"] != data["when_not"]:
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
    raw_when_not = data.get("whenNot") if data.get("whenNot") is not None else data.get("when_not")
    if match_mode == "always":
        if "condition" in data or raw_when_not is not None:
            raise ValueError("invalid_fields")
    else:
        if "condition" not in data:
            raise ValueError("invalid_fields")
        out["condition"] = validate_condition(data["condition"])
        if raw_when_not is not None:
            out["whenNot"] = validate_when_not(raw_when_not)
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
        if not {"action", "skill"} <= keys or keys - {"action", "skill", "evalSpec"}:
            raise ValueError("invalid_fields")
        skill = validate_skill_fields(
            change["skill"],
            allow_id=allow_existing_id,
            allow_revision=allow_existing_id,
            require_revision_with_id=require_record_revision,
        )
        out: dict[str, Any] = {"action": "save_skill", "skill": skill}
        if "evalSpec" in change and change["evalSpec"] is not None:
            out["evalSpec"] = validate_eval_spec(change["evalSpec"], require_ab=True)
        return out
    if action == "save_binding":
        if not {"action", "binding"} <= keys or keys - {"action", "binding", "evalSpec"}:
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
        out = {"action": "save_binding", "binding": binding}
        if "evalSpec" in change and change["evalSpec"] is not None:
            out["evalSpec"] = validate_eval_spec(change["evalSpec"], require_ab=False)
        return out
    if not {"action", "skill", "binding"} <= keys or keys - {"action", "skill", "binding", "evalSpec"}:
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
    out = {"action": "save_pair", "skill": skill, "binding": binding}
    if "evalSpec" in change and change["evalSpec"] is not None:
        out["evalSpec"] = validate_eval_spec(change["evalSpec"], require_ab=True)
    return out
