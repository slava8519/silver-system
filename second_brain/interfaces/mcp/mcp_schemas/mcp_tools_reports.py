"""MCP tool schemas for report management and read-only inspection."""

from __future__ import annotations

from typing import Any


def tool_report_manage() -> dict[str, Any]:
    return {
        "name": "report_manage",
        "description": "List, inspect, verify sources, save, edit, and finalize reports, templates, recurring series, and weekly reviews.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "show", "source", "save", "edit", "finalize", "templates", "series", "weekly_review", "period_events"],
                },
                "id": {"type": "string"},
                "index": {"type": "integer", "minimum": 0},
                "plan_id": {"type": "string"},
                "series_id": {"type": "string"},
                "direction": {"type": "string"},
                "include_directions": {"type": "boolean", "default": True},
                "include_projects": {"type": "boolean", "default": True},
                "include_desk": {"type": "boolean", "default": False},
                "date_field": {"type": "string", "enum": ["event", "reported"], "default": "event",
                               "description": "Filter period_events by occurrence date or verified message date."},
                "template_id": {"type": "string"},
                "template_version": {"type": "integer", "minimum": 1},
                "template_revision": {"type": "string"},
                "version": {"type": "integer", "minimum": 1},
                "title": {"type": "string"},
                "audience": {"type": "string"},
                "guidance": {"type": "string"},
                "body": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "object"}},
                "status": {"type": "string", "enum": ["draft", "final", "posted"]},
                "origin": {"type": "string", "enum": ["builtin", "custom"]},
                "cadence": {"type": "string", "enum": ["daily", "weekly", "biweekly", "monthly", "quarterly", "yearly"]},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "as_of": {"type": "string"},
                "due_on": {"type": "string"},
                "draft": {"type": "boolean", "default": False},
                "brief": {"type": "boolean", "default": False},
                "revision": {"type": "string"},
                "reviewed_unavailable": {"type": "array", "items": {"type": "integer"}},
                "timezone": {"type": "string", "default": "UTC"},
                "gantt_url": {"type": "string"},
                "previous": {"type": "string"},
                "save": {"type": "boolean", "default": False},
                "warnings_only": {"type": "boolean", "default": False},
                "compact": {"type": "boolean", "default": False, "description": "Return compact period_events without duplicate items/groups or raw source quotes."},
                "include_quotes": {"type": "boolean", "description": "For period_events return full groups with sources, without duplicating items. Overrides compact."},
                "language": {"type": "string", "enum": ["ru", "en"]},
                "request_id": {"type": "string"},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }


def tool_report_read() -> dict[str, Any]:
    return {
        "name": "report_read",
        "description": (
            "Read-only inspection of report issues. Use list with match for titles, show with issue id, "
            "source with issue id and zero-based index for evidence. Distinguish releaseDate from the "
            "reporting period and a source note's date. Also reads templates, recurring series, "
            "weekly review previews, and direction/project period event digests (action='period_events')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "show", "source", "templates", "series", "weekly_review", "period_events"],
                },
                "id": {"type": "string"},
                "index": {"type": "integer", "minimum": 0},
                "plan_id": {"type": "string"},
                "series_id": {"type": "string"},
                "direction": {"type": "string"},
                "include_directions": {"type": "boolean", "default": True},
                "include_projects": {"type": "boolean", "default": True},
                "include_desk": {"type": "boolean", "default": False},
                "date_field": {"type": "string", "enum": ["event", "reported"], "default": "event",
                               "description": "Filter period_events by occurrence date or verified message date."},
                "template_id": {"type": "string"},
                "version": {"type": "integer", "minimum": 1},
                "status": {"type": "string", "enum": ["draft", "final", "posted"]},
                "origin": {"type": "string", "enum": ["builtin", "custom"]},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "due_on": {"type": "string"},
                "brief": {"type": "boolean", "default": False},
                "timezone": {"type": "string", "default": "UTC"},
                "save": {"type": "boolean", "const": False, "description": "weekly_review is preview-only."},
                "gantt_url": {"type": "string", "description": "Optional Gantt link for weekly_review."},
                "previous": {"type": "string"},
                "warnings_only": {"type": "boolean", "default": False},
                "compact": {"type": "boolean", "default": True, "description": "Return compact period_events without duplicate items/groups or raw source quotes (default true; pass false for full payload)."},
                "include_quotes": {"type": "boolean", "description": "For period_events return full groups with sources, without duplicating items. Overrides compact."},
                "language": {"type": "string", "enum": ["ru", "en"]},
                "match": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }
