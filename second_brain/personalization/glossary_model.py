"""Data model, constants, digests, revision hashes, and re-exports for Glossary v2."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from .glossary_cards import (
    CARD_FIELD_KEYS as CARD_FIELD_KEYS,
    GLOSSARY_SCHEMA_VERSION as GLOSSARY_SCHEMA_VERSION,
    GLOSSARY_SCOPES as GLOSSARY_SCOPES,
    MAX_ALIASES as MAX_ALIASES,
    MAX_DEFINITION_LEN as MAX_DEFINITION_LEN,
    MAX_OUTPUT_FORM_LEN as MAX_OUTPUT_FORM_LEN,
    MAX_QUESTION_LEN as MAX_QUESTION_LEN,
    MAX_SCOPE_ID_LEN as MAX_SCOPE_ID_LEN,
    MAX_SOURCES as MAX_SOURCES,
    MAX_SOURCE_LEN as MAX_SOURCE_LEN,
    MAX_TERM_LEN as MAX_TERM_LEN,
    UUIDV4_LOWER_RE as UUIDV4_LOWER_RE,
    inspect_glossary_card as inspect_glossary_card,
    is_legacy_p5_glossary_card as is_legacy_p5_glossary_card,
    norm_term as norm_term,
    parse_glossary_card as parse_glossary_card,
    parse_json_strict as parse_json_strict,
    pick_alias_key as pick_alias_key,
    sanitize_card_fields as sanitize_card_fields,
    serialize_glossary_card as serialize_glossary_card,
    validate_aliases as validate_aliases,
    validate_definition as validate_definition,
    validate_output_form as validate_output_form,
    validate_question as validate_question,
    validate_scope as validate_scope,
    validate_sources as validate_sources,
    validate_term as validate_term,
    validate_term_fields as validate_term_fields,
    validate_uuidv4 as validate_uuidv4,
)
from .primitives import (
    HEX64_RE as HEX64_RE,
    MAX_RECEIPTS as MAX_RECEIPTS,
    RETENTION_DAYS as RETENTION_DAYS,
    STRICT_UTC_RE as STRICT_UTC_RE,
    digest_value as glossary_digest,
    need as _need_base,
    now_utc as glossary_now_utc,
    parse_strict_utc as parse_strict_utc,
    validate_hex64 as validate_hex64,
)

GLOSSARY_CARDS_DIR = "Settings/Glossary"
GLOSSARY_STATE_DIR = "Settings/State/preferences/glossary"
GLOSSARY_CONTROL_PATH = "Settings/State/preferences/glossary/control.json"
GLOSSARY_STATUSES: tuple[str, ...] = ("active", "proposed", "archived")
GLOSSARY_ORIGINS: tuple[str, ...] = ("owner_entry", "owner_direct", "agent_proposal", "agent_intake", "legacy_migration")
GLOSSARY_PROPOSAL_ORIGINS: tuple[str, ...] = ("owner_direct", "agent_intake", "agent_proposal")
GLOSSARY_VISIBILITIES: tuple[str, ...] = ("inbox", "backlog")
GLOSSARY_ARCHIVE_REASONS: tuple[str, ...] = (
    "owner_archived", "expired_unreviewed", "triage_rejected", "merged_into_active", "agent_triage_rejected",
)
GLOSSARY_PROPOSAL_ACTIONS: tuple[str, ...] = ("save_term", "add_alias")
GLOSSARY_OWNER_ACTIONS: tuple[str, ...] = (
    "save", "accept", "merge_alias", "archive", "restore", "reconcile", "forget", "configure",
    "bulk_archive", "bulk_defer", "archive_stale",
)
GLOSSARY_RECONCILE_MODES: tuple[str, ...] = ("accept_card", "restore_state", "rebind_scope", "archive")
GLOSSARY_EVENT_TYPES: tuple[str, ...] = (
    "created", "proposed", "accepted", "updated", "merged_alias", "archived", "restored", "reconciled", "scope_broken", "deferred",
)
GLOSSARY_CHANNELS: tuple[str, ...] = ("owner_web", "owner_cli", "agent_cli", "agent_mcp", "migration", "scheduled")

DEFAULT_INBOX_MIN_SOURCES = 2
MIN_INBOX_MIN_SOURCES = 1
MAX_INBOX_MIN_SOURCES = 5
DEFAULT_PROPOSED_TTL_DAYS = 45
MIN_PROPOSED_TTL_DAYS = 0
MAX_PROPOSED_TTL_DAYS = 3650
DEFAULT_AUTO_ARCHIVE_EXPIRED = True
DEFAULT_ALLOW_AGENT_REJECT_PROPOSED = False
MAX_BULK_ITEMS = 200

MAX_LOOKUP_TERMS, MAX_SEARCH_LIMIT, DEFAULT_SEARCH_LIMIT = 50, 100, 25
MAX_OPEN_PROPOSALS = 128


def need(ok: bool, err: str = "damaged") -> None:
    """Raise ValueError(err) when precondition ok is False."""
    _need_base(ok, err)


def scope_fingerprint(scope: str, scope_id: str | None) -> str:
    """Compute domain-separated SHA-256 fingerprint for a glossary scope."""
    return glossary_digest(["glossary-scope-v2", scope, scope_id])


def record_revision(record_id: str, md_digest: str, state_digest: str) -> str:
    """Compute domain-separated glossary-record-v2 revision hash."""
    return glossary_digest(["glossary-record-v2", record_id, md_digest, state_digest])


def registry_revision(
    root: str | Path, generation: str, enabled: bool, proposals: bool,
    records: Sequence[tuple[str, str, str]], queue: Sequence[Any] = (),
) -> str:
    """Compute domain-separated glossary-registry-v2 revision hash."""
    rows = sorted([rec_id, rev, st] for rec_id, rev, st in records)
    return glossary_digest(["glossary-registry-v2", str(root), generation, enabled, proposals, rows, list(queue)])


def proposal_preview_revision(reg_revision: str, norm_change: Mapping[str, Any], scope_fp: str) -> str:
    """Compute domain-separated glossary-preview-v2 revision hash."""
    return glossary_digest(["glossary-preview-v2", reg_revision, dict(norm_change), scope_fp])


def validate_proposal_origin(raw: Any) -> str | None:
    """Validate optional proposal origin ('owner_direct' | 'agent_intake' | 'agent_proposal')."""
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in GLOSSARY_PROPOSAL_ORIGINS:
        raise ValueError("invalid_fields")
    return raw


def validate_proposal_change(change: Any) -> dict[str, Any]:
    """Validate and normalize an agent glossary proposal change ('save_term' or 'add_alias')."""
    if not isinstance(change, Mapping):
        raise ValueError("invalid_fields")
    action = change.get("action")
    if action == "save_term":
        allowed = {"action", "term", "aliases", "definition", "outputForm", "output_form", "question", "sources", "scope", "scopeId", "scope_id", "targetTermId", "origin"}
        if set(change.keys()) - allowed:
            raise ValueError("invalid_fields")
        tid = change.get("targetTermId")
        origin = validate_proposal_origin(change.get("origin"))
        out: dict[str, Any] = {
            "action": "save_term",
            "targetTermId": None if tid is None else validate_uuidv4(tid),
            **validate_term_fields(change, allow_empty_def_with_question=True),
        }
        if origin is not None:
            out["origin"] = origin
        return out
    if action == "add_alias":
        if set(change.keys()) - {"action", "targetTermId", "aliases", "question", "sources", "origin"} or "targetTermId" not in change or "aliases" not in change:
            raise ValueError("invalid_fields")
        if not (aliases := validate_aliases(change["aliases"])):
            raise ValueError("invalid_fields")
        origin = validate_proposal_origin(change.get("origin"))
        out = {
            "action": "add_alias",
            "targetTermId": validate_uuidv4(change["targetTermId"]),
            "aliases": aliases,
            "question": validate_question(change.get("question")),
            "sources": validate_sources(change.get("sources")),
        }
        if origin is not None:
            out["origin"] = origin
        return out
    raise ValueError("invalid_fields")
