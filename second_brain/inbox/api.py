"""Public facade for the inbox domain."""

from __future__ import annotations

from .batch import Batch as Batch
from .capture import Capture as Capture
from .capture import CaptureTooLarge as CaptureTooLarge
from .capture import MAX_FILE_BYTES as MAX_FILE_BYTES
from .capture import MAX_TEXT_BYTES as MAX_TEXT_BYTES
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
from .inbox_chunks import prepare_chunk as prepare_chunk
from .inbox_core import BATCH_MARKER as BATCH_MARKER
from .inbox_core import EXTENSIONS as EXTENSIONS
from .routing import Routing as Routing
from .routing import parse_rule_parts as parse_rule_parts
from .routing import validate_applied_inbox_events as validate_applied_inbox_events

__all__ = [
    "BATCH_MARKER",
    "Batch",
    "Capture",
    "CaptureTooLarge",
    "DEFAULT_MAX_PAGES",
    "EXTENSIONS",
    "Inbox",
    "MAX_FILE_BYTES",
    "MAX_PAGES_LIMIT",
    "MAX_TEXT_BYTES",
    "Routing",
    "apply_chunk",
    "archive_copy_enabled",
    "archive_inbox",
    "extract_inbox_text",
    "inbox_activity",
    "is_extractable",
    "parse_rule_parts",
    "prepare_chunk",
    "read_metadata",
    "record_arrival",
    "remember_inbox_date",
    "review_lines",
    "validate_applied_inbox_events",
]
