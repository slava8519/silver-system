"""Public facade for the inbox domain."""

from __future__ import annotations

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
from .inbox_chunks import apply_chunk as apply_chunk
from .inbox_chunks import DEFAULT_WINDOW_SIZE as DEFAULT_WINDOW_SIZE
from .inbox_chunks import MAX_INBOX_BUDGET as MAX_INBOX_BUDGET
from .inbox_chunks import MIN_INBOX_BUDGET as MIN_INBOX_BUDGET
from .inbox_chunks import prepare_chunk as prepare_chunk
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

__all__ = [
    "BATCH_MARKER",
    "Batch", "CardQuestions", "parse_card_question",
    "HISTORY_EVENTS", "completed_steps", "evidence_rows", "recover_fact", "history_field", "recovery_store",
    "Capture",
    "CaptureTooLarge",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_WINDOW_SIZE",
    "EXTENSIONS",
    "Inbox",
    "MAX_FILE_BYTES",
    "MAX_INBOX_BUDGET",
    "MAX_PAGES_LIMIT",
    "MAX_TEXT_BYTES",
    "MIN_INBOX_BUDGET",
    "Routing",
    "additional_event_source",
    "calendar_witnesses",
    "confirmed_date_basis", "confirmed_message_basis", "fragment_rows", "recover_fragment", "register_fragment_refs",
    "event_sources", "journal", "sync_fact", "validated_targets", "fragment_log", "quotes_overlap",
    "apply_chunk",
    "archive_copy_enabled",
    "archive_inbox",
    "clarification_authors",
    "correct_clarification_author",
    "extract_inbox_text",
    "import_file",
    "inbox_activity",
    "is_extractable",
    "link_existing_route",
    "parse_rule_parts",
    "prepare_chunk",
    "private_receipt_lines",
    "private_source_lines",
    "response_mask",
    "visible_step",
    "read_metadata",
    "receipt_routes",
    "record_arrival",
    "remember_inbox_date",
    "review_lines",
    "validate_applied_inbox_events",
    "verify_event_visibility",
    "verified_desk_event",
    "window_remaining",
]
