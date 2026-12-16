"""MCP tool schemas for Inbox capture, triage, chunking, and reading."""

from __future__ import annotations

from typing import Any


def tool_inbox_manage() -> dict[str, Any]:
    return {
        "name": "inbox_manage",
        "description": (
            "Capture text or files into Inbox (optionally running text/OCR extraction via ocr=true), "
            "extract text from images, PDF, XLSX, DOCX, PPTX, or Keynote (.key) in Inbox/, Sources/Originals/, or Sources/Attachments/ (action='extract_text'), inspect pending items/originals/triage/rules, "
            "run compact windowed triage (action='prepare_chunk' -> action='apply_chunk' with D/P/U/K aliases and line+anchor), "
            "Apply events with sources and targets, retry technical stops, resolve owner questions, save rules or archive. "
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
                "start_line": {"type": "integer", "minimum": 1},
                "window_size": {"type": "integer", "minimum": 10, "maximum": 60, "default": 40},
                "overlap": {"type": "integer", "minimum": 0, "maximum": 10, "default": 5},
                "include_krs": {"type": "boolean", "default": True},
                "include_catalog": {
                    "type": ["string", "boolean"],
                    "default": "auto",
                    "description": "For 'prepare_chunk': 'auto' reuses D/P/U/K catalog on subsequent windows of the same file (emitting only catalogDelta), true forces full catalog, false omits catalog.",
                },
                "compact": {"type": "boolean", "description": "Return compact rules summaries (default true on inbox_read when direction is omitted)."},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget for prepare_chunk/read/original/rules (default ~8800 B to stay inline)."},
                "default_context": {"type": "boolean", "default": False},
                "suggestions": {"type": "array", "items": {"type": "object"}},
                "ocr": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
                "max_pages": {"type": "integer", "minimum": 1, "maximum": 200},
                "id": {"type": "string"},
                "request_id": {"type": "string"},
                "source_id": {"type": "string"},
                "clarification": {"type": "string"},
                "clarification_revision": {"type": "string"},
                "triage_id": {"type": "string"},
                "revision": {"type": ["string", "null"]},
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
                "apply": {"type": "boolean", "default": False},
                "start": {"type": "integer", "minimum": 1},
                "column": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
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
                "actions": {"type": "array", "items": {"type": "object"}},
                "remaining": {"type": "boolean", "default": False},
                "start": {"type": "integer", "minimum": 1},
                "start_line": {"type": "integer", "minimum": 1},
                "window_size": {"type": "integer", "minimum": 10, "maximum": 60, "default": 40},
                "overlap": {"type": "integer", "minimum": 0, "maximum": 10, "default": 5},
                "include_krs": {"type": "boolean", "default": True},
                "include_catalog": {
                    "type": ["string", "boolean"],
                    "default": "auto",
                    "description": "For 'prepare_chunk': 'auto' reuses D/P/U/K catalog on subsequent windows of the same file (emitting only catalogDelta), true forces full catalog, false omits catalog.",
                },
                "compact": {"type": "boolean", "description": "Return compact rules summaries (default true on inbox_read when direction is omitted)."},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000, "description": "UTF-8 byte budget for prepare_chunk/read/original/rules (default ~8800 B to stay inline)."},
                "column": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }
