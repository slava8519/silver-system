"""MCP tool schemas for Inbox capture, triage, chunking, and reading."""

from __future__ import annotations

from typing import Any

from ....inbox.api import DEFAULT_WINDOW_SIZE, MAX_INBOX_BUDGET, MIN_INBOX_BUDGET
from .mcp_tools_common import compact_option


def _window_fields() -> dict[str, Any]:
    return {
        "start_line": {"type": "integer", "minimum": 1},
        "window_size": {
            "type": "integer", "minimum": 1, "default": DEFAULT_WINDOW_SIZE,
            "description": "Requested lines for prepare_chunk. Increase for long transcripts. "
                           "Follow nextColumn on the same row before nextStart. A partial row requires an explicit "
                           "decision after reading the rest. Then follow the apply_chunk receipt.",
        },
        "overlap": {"type": "integer", "minimum": 0, "maximum": 10, "default": 5},
        "include_krs": {"type": "boolean", "default": True},
        "include_catalog": {
            "type": ["string", "boolean"],
            "default": "auto",
            "description": "For 'prepare_chunk': 'auto' reuses D/P/U/K catalog on subsequent windows of the same file (emitting only catalogDelta), true forces full catalog, false omits catalog.",
        },
        "compact": compact_option("shorten rules when direction is omitted."),
        "max_chars": {
            "type": "integer", "minimum": MIN_INBOX_BUDGET, "maximum": MAX_INBOX_BUDGET,
            "description": "UTF-8 byte budget for prepare_chunk/read/original (default 8800) and rules (8800 only when compact=true). "
                           "Increase with window_size or limit for larger blocks.",
        },
        "limit": {
            "type": "integer", "minimum": 1,
            "description": "Lines for read/original (follow nextStart and per-line nextColumn). "
                           "At most 100 items for other actions.",
        },
        "draft_id": {
            "type": "string",
            "description": "Optional transactional draft ID for isolated prepare_chunk/apply_chunk staging.",
        },
        "generation": {
            "type": "integer",
            "minimum": 0,
            "description": "Expected draft generation when staging with draft_id.",
        },
    }


def _list_limit() -> dict[str, Any]:
    """Only document excerpts have a byte budget in place of the item limit."""
    return {
        "if": {"properties": {"action": {"enum": ["read", "original"]}}},
        "else": {"properties": {"limit": {"maximum": 100}}},
    }


