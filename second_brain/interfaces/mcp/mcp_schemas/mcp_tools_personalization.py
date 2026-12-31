"""MCP schemas for glossary and situational context skill lookup, selection, preview, receipt, and proposals."""

from __future__ import annotations

from typing import Any

from ....personalization import api as personalization_api


def _request_id_schema() -> dict[str, str]:
    return {
        "type": "string",
        "description": "Random UUIDv4 identifying one glossary or situational context proposal request.",
        "pattern": personalization_api.UUIDV4_PATTERN,
    }


def context_selection_properties(*, for_bundle: bool = False) -> dict[str, Any]:
    """Shared MCP schema properties for target-scoped situational context selection."""
    prefix = "" if for_bundle else "Situational context only. "
    props: dict[str, Any] = {
        "target": {
            "type": "object",
            "description": f"{prefix}Target object ({{kind, id, ...}}) across all {len(personalization_api.TARGET_KINDS)} TargetKinds.",
        },
        "operation": {
            "type": "string",
            "enum": list(personalization_api.CONTEXT_OPERATIONS),
            **({} if for_bundle else {"description": f"{prefix}Vault operation for candidate selection."}),
        },
        "purpose": {
            "type": "string",
            "enum": list(personalization_api.PURPOSE_VALUES),
            **({"default": "owner"} if for_bundle else {"description": f"{prefix}(default 'owner')."}),
        },
        "audience": {
            "type": "string",
            "enum": list(personalization_api.AUDIENCE_VALUES),
            **({"default": "owner"} if for_bundle else {}),
        },
        "without_personalization": {
            "type": "boolean",
            **({"default": False} if for_bundle else {"description": f"{prefix}Set true to disable personalization lookup."}),
        },
        "skip_skill_ids": {
            "type": "array",
            "items": {"type": "string"},
            **({} if for_bundle else {"description": f"{prefix}Optional list of UUIDv4 skill IDs to exclude."}),
        },
        "votes": {
            "type": "object",
            "additionalProperties": {"type": "string", "enum": list(personalization_api.VOTE_VALUES)},
            "description": (
                "Optional vote map {bindingId: 'yes'|'no'|'unclear'} paired strictly with selection_revision."
                if for_bundle
                else "Situational context resolve/verify only. Vote map {bindingId: 'yes'|'no'|'unclear'}."
            ),
        },
        "selection_revision": {
            "type": "string",
            "pattern": personalization_api.HEX64_PATTERN,
            "description": (
                "64-hex selectionRevision from a prior context_bundle or context_candidates call."
                if for_bundle
                else "64-hex selection query revision from context_candidates (required when offset > 0, and for context_resolve/context_verify)."
            ),
        },
    }
    return props


def _change_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "description": (
            "Proposal change object: either a glossary change ('save_term' or 'add_alias' with "
            "term/aliases/definition/outputForm/question/sources/scope/scopeId or targetTermId) "
            "or a situational skill change ('save_skill', 'save_binding', or 'save_pair' with "
            "skill/binding payloads)."
        ),
    }


def tool_personalization_read() -> dict[str, Any]:
    return {
        "name": "personalization_read",
        "description": (
            "Read glossary terms, select situational context skills, and preview proposals without modifying the vault. "
            "Glossary actions: 'lookup' (terms=[...] 1..50; dataOnly=true), 'search', 'preview', 'receipt'. "
            "Situational context actions: 'context_candidates' (target, operation, optional purpose/offset/selection_revision), "
            "'context_resolve' / 'context_verify' (with selection_revision and votes), 'context_preview' (change or lookup), "
            "and 'context_receipt' (request_id)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "lookup",
                        "search",
                        "preview",
                        "receipt",
                        "context_candidates",
                        "context_resolve",
                        "context_verify",
                        "context_preview",
                        "context_receipt",
                    ],
                },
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
                **context_selection_properties(for_bundle=False),
                "revision": {
                    "type": "string",
                    "pattern": personalization_api.HEX64_PATTERN,
                    "description": "Alias for selection_revision in context_candidates, context_resolve, and context_verify.",
                },
                "lookup": {
                    "type": "object",
                    "description": "Situational context_preview only. Reference lookup {kind, id|title}.",
                },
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
            "Submit a glossary term/alias proposal (action='propose') or situational context skill/binding "
            "proposal (action='context_propose') to the owner's review queue (never activates directly). "
            "First preview via personalization_read(action='preview' or 'context_preview'), then repeat "
            "audience='owner', change, the preview revision, and a new UUIDv4 request_id. Only the owner "
            "can accept, reject, save, configure, pause, resume, revoke, restore, reconcile, or forget "
            "records in the local Web UI."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["propose", "context_propose"]},
                "audience": {"type": "string", "enum": ["owner"]},
                "revision": {"type": "string", "description": "64-hex revision from personalization_read preview or context_preview."},
                "request_id": _request_id_schema(),
                "change": _change_schema(),
                "without_personalization": {
                    "type": "boolean",
                    "description": "Optional flag for action='context_propose' (default false).",
                },
            },
            "required": ["action", "audience", "revision", "request_id", "change"],
            "additionalProperties": False,
        },
    }
