"""Public facade for the inbox domain."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .batch import Batch as Batch
from .card_questions import CardQuestions as CardQuestions, parse_card_question as parse_card_question
from . import recovery_store as recovery_store
from .intake_history import (
    EVENTS as HISTORY_EVENTS, completed_steps as completed_steps, evidence_rows as evidence_rows,
    recover_fact as recover_fact, required as history_field,
)
from .capture import Capture as Capture
from .capture import CaptureTooLarge as CaptureTooLarge
from .capture import MAX_FILE_BYTES as MAX_FILE_BYTES
from .capture import MAX_TEXT_BYTES as MAX_TEXT_BYTES
from .capture import import_file as import_file
from .event_sources import event_sources as event_sources
from .event_sources import confirmed_message_basis as confirmed_message_basis
from .fragments import register_fragment_refs as register_fragment_refs
from .fragments import fragment_rows as fragment_rows, recover_fragment as recover_fragment
from .intake_history import journal as journal, validated_targets as validated_targets
from .event_sources import fragment_log as fragment_log, quotes_overlap as quotes_overlap
from .linked_history import sync_fact as sync_fact
from .event_sources import confirmed_date_basis as confirmed_date_basis
from .event_sources import calendar_witnesses as calendar_witnesses
from .event_sources import additional_event_source as additional_event_source
from .event_sources import verify_event_visibility as verify_event_visibility
from .extract_text import DEFAULT_MAX_PAGES as DEFAULT_MAX_PAGES
from .extract_text import MAX_PAGES_LIMIT as MAX_PAGES_LIMIT
from .extract_text import extract_inbox_text as extract_inbox_text
from .extract_text import is_extractable as is_extractable
from .inbox import Inbox as Inbox
from .inbox import review_lines as review_lines
from .inbox_activity import inbox_activity as inbox_activity
from .inbox_activity import read_metadata as read_metadata
from .inbox_activity import record_arrival as record_arrival
from .inbox_activity import remember_inbox_date as remember_inbox_date
from .inbox_archive import archive_copy_enabled as archive_copy_enabled
from .inbox_archive import archive_inbox as archive_inbox
from .inbox_archive import archive_target as archive_target
from . import inbox_chunks as _inbox_chunks
from .inbox_chunks import DEFAULT_WINDOW_SIZE as DEFAULT_WINDOW_SIZE
from .inbox_chunks import MAX_INBOX_BUDGET as MAX_INBOX_BUDGET
from .inbox_chunks import MIN_INBOX_BUDGET as MIN_INBOX_BUDGET
from .inbox_chunks import collect_chunk_catalog as collect_chunk_catalog
from .inbox_chunks import validate_chunk_window_args as validate_chunk_window_args
from .inbox_markers import (
    FIELD_LABELS as FIELD_LABELS,
    INBOX_CHANGE_MARKER_PREFIX as INBOX_CHANGE_MARKER_PREFIX,
    INBOX_EVENT_MARKER_PREFIX as INBOX_EVENT_MARKER_PREFIX,
    STREAM_EVENT_ACTIONS as STREAM_EVENT_ACTIONS,
    field_change_key as field_change_key,
    match_stream_event as match_stream_event,
    parse_receipt_link_marker as parse_receipt_link_marker,
    project_event_key as project_event_key,
)
from .staged_overlay import (
    StagedVaultView as StagedVaultView,
    apply_draft_chunk as apply_inbox_draft_chunk,
    check_inbox_batch_guards as check_inbox_batch_guards,
    cleanup_draft_work as cleanup_draft_work,
    prepare_draft_chunk as prepare_inbox_draft_chunk,
    verify_inbox_undo_guards as verify_inbox_undo_guards,
)
from .inbox_core import BATCH_MARKER as BATCH_MARKER
from .inbox_core import EXTENSIONS as EXTENSIONS
from .inbox_core import window_remaining as window_remaining
from .receipt_authors import clarification_authors as clarification_authors
from .receipt_authors import correct_clarification_author as correct_clarification_author
from .receipt_visibility import private_receipt_lines as private_receipt_lines, private_source_lines as private_source_lines
from .receipt_visibility import response_mask as response_mask, visible_step as visible_step
from .receipt_authors import verified_desk_event as verified_desk_event
from .receipt_routes import link_existing_route as link_existing_route
from .receipt_routes import receipt_routes as receipt_routes
from .routing import Routing as Routing
from .routing import parse_rule_parts as parse_rule_parts
from .routing import validate_applied_inbox_events as validate_applied_inbox_events


def prepare_chunk(
    root: Path | str,
    *,
    path: str | None = None,
    start_line: int | None = None,
    window_size: int = DEFAULT_WINDOW_SIZE,
    overlap: int = 5,
    direction: str | None = None,
    include_krs: bool = True,
    include_catalog: str | bool = "auto",
    max_chars: int | None = None,
    draft_id: str | None = None,
    generation: int | None = None,
    vault_binding: str = "",
) -> dict[str, Any]:
    if draft_id is None and generation is None:
        return _inbox_chunks.prepare_chunk(
            root, path=path, start_line=start_line, window_size=window_size, overlap=overlap,
            direction=direction, include_krs=include_krs, include_catalog=include_catalog, max_chars=max_chars,
        )
    if draft_id is None or generation is None:
        raise ValueError("Для черновика необходимо передать одновременно draft_id и generation.")
    return prepare_inbox_draft_chunk(
        root, draft_id=draft_id, generation=generation, vault_binding=vault_binding,
        path=path, start_line=start_line, window_size=window_size, overlap=overlap,
        direction=direction, include_krs=include_krs, include_catalog=include_catalog, max_chars=max_chars,
    )


def apply_chunk(
    root: Path | str,
    *,
    chunk_id: str,
    actions: list[dict[str, Any]],
    default_context: bool = False,
    suggestions: list[dict[str, Any]] | None = None,
    draft_id: str | None = None,
    generation: int | None = None,
    vault_binding: str = "",
) -> dict[str, Any]:
    if draft_id is None and generation is None:
        return _inbox_chunks.apply_chunk(
            root, chunk_id=chunk_id, actions=actions, default_context=default_context, suggestions=suggestions,
        )
    if draft_id is None or generation is None:
        raise ValueError("Для черновика необходимо передать одновременно draft_id и generation.")
    result = apply_inbox_draft_chunk(
        root, draft_id=draft_id, generation=generation, chunk_id=chunk_id, actions=actions,
        default_context=default_context, suggestions=suggestions, vault_binding=vault_binding,
    )
    return dict(result["response"])


__all__ = [
    "BATCH_MARKER",
    "Batch", "CardQuestions", "parse_card_question",
    "HISTORY_EVENTS", "completed_steps", "evidence_rows", "recover_fact", "history_field", "recovery_store",
    "Capture",
    "CaptureTooLarge",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_WINDOW_SIZE",
    "EXTENSIONS",
    "FIELD_LABELS",
    "INBOX_CHANGE_MARKER_PREFIX",
    "INBOX_EVENT_MARKER_PREFIX",
    "Inbox",
    "MAX_FILE_BYTES",
    "MAX_INBOX_BUDGET",
    "MAX_PAGES_LIMIT",
    "MAX_TEXT_BYTES",
    "MIN_INBOX_BUDGET",
    "Routing",
    "STREAM_EVENT_ACTIONS",
    "StagedVaultView",
    "additional_event_source",
    "apply_inbox_draft_chunk",
    "calendar_witnesses",
    "check_inbox_batch_guards",
    "cleanup_draft_work",
    "collect_chunk_catalog",
    "confirmed_date_basis", "confirmed_message_basis", "fragment_rows", "recover_fragment", "register_fragment_refs",
    "event_sources", "journal", "sync_fact", "validated_targets", "fragment_log", "quotes_overlap",
    "apply_chunk",
    "archive_copy_enabled",
    "archive_inbox",
    "archive_target",
    "clarification_authors",
    "correct_clarification_author",
    "extract_inbox_text",
    "field_change_key",
    "import_file",
    "inbox_activity",
    "is_extractable",
    "link_existing_route",
    "match_stream_event",
    "parse_receipt_link_marker",
    "parse_rule_parts",
    "prepare_chunk",
    "prepare_inbox_draft_chunk",
    "private_receipt_lines",
    "private_source_lines",
    "project_event_key",
    "response_mask",
    "visible_step",
    "read_metadata",
    "receipt_routes",
    "record_arrival",
    "remember_inbox_date",
    "review_lines",
    "validate_applied_inbox_events",
    "validate_chunk_window_args",
    "verify_event_visibility",
    "verify_inbox_undo_guards",
    "verified_desk_event",
    "window_remaining",
]
