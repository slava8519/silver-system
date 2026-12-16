"""MCP tool schemas for people, teams, and org hierarchy management and reading."""

from __future__ import annotations

from typing import Any


def tool_people_manage() -> dict[str, Any]:
    return {
        "name": "people_manage",
        "description": (
            "List/show/create/update people, verify fact evidence, correct facts, manage teams/org hierarchy, "
            "inspect org_tree/org_chain, and read or set owner context."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list",
                        "show",
                        "create",
                        "teams",
                        "team_show",
                        "team_member",
                        "team_rename",
                        "team_update",
                        "person_update",
                        "org_tree",
                        "org_chain",
                        "org_sync",
                        "owner_context",
                        "evidence",
                        "correct",
                        "review_packet",
                    ],
                },
                "id": {"type": "string"},
                "fact_id": {"type": "string"},
                "name": {"type": "string"},
                "text": {"type": "string"},
                "kind": {"type": "string", "enum": ["person", "team"], "default": "person"},
                "placement": {"type": "string", "enum": ["root", "directory", "all"]},
                "match": {"type": "string"},
                "direction": {"type": "string"},
                "team_id": {"type": "string"},
                "subtree": {"type": "boolean", "default": False},
                "leads_only": {"type": "boolean", "default": False},
                "root_id": {"type": "string"},
                "depth": {"type": "integer", "minimum": 1, "maximum": 12, "default": 3},
                "include_members": {"type": "boolean", "default": False},
                "include_inactive": {"type": "boolean", "default": False},
                "include_peers": {"type": "boolean", "default": False},
                "person": {"type": "string"},
                "present": {"type": "boolean"},
                "parent": {"type": ["string", "null"]},
                "leads": {"type": ["array", "null"], "items": {"type": "string"}},
                "group_kind": {"type": ["string", "null"], "enum": ["company", "division", "department", "team", "group", None]},
                "summary": {"type": ["string", "null"]},
                "status": {"type": ["string", "null"]},
                "role": {"type": ["string", "null"]},
                "focus": {"type": ["string", "null"]},
                "contacts": {"type": ["string", "array", "object", "null"]},
                "manager": {"type": ["string", "null"]},
                "aliases": {"type": ["array", "null"], "items": {"type": "string"}},
                "external_id": {"type": ["string", "null"]},
                "units": {"type": "array", "items": {"type": "object"}, "description": "Org units for action='org_sync' (supports unit_path, name, parent_path_or_id, group_kind, summary, aliases, external_id, status)."},
                "people": {"type": "array", "items": {"type": "object"}, "description": "People entries for action='org_sync' (name, aliases, role, focus, contacts, units, lead_of, manager, external_id, status, placement)."},
                "payload_path": {"type": "string", "description": "Absolute path to JSON containing {units, people, ...}. "
                                 "Requires Gateway approval or a standalone SECOND_BRAIN_IMPORT_DIR, even for preview."},
                "mode": {"type": "string", "enum": ["upsert", "full"], "default": "upsert"},
                "default_placement": {"type": "string", "enum": ["directory", "root"], "default": "directory"},
                "source_path": {"type": "string", "description": "Optional relative source path in Sources/Originals/ or Inbox/ for org_sync audit history."},
                "dry_run": {"type": "boolean", "default": True, "description": "Only for org_sync. Omit for all other actions."},
                "plan_hash": {"type": "string", "description": "Required SHA-256 planHash from dry_run=true when applying org_sync with dry_run=false."},
                "owner": {"type": ["string", "null"]},
                "team": {"type": ["string", "null"]},
                "revision": {"type": "string"},
                "request_id": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "personal": {"type": "boolean", "default": False},
                "history": {"type": "boolean", "default": False},
                "compact": {"type": "boolean", "default": True, "description": "Return compact citations without raw quote bloat (default true; pass false for full payload)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000,
                              "description": "UTF-8 byte budget for review_packet."},
            },
            "required": ["action"],
        },
    }


def tool_people_read() -> dict[str, Any]:
    return {
        "name": "people_read",
        "description": (
            "Read-only inspection of people directory (filterable by team/subtree/placement/status/leads_only), "
            "shared/personal facts, teams, org hierarchy tree (org_tree), reporting/escalation chain (org_chain), "
            "fact evidence, owner/team context. Use list/show for directory-only questions on every turn. "
            "review_packet also searches work and events for candidates, never proving assignment or availability. "
            "Continue all sections with offset=nextOffset."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list",
                        "show",
                        "teams",
                        "team_show",
                        "org_tree",
                        "org_chain",
                        "owner_context",
                        "evidence",
                        "review_packet",
                    ],
                },
                "id": {"type": "string"},
                "fact_id": {"type": "string"},
                "match": {"type": "string"},
                "direction": {"type": "string"},
                "person": {"type": "string"},
                "team_id": {"type": "string"},
                "subtree": {"type": "boolean", "default": False},
                "placement": {"type": "string", "enum": ["root", "directory", "all"]},
                "status": {"type": "string", "enum": ["active", "inactive", "all"], "default": "active"},
                "leads_only": {"type": "boolean", "default": False},
                "root_id": {"type": "string"},
                "depth": {"type": "integer", "minimum": 1, "maximum": 12, "default": 3},
                "include_members": {"type": "boolean", "default": False},
                "include_inactive": {"type": "boolean", "default": False},
                "include_peers": {"type": "boolean", "default": False},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "personal": {"type": "boolean", "default": False},
                "history": {"type": "boolean", "default": False},
                "compact": {"type": "boolean", "default": True, "description": "Return compact citations without raw quote bloat (default true; pass false for full payload)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
                "max_chars": {"type": "integer", "minimum": 1000, "maximum": 40000,
                              "description": "UTF-8 byte budget for review_packet."},
            },
            "required": ["action"],
        },
    }
