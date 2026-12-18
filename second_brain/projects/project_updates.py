"""Compatibility exports for the shared project updates."""

from __future__ import annotations

from ..project_records.api import (
    load_entries_state as load_entries_state,
    validate_brief_history as validate_brief_history,
    brief_history as brief_history,
    has_brief_history as has_brief_history,
    next_brief_history as next_brief_history,
    verify_source as verify_source,
    current_brief as current_brief,
    append_field_change as append_field_change,
    archived_events as archived_events,
    read_record_updates as read_record_updates,
    load_stream_card as load_stream_card,
    read_updates as read_updates,
    validate_entry_text as validate_entry_text,
    apply_changes as apply_changes,
    prepare_inbox_update as prepare_inbox_update,
    inbox_update as inbox_update,
    write_update as write_update,
    close_desk as close_desk,
    update_source_labels as update_source_labels,
)
from ..core.project_layout import (
    COMPACT_ENTRY_MARKER as COMPACT_ENTRY_MARKER,
    ENTRY_END_MARKER as ENTRY_END_MARKER,
    ENTRY_MARKER as ENTRY_MARKER,
    SECTION_HEADINGS as SECTION_HEADINGS,
    HISTORY_MARKER as HISTORY_MARKER,
    HISTORY_TITLE as HISTORY_TITLE,
    LINKS_MARKER as LINKS_MARKER,
    SECTION_END_MARKER as SECTION_END_MARKER,
    entry_digest as entry_digest,
    parse_legacy_entry as parse_legacy_entry,
    parse_layout as parse_layout,
    make_entry_row as make_entry_row,
    scan_sections as scan_sections,
    projection as projection,
    validate_entries as validate_entries,
    validate_entry_meta as validate_entry_meta,
)
