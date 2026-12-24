"""Public personalization boundary."""
from __future__ import annotations

from pathlib import Path
import re
import stat
from typing import Any, Iterable, Mapping

from ..core import storage
from .context_cards import (
    inspect_context_card as inspect_context_card,
    parse_context_card as parse_context_card,
    serialize_context_card as serialize_context_card,
)
from .context_model import (
    CONTEXT_ISSUE_CODES as CONTEXT_ISSUE_CODES,
    CONTEXT_OPERATIONS as CONTEXT_OPERATIONS,
    COVERAGE_VALUES as COVERAGE_VALUES,
    LIFECYCLE_STATUSES as LIFECYCLE_STATUSES,
    MATCH_VALUES as MATCH_VALUES,
    MAX_BODY_BYTES as MAX_BODY_BYTES,
    MAX_CANDIDATES as MAX_CANDIDATES,
    MAX_CONDITION_LEN as MAX_CONDITION_LEN,
    MAX_GROUP_LEN as MAX_GROUP_LEN,
    MAX_OPEN_PROPOSALS as MAX_OPEN_PROPOSALS,
    MAX_ORDER as MAX_ORDER,
    MAX_RECEIPTS as MAX_RECEIPTS,
    MAX_TITLE_LEN as MAX_TITLE_LEN,
    PAGE_MAX_BYTES as PAGE_MAX_BYTES,
    PAGE_MAX_ITEMS as PAGE_MAX_ITEMS,
    PROPOSAL_ACTIONS as PROPOSAL_ACTIONS,
    PROPOSAL_STATUSES as PROPOSAL_STATUSES,
    PURPOSE_VALUES as PURPOSE_VALUES,
    RESOLVE_MAX_BYTES as RESOLVE_MAX_BYTES,
    RESOLVE_MAX_SKILLS as RESOLVE_MAX_SKILLS,
    RETENTION_DAYS as RETENTION_DAYS,
    TARGET_KINDS as TARGET_KINDS,
    context_digest as context_digest,
    normalize_group_key as normalize_group_key,
    proposal_evidence_fingerprint as proposal_evidence_fingerprint,
    proposal_preview_revision as proposal_preview_revision,
    record_revision as record_revision,
    registry_revision as registry_revision,
    selection_query_revision as selection_query_revision,
    validate_binding_fields as validate_binding_fields,
    validate_body as validate_body,
    validate_condition as validate_condition,
    validate_group as validate_group,
    validate_operations as validate_operations,
    validate_order as validate_order,
    validate_proposal_change as validate_proposal_change,
    validate_skill_fields as validate_skill_fields,
    validate_target_shape as validate_target_shape,
    validate_title as validate_title,
    validate_uuidv4 as validate_uuidv4,
    validate_valid_until as validate_valid_until,
)
from .context_fast_load import load_context_selection_book as load_context_selection_book
from .context_lifecycle import (
    plan_forget as plan_forget,
    proposal_references_any as proposal_references_any,
)
from .context_proposals import (
    ScopeResolver as ScopeResolver,
    compute_proposal_evidence_fingerprint as compute_proposal_evidence_fingerprint,
    lookup_reference as context_lookup_reference,
    preview_proposal as context_preview_proposal,
    propose_change as context_propose_change,
    read_receipt as context_read_receipt,
)
from .context_repo import (
    ContextBook as ContextBook,
    ScopeChecker as ScopeChecker,
    check_context_issues as check_context_issues,
    is_context_rel_path,
    load_context,
    read_context_control_status as read_context_control_status,
)
from .context_selection import (
    context_candidates as context_candidates,
    context_resolve as context_resolve,
    context_verify as context_verify,
    validate_candidates_query as validate_candidates_query,
    validate_resolve_query as validate_resolve_query,
)
from .context_stage import approved_snapshot_card as approved_snapshot_card
from .context_transitions import (
    apply_owner_action as context_apply_owner_action,
    configure as context_configure,
    context_owner_detail_data as context_owner_detail_data,
    context_owner_proposals_data as context_owner_proposals_data,
    context_owner_view_data as context_owner_view_data,
    prepare_scope_break_changes as prepare_scope_break_changes,
)
from .model import KEYS as KEYS, VALUES as VALUES
from .model import (
    EGRESS_MODES as EGRESS_MODES,
    OPTIONAL,
    RULE,
    SCHEDULE_JOBS as SCHEDULE_JOBS,
    SCHEDULE_POLICY_PATH as SCHEDULE_POLICY_PATH,
    TOOLS,
    Row,
    context,
    digest,
    fields,
    validate_id,
    validate_rule,
    validate_schedule_policy as _validate_schedule_policy,
)
from .owner import simulate, view
from .repository import (
    FOLDERS,
    Book,
    load,
    parse_schedule_policy_bytes as _parse_schedule_policy_bytes,
    read_control,
    read_schedule_policy as _read_schedule_policy,
    write_schedule_policy as _write_schedule_policy,
)
from .selection import empty, resolve, validate_query
from .transitions import create, fresh, prune, reconcile, same_slot, valid


