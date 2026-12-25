"""MCP schemas for glossary lookup, search, proposal preview, receipt, and safe proposals."""

from __future__ import annotations

from typing import Any


def _request_id_schema() -> dict[str, str]:
    return {
        "type": "string",
        "description": "Random UUIDv4 identifying one glossary proposal request.",
        "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    }


def _change_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "description": (
            "Glossary change object with action 'save_term' or 'add_alias', "
            "term/aliases/definition/outputForm/question/sources/scope/scopeId or targetTermId."
        ),
    }


def tool_personalization_read() -> dict[str, Any]:
    return {
        "name": "personalization_read",
        "description": (
            "Read glossary terms and preview proposals without modifying the vault. "
            "Use action='lookup' with terms=[...] (1..50 terms) and optional direction_id, project_id, "
            "include_proposed to resolve canonical terms and aliases in one call (dataOnly=true; never guess "
            "or auto-normalize items with status='proposed'). "
            "Use action='search' to list or filter entries by query, scope, scope_id, status, limit, offset. "
            "Use action='preview' with audience and change to validate a proposal and obtain a revision. "
            "Use action='receipt' with request_id to check an uncertain proposal outcome."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["lookup", "search", "preview", "receipt"]},
                "terms": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 96},
                    "minItems": 1,
                    "maxItems": 50,
                    "description": "Lookup only. Batch of 1..50 candidate terms or aliases.",
                },
                "direction_id": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 160,
                    "description": "Lookup only. Optional verified direction ID.",
                },
                "project_id": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 160,
                    "description": "Lookup only. Optional verified project ID.",
                },
                "include_proposed": {
                    "type": "boolean",
                    "description": "Lookup only. Include unconfirmed 'proposed' candidates (default true).",
                },
                "query": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "Search only. Substring across term, aliases, and definition.",
                },
                "scope": {"type": "string", "enum": ["vault", "direction", "project"]},
                "scope_id": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 160,
                    "description": "Search only. Required for direction or project scope; omit for vault.",
                },
                "status": {"type": "string", "enum": ["active", "proposed", "archived", "all"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
                "audience": {"type": "string", "enum": ["owner", "third_party", "unknown"]},
                "change": _change_schema(),
                "request_id": _request_id_schema(),
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    }


def tool_personalization_manage() -> dict[str, Any]:
    return {
        "name": "personalization_manage",
        "description": (
            "Submit a glossary term or alias proposal to the owner's review queue (never activates directly). "
            "First preview via personalization_read(action='preview'), then repeat audience='owner', change, "
            "the preview revision, and a new UUIDv4 request_id. Only the owner can accept, merge, archive, "
            "reconcile, or forget terms in the local Web UI. If the outcome is uncertain, check "
            "personalization_read(action='receipt') before retrying."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["propose"]},
                "audience": {"type": "string", "enum": ["owner"]},
                "revision": {"type": "string", "description": "64-hex revision from personalization_read preview."},
                "request_id": _request_id_schema(),
                "change": _change_schema(),
            },
            "required": ["action", "audience", "revision", "request_id", "change"],
            "additionalProperties": False,
        },
    }
