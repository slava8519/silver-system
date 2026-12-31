"""MCP tool schemas for card retrieval, writing, and lifecycle operations."""

from __future__ import annotations

from typing import Any

from ....core import api as storage
from ...record_access import (
    DEFAULT_COMPACT_RECORD_MAX_CHARS,
    MAX_BUDGET_CHARS,
    MAX_SECTION_LEN,
    MIN_BUDGET_CHARS,
)
from .mcp_tools_common import compact_option


def tool_record_get() -> dict[str, Any]:
    return {
        "name": "record_get",
        "description": (
            "Read a direction, note or project by ID or list matching cards. For report issues use "
            "report_read (list, show, source), for tasks use plan_read. For a compact source lookup, use the exact "
            "environment/v1 note ID with source_key and optional limit and offset only. Follow nextOffset. "
            "Set compact=true (with optional max_chars, section, or line_start/line_end) for a bounded card slice with section outline."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "id": {"type": "string"},
                "source_key": {
                    "type": "string", "pattern": "^" + storage.SOURCE_KEY_PATTERN + "$", "maxLength": 96,
                    "description": (
                        "Exact declared MCP key. Returns context rows with status, verification date and file line. "
                        "These notes do not grant access. Default 5 rows, up to 8800 UTF-8 bytes per page."
                    ),
                },
                "brief": {"type": "boolean", "default": False},
                "compact": compact_option("return compact metadata, section outline, and a bounded body slice."),
                "max_chars": {
                    "type": "integer",
                    "minimum": MIN_BUDGET_CHARS,
                    "maximum": MAX_BUDGET_CHARS,
                    "description": (
                        f"UTF-8 byte limit for compact/sliced record_get "
                        f"(default {DEFAULT_COMPACT_RECORD_MAX_CHARS} when compact=true). Resume with line_start=nextStart."
                    ),
                },
                "line_start": {
                    "type": "integer", "minimum": 1,
                    "description": "1-based file line number to start reading body slice (requires id; mutually exclusive with section).",
                },
                "line_end": {
                    "type": "integer", "minimum": 1,
                    "description": "1-based file line number (inclusive) to end body slice. Requires line_start.",
                },
                "section": {
                    "type": "string", "minLength": 1, "maxLength": MAX_SECTION_LEN,
                    "description": "Heading title of a single section to read (requires id; mutually exclusive with line_start/line_end).",
                },
                "type": {"type": "string", "enum": list(storage.KINDS)},
                "direction": {"type": "string"},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
        },
    }


def tool_record_write() -> dict[str, Any]:
    return {
        "name": "record_write",
        "description": "Create or edit a direction, project, or note card with optimistic revision control.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "edit"]},
                "id": {"type": "string"},
                "revision": {"type": "string"},
                "type": {"type": "string", "enum": list(storage.KINDS)},
                "title": {"type": "string"},
                "body": {"type": "string"},
                "append": {"type": "string", "description": "Edit only: append one single-line paragraph to a plain note. Mutually exclusive with body and other fields."},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "direction": {"type": ["string", "null"]},
                "status": {"type": ["string", "null"]},
                "due": {"type": ["string", "null"]},
                "project_start": {"type": ["string", "null"]},
                "next_step": {"type": ["string", "null"]},
                "request_id": {"type": "string"},
            },
            "required": ["action"],
        },
    }


def tool_record_lifecycle() -> dict[str, Any]:
    return {
        "name": "record_lifecycle",
        "description": (
            "Find incoming references, safely archive, delete, rename cards, merge duplicate people, "
            "or promote selected direction desk/event items into a new project (action='promote_to_project'). "
            "Use read-only vault_inspect for rename_preview or delete_preview before considering an actual change. "
            "A preview cannot authorize deletion. Gateway requires separate approval."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["find_references", "archive", "delete", "rename", "merge_people", "promote_to_project"],
                },
                "id": {"type": "string"},
                "revision": {"type": "string"},
                "new_title": {"type": "string"},
                "title": {"type": "string"},
                "force": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview archive, delete, rename, merge_people or promote_to_project."},
                "keep_id": {"type": "string"},
                "merge_id": {"type": "string"},
                "keep_revision": {"type": "string"},
                "merge_revision": {"type": "string"},
                "entry_ids": {"type": "array", "items": {"type": "string"}},
                "desk_texts": {"type": "array", "items": {"type": "string"}},
                "summary": {"type": "string"},
                "status": {"type": "string"},
                "due": {"type": "string"},
                "project_start": {"type": "string"},
                "next_step": {"type": "string"},
                "close_desk_items": {"type": "boolean", "default": True},
                "request_id": {"type": "string"},
            },
            "required": ["action"],
            "if": {"properties": {"action": {"const": "delete"}}},
            "then": {"required": ["id", "revision"], "properties": {
                "id": {"pattern": r"\S"}, "revision": {"pattern": r"\S"}}},
        },
    }