def load_context_book(
    root: Path,
    *,
    now: str | None = None,
    scope_checker: ScopeChecker | None = None,
    require_scopes: bool = True,
    use_lock: bool = False,
    fast: bool = False,
) -> ContextBook:
    """Load ContextBook cleanly without writing anything on empty/read-only vaults."""
    if fast:
        return load_context_selection_book(
            root,
            now=now,
            scope_checker=scope_checker,
            use_lock=use_lock,
        )
    return load_context(
        root,
        now=now,
        scope_checker=scope_checker,
        require_scopes=require_scopes,
        use_lock=use_lock,
    )


def check(root: Path, *, include_context: bool = True) -> list[str]:
    with storage.vault_lock(root, write=False):
        p5_issues: set[str] = set()
        if any((root / p).exists() or (root / p).is_symlink() for p in FOLDERS):
            p5_issues = set(load(root).issues)
        if not include_context:
            return sorted(p5_issues)
        ctx_report = check_context_issues(root, use_lock=False)
        ctx_codes = {str(item["code"]) for item in ctx_report["issues"]}
        if not ctx_report["complete"]:
            ctx_codes.add("context.damaged")
        return sorted(p5_issues | ctx_codes)


def owner_view(root: Path) -> Row:
    with storage.vault_lock(root, write=False):
        return view(load(root))


def owner_preview(root: Path, payload: Row) -> Row:
    with storage.vault_lock(root, write=False):
        return simulate(load(root), payload)


def owner_apply(root: Path, payload: Row, revision: str) -> Row:
    with storage.write_lock(root):
        book = load(root)
        if revision != book.revision():
            raise ValueError("stale_revision")
        result = simulate(book, payload)
        if result["status"] != "duplicate":
            book.publish()
        return {k: v for k, v in result.items() if k in ("id", "status", "count")} | {"revision": book.revision()}


def _proposal(data: Row, write: bool) -> Row:
    required = RULE | {"audience"} | ({"revision", "request_id"} if write else set())
    fields(data, required, OPTIONAL | {"without_personalization"})
    if data["audience"] != "owner" or type(data.get("without_personalization", False)) is not bool:
        raise ValueError("invalid_fields")
    if write:
        validate_id(data["request_id"])
        if not isinstance(data["revision"], str) or not re.fullmatch("[a-f0-9]{64}", data["revision"]):
            raise ValueError("invalid_fields")
    rule = {k: v for k, v in data.items() if k in RULE | OPTIONAL}
    validate_rule(rule, basic=True)
    return rule


def _receipt(book: Book, identifier: str, fingerprint: str | None = None) -> Row:
    gone = book.control["gone"].get(identifier)
    if gone and fresh(book, gone):
        return {"status": "gone"}
    row = book.control["receipts"].get(identifier)
    if row:
        if fingerprint and row["fingerprint"] != fingerprint:
            raise ValueError("conflict")
        return dict(status="proposed", id=row["id"], revision=row["revision"], request_id=identifier)
    return {"status": "missing"}


