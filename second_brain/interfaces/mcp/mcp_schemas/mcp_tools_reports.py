"""MCP tool schemas for report management and read-only inspection."""

from __future__ import annotations

from typing import Any

from ....reports import api as reports_api
from .mcp_tools_common import compact_option

REPORT_READ_ACTIONS: tuple[str, ...] = (
    "list",
    "show",
    "source",
    "templates",
    "series",
    "weekly_review",
    "period_events",
)
REPORT_CADENCES: tuple[str, ...] = tuple(
    getattr(reports_api, "CADENCES", ("daily", "weekly", "biweekly", "monthly", "quarterly", "yearly"))
)


def report_read_properties(*, read_only: bool = False) -> dict[str, Any]:
    """Shared read-side schema properties for report_read and report_manage."""
    save_schema: dict[str, Any] = (
        {"type": "boolean", "const": False, "description": "weekly_review is preview-only."}
        if read_only
        else {"type": "boolean", "default": False}
    )
    gantt_url_schema: dict[str, Any] = (
        {"type": "string", "description": "Optional Gantt link for weekly_review."}
        if read_only
        else {"type": "string"}
    )
    return {
        "id": {"type": "string"},
        "index": {"type": "integer", "minimum": 0},
        "plan_id": {"type": "string"},
        "series_id": {"type": "string"},
        "direction": {"type": "string"},
        "include_directions": {"type": "boolean", "default": True},
        "include_projects": {"type": "boolean", "default": True},
        "include_desk": {"type": "boolean", "default": False},
        "date_field": {
            "type": "string",
            "enum": ["event", "reported"],
            "default": "event",
            "description": "Filter period_events by occurrence date or verified message date.",
        },
        "template_id": {"type": "string"},
        "version": {"type": "integer", "minimum": 1},
        "status": {"type": "string", "enum": ["draft", "final", "posted"]},
        "origin": {"type": "string", "enum": ["builtin", "custom"]},
        "start": {"type": "string"},
        "end": {"type": "string"},
        "due_on": {"type": "string"},
        "brief": {"type": "boolean", "default": False},
        "timezone": {"type": "string", "default": "UTC"},
        "save": save_schema,
        "gantt_url": gantt_url_schema,
        "previous": {"type": "string"},
        "warnings_only": {"type": "boolean", "default": False},
        "compact": compact_option("omit duplicate items and raw source quotes in period_events."),
        "include_quotes": {
            "type": "boolean",
            "description": "For period_events return full groups with sources, without duplicating items. Overrides compact.",
        },
        "language": {"type": "string", "enum": ["ru", "en"]},
        "match": {"type": "string"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        "offset": {"type": "integer", "minimum": 0},
    }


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
                **report_read_properties(read_only=False),
                "template_version": {"type": "integer", "minimum": 1},
                "template_revision": {"type": "string"},
                "title": {"type": "string"},
                "audience": {"type": "string"},
                "guidance": {"type": "string"},
                "body": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "object"}},
                "cadence": {"type": "string", "enum": list(REPORT_CADENCES)},
                "as_of": {"type": "string"},
                "draft": {"type": "boolean", "default": False},
                "revision": {"type": "string"},
                "reviewed_unavailable": {"type": "array", "items": {"type": "integer"}},
                "draft_id": {"type": "string", "description": "Stage weekly_review into this draft instead of writing Reports/."},
                "generation": {"type": "integer", "minimum": 0, "description": "Expected active draft generation when draft_id is provided."},
                "request_id": {"type": "string"},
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
                    "enum": list(REPORT_READ_ACTIONS),
                },
                **report_read_properties(read_only=True),
            },
            "required": ["action"],
        },
    }