def tool_inbox_manage() -> dict[str, Any]:
    return {
        "name": "inbox_manage",
        "description": (
            "Capture text or files into Inbox (optionally running text/OCR extraction via ocr=true), "
            "extract text from images, PDF, XLSX, DOCX, PPTX, or Keynote (.key) in Inbox/, Sources/Originals/, or Sources/Attachments/ (action='extract_text'), inspect pending items/originals/triage/rules, "
            "run compact windowed triage (action='prepare_chunk' -> action='apply_chunk' with D/P/U/K aliases, exact line, and verbatim quote). "
            "Apply one event with sources, optional date_basis/reported_basis, and explicit targets. For each additional project use kind=project, id, revision, "
            "text and optional summary (project_quote is optional when project id is known, and required only when resolving a name/alias without id). "
            "List affected tasks separately. Use context + same_as for corroboration. "
            "Triage items carry triageKind ('technical' | 'owner_question'), closed reasonCode (including retryable source_pending for unfinished sibling actions/windows and terminal source_restricted for visibility/skip restrictions), retryable, retryStopped, and optional safe blockedSource/blockedBy diagnostics. "
            "Retry technical stops, resolve owner questions, save rules (with optional allow_zero_without_data) or archive. "
            "For history_apply pass the reviewed actions, preview revision and request_id. For history_undo use receipt revision."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "capture_text",
                        "capture_file",
                        "extract_text",
                        "list",
                        "new",
                        "read",
                        "original",
                        "prepare_chunk",
                        "apply_chunk",
                        "process",
                        "triage",
                        "resolve",
                        "retry",
                        "history_sources",
                        "history_preview",
                        "history_receipt",
                        "history_apply",
                        "history_undo",
                        "apply",
                        "archive",
                        "rules",
                        "save_rule",
                    ],
                },
                "text": {"type": "string"},
                "title": {"type": "string"},
                "file_path": {"type": "string", "description": "Absolute file path. Requires approval in Gateway "
                              "or a file under SECOND_BRAIN_IMPORT_DIR on a standalone server."},
                "path": {"type": "string"},
                "chunk_id": {"type": "string"},
                **_window_fields(),
                "default_context": {"type": "boolean", "default": False},
                "suggestions": {"type": "array", "items": {"type": "object"}},
                "ocr": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
                "max_pages": {"type": "integer", "minimum": 1, "maximum": 200},
                "id": {"type": "string"},
                "request_id": {"type": "string", "description": "For capture_text supply a stable key (1–128 "
                               "characters) per intended arrival. Reuse only with the same title and text."},
                "source_id": {"type": "string"},
                "clarification": {"type": "string"},
                "clarification_revision": {"type": "string"},
                "triage_id": {"type": "string"},
                "revision": {"type": ["string", "null"]},
                "include_cards": {"type": "boolean", "default": True},
                "ask": {"type": "boolean", "default": False},
                "resolved": {"type": "boolean", "default": False},
                "owner_confirmed": {"type": "boolean", "default": False},
                "reason": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "object"}},
                "change": {"type": "object"},
                "card_question": {"type": ["string", "object"]},
                "card_action": {"type": "string", "enum": ["keep", "review", "append", "brief", "forecast"]},
                "target": {"type": "string"},
                "source": {"type": "string"},
                "value": {},
                "direction": {"type": "string"},
                "person": {"type": "object"},
                "facts": {"type": "array", "items": {"type": "object"}},
                "actions": {"type": "array", "items": {"type": "object"}},
                "remaining": {
                    "type": ["boolean", "string"],
                    "description": "For 'original': true for remaining lines only. For 'process': 'queue' or 'finish'.",
                },
                "instructions": {"type": "string"},
                "project_fields": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["status", "due", "next_step", "event", "summary"]},
                },
                "direction_fields": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["event", "summary", "desk", "next_step"]},
                },
                "person_visibilities": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["shared", "personal"]},
                },
                "allow_zero_without_data": {
                    "type": "boolean",
                    "description": "For save_rule: explicitly allow 0% readiness estimates when no work data is present.",
                },
                "apply": {"type": "boolean", "default": False},
                "start": {"type": "integer", "minimum": 1},
                "column": {"type": "integer", "minimum": 1},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
            "allOf": [{"if": {"properties": {"action": {"const": "capture_text"}}},
                       "then": {"required": ["text"], "properties": {
                           "text": {"pattern": r"\S"}, "request_id": {"pattern": r"\S", "maxLength": 128}}}}],
            **_list_limit(),
        },
    }


def tool_inbox_read() -> dict[str, Any]:
    return {
        "name": "inbox_read",
        "description": (
            "Read-only inspection of Inbox items, pending queue, original excerpts, owner triage questions, "
            "history_sources (optional source_id), history_preview (actions), history_receipt (request_id), rules, and compact Local-LLM friendly windowed triage chunks (action='prepare_chunk')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "new", "read", "original", "triage", "rules", "prepare_chunk",
                             "history_sources", "history_preview", "history_receipt"],
                },
                "path": {"type": "string"},
                "request_id": {"type": "string"},
                "source_id": {"type": "string"},
                "id": {"type": "string"},
                "direction": {"type": "string"},
                "include_cards": {"type": "boolean", "default": True},
                "resolved": {"type": "boolean", "default": False},
                "actions": {"type": "array", "items": {"type": "object"}},
                "remaining": {"type": "boolean", "default": False},
                "start": {"type": "integer", "minimum": 1},
                **_window_fields(),
                "column": {"type": "integer", "minimum": 1},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
            **_list_limit(),
        },
    }