def _preview(book: Book, rule: Row) -> Row:
    valid(book, rule)
    current = resolve(book, context(rule))
    if any(entry["key"] == rule["key"] for entry in current["omitted"]):
        raise ValueError("conflict")
    revision = digest([book.revision(), rule])
    matches = [v for v in current["selected"] if v["key"] == rule["key"]]
    return dict(status="preview", rule=rule, revision=revision, current=matches,
                change="replace" if same_slot(book, rule, ("active", "paused")) else "add")


def _disabled(root: Path, action: str) -> bool:
    ctrl = read_control(root, storage.previous_versions(root))
    if not ctrl["generation"]:
        for folder in FOLDERS:
            base = storage.inside_vault(root, folder)
            if base.exists():
                for p in base.iterdir():
                    if p.name.startswith("."):
                        continue
                    if is_context_rel_path(p.relative_to(root)):
                        info = p.lstat()
                        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                            raise ValueError("damaged")
                        continue
                    raise ValueError("damaged")
    return not ctrl["enabled"] or action != "resolve" and not ctrl["proposals"]


def read(root: Path, payload: Row, *, available_tools: Iterable[str] = TOOLS.values()) -> Row:
    if not isinstance(payload, dict):
        raise ValueError("invalid_fields")
    data = dict(payload)
    action = data.pop("action", None)
    if action == "resolve":
        validate_query(data)
        if data["audience"] != "owner" or data.get("without_personalization"):
            return empty("disabled")
    elif action == "receipt":
        fields(data, {"request_id"})
        validate_id(data["request_id"])
    elif action == "preview":
        rule = _proposal(data, False)
        if data.get("without_personalization"):
            return {"status": "disabled"}
    else:
        raise ValueError("invalid_fields")
    with storage.vault_lock(root, write=False):
        try:
            if _disabled(root, action):
                return empty("disabled") if action == "resolve" else {"status": "disabled"}
        except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError):
            return empty("partial")
        scopes = action == "preview" or "project_id" in data or "direction_id" in data
        book = load(root, scopes=scopes)
        if book.fatal:
            return empty("partial")
        if action == "receipt":
            return _receipt(book, data["request_id"])
        if action == "preview":
            return _preview(book, rule)
        return resolve(book, data, available_tools)


def propose(root: Path, payload: Row, channel: str = "mcp") -> Row:
    if not isinstance(payload, dict) or payload.get("action") != "propose" or channel not in ("mcp", "cli"):
        raise ValueError("invalid_fields")
    data = dict(payload)
    del data["action"]
    rule = _proposal(data, True)
    if data.get("without_personalization"):
        return {"status": "disabled"}
    with storage.vault_lock(root, write=False):
        try:
            if _disabled(root, "propose"):
                return {"status": "disabled"}
        except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError):
            raise ValueError("damaged") from None
    with storage.write_lock(root):
        book = load(root)
        if book.fatal:
            raise ValueError("damaged")
        if not book.control["enabled"] or not book.control["proposals"]:
            return {"status": "disabled"}
        identifier = data["request_id"]
        fingerprint = digest(data)
        receipt = _receipt(book, identifier, fingerprint)
        if receipt["status"] != "missing":
            return receipt
        if data["revision"] != _preview(book, rule)["revision"]:
            raise ValueError("stale_revision")
        prune(book)
        reconcile(book)
        matching = [i for i in same_slot(book, rule, ("proposed",)) if i["origin"] == "agent_proposal"
                    and i["rule"] == rule]
        if len(book.control["receipts"]) >= 10000:
            raise ValueError("queue_full")
        if matching:
            item = matching[0]
        else:
            if sum(book.status(i) == "proposed" and i["origin"] == "agent_proposal"
                   for i in book.items.values()) >= 20:
                raise ValueError("queue_full")
            item = create(book, rule, "agent_proposal", "proposed", channel=channel, request_id=identifier)
        book.control["receipts"][identifier] = dict(id=item["id"], revision=book.revisions[item["id"]],
                                                     fingerprint=fingerprint)
        book.publish()
        return _receipt(book, identifier)


