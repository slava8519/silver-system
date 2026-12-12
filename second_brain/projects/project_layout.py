"""Compatibility exports for callers of the project record parser."""

from __future__ import annotations

from ..core.project_layout import (
    SECTION_HEADINGS as SECTION_HEADINGS,
    COMPACT_ENTRY_MARKER as COMPACT_ENTRY_MARKER,
    ENTRY_MARKER as ENTRY_MARKER,
    LINKS_MARKER as LINKS_MARKER,
    ENTRY_END_MARKER as ENTRY_END_MARKER,
    SECTION_END_MARKER as SECTION_END_MARKER,
    HISTORY_MARKER as HISTORY_MARKER,
    HISTORY_TITLE as HISTORY_TITLE,
    entry_digest as entry_digest,
    make_entry_row as make_entry_row,
    validate_entry_meta as validate_entry_meta,
    validate_entries as validate_entries,
    scan_sections as scan_sections,
    parse_legacy_entry as parse_legacy_entry,
    parse_layout as parse_layout,
    projection as projection,
)
