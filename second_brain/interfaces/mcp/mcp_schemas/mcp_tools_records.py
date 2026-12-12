"""MCP tool schemas for card retrieval, writing, and lifecycle operations."""

from __future__ import annotations

from typing import Any

from ....core import api as storage


def tool_record_get() -> dict[str, Any]:
    return {
        "name": "record_get",
        "description": "Read one direction/project/note card by ID, or list matching cards.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "brief": {"type": "boolean", "default": False},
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
            "or promote selected direction desk/event items into a new project (action='promote_to_project')."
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
        },
    }