def validate_schedule_policy(data: Mapping[str, Any], *, strict_egress: bool = True) -> Row:
    """Validate and normalize a schedule policy dictionary."""
    return _validate_schedule_policy(data, strict_egress=strict_egress)


def validate_schedule_policy_bytes(raw: bytes, *, strict_egress: bool = True) -> Row:
    """Parse and validate raw Settings/Schedule.md bytes."""
    return _parse_schedule_policy_bytes(raw, strict_egress=strict_egress)


def read_schedule_policy(root: Path | str, *, strict: bool = False) -> Row:
    """Read Settings/Schedule.md under read lock, defaulting to fail-closed local_only."""
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        return _read_schedule_policy(vault_root, strict=strict)


def write_schedule_policy(
    root: Path | str,
    data: Mapping[str, Any],
    *,
    expected_revision: str | None = None,
) -> Row:
    """Validate and atomically write Settings/Schedule.md (owner-gated)."""
    vault_root = Path(root).expanduser().resolve()
    return _write_schedule_policy(vault_root, data, expected_revision=expected_revision)


__all__ = [
    "CONTEXT_ISSUE_CODES",
    "CONTEXT_OPERATIONS",
    "COVERAGE_VALUES",
    "ContextBook",
    "EGRESS_MODES",
    "KEYS",
    "LIFECYCLE_STATUSES",
    "MATCH_VALUES",
    "MAX_BODY_BYTES",
    "MAX_CANDIDATES",
    "MAX_CONDITION_LEN",
    "MAX_GROUP_LEN",
    "MAX_OPEN_PROPOSALS",
    "MAX_ORDER",
    "MAX_RECEIPTS",
    "MAX_TITLE_LEN",
    "PAGE_MAX_BYTES",
    "PAGE_MAX_ITEMS",
    "PROPOSAL_ACTIONS",
    "PROPOSAL_STATUSES",
    "PURPOSE_VALUES",
    "RESOLVE_MAX_BYTES",
    "RESOLVE_MAX_SKILLS",
    "RETENTION_DAYS",
    "SCHEDULE_JOBS",
    "SCHEDULE_POLICY_PATH",
    "ScopeResolver",
    "TARGET_KINDS",
    "VALUES",
    "approved_snapshot_card",
    "check",
    "check_context_issues",
    "compute_proposal_evidence_fingerprint",
    "context_apply_owner_action",
    "context_candidates",
    "context_configure",
    "context_digest",
    "context_lookup_reference",
    "context_owner_detail_data",
    "context_owner_proposals_data",
    "context_owner_view_data",
    "context_preview_proposal",
    "context_propose_change",
    "context_read_receipt",
    "context_resolve",
    "context_verify",
    "inspect_context_card",
    "load_context_book",
    "load_context_selection_book",
    "normalize_group_key",
    "owner_apply",
    "owner_preview",
    "owner_view",
    "parse_context_card",
    "plan_forget",
    "prepare_scope_break_changes",
    "proposal_evidence_fingerprint",
    "proposal_preview_revision",
    "proposal_references_any",
    "propose",
    "read",
    "read_context_control_status",
    "read_schedule_policy",
    "record_revision",
    "registry_revision",
    "selection_query_revision",
    "serialize_context_card",
    "validate_binding_fields",
    "validate_body",
    "validate_candidates_query",
    "validate_condition",
    "validate_group",
    "validate_operations",
    "validate_order",
    "validate_proposal_change",
    "validate_resolve_query",
    "validate_schedule_policy",
    "validate_schedule_policy_bytes",
    "validate_skill_fields",
    "validate_target_shape",
    "validate_title",
    "validate_uuidv4",
    "validate_valid_until",
    "write_schedule_policy",
]
