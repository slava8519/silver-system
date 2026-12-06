"""MCP tool JSON schemas, protocol constants, and argument validation helpers."""

from __future__ import annotations

import uuid

from . import inbox_activity, search, storage, web_language


SERVER_NAME = "second-brain"
SERVER_VERSION = "0.1.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
SERVER_INSTRUCTIONS = (
    "Use the second-brain MCP tools directly for vault search, reading lines "
    "(including batch read_lines via items=[...]), cards, inbox, people, plans, "
    "tasks, OKRs, reports, and integrity checks. "
    "Prefer read-only tools (vault_overview, vault_search, read_lines, record_get, "
    "inbox_read, people_read, plan_read, okr_read, report_read, vault_inspect) whenever "
    "inspecting or analyzing data; call *_manage, record_write, or record_lifecycle only "
    "when actually modifying the vault. "
    "Use vault_search (unified FTS5 across all scopes with section heading context, "
    "optional direction/directions filter, and optional with_owner_context) followed by "
    "read_lines or record_get to answer questions with verified line citations. "
    "Use vault_overview(mode='attention') for a single-call morning summary and MCP server status. "
    "Core vault invariants: never invent dates, progress, authorship, or citations; verify "
    "quoted source lines with read_lines or vault_inspect(action='verify_citations'); always "
    "read the current revision before writes. "
    "PRIVACY BARRIER: NEVER read People/*.md or Settings/Owner.md directly via filesystem or shell "
    "tools (read_file, cat, grep, rg) — always go through people_read (personal=false by default) "
    "or CLI `second-brain person` / `owner-context`; keep People/ personal observations private "
    "unless the owner explicitly asks for personal context. "
    "For colleagues, departments, responsibilities, or escalation chains across the company, use "
    "people_read(action='org_tree' | 'org_chain' | 'list') and vault_search(scopes=['person', 'team']). "
    "To open or restart the local Web UI in the system browser, call "
    "open_web(open_browser=true) or open_web(restart=true, open_browser=true) "
    "instead of shell commands or an embedded webview browser. "
    "If second-brain Python code was updated on disk, tell the user to restart "
    "the MCP server in the client so new modules are loaded."
)

_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_OPEN_WEB_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
_WRITE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
_DESTRUCTIVE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": False,
}
_TOOL_ANNOTATIONS = {
    "vault_overview": _READ_ONLY_ANNOTATIONS,
    "vault_search": _READ_ONLY_ANNOTATIONS,
    "read_lines": _READ_ONLY_ANNOTATIONS,
    "record_get": _READ_ONLY_ANNOTATIONS,
    "inbox_read": _READ_ONLY_ANNOTATIONS,
    "people_read": _READ_ONLY_ANNOTATIONS,
    "plan_read": _READ_ONLY_ANNOTATIONS,
    "okr_read": _READ_ONLY_ANNOTATIONS,
    "report_read": _READ_ONLY_ANNOTATIONS,
    "vault_inspect": _READ_ONLY_ANNOTATIONS,
    "record_write": _WRITE_ANNOTATIONS,
    "record_lifecycle": _DESTRUCTIVE_ANNOTATIONS,
    "inbox_manage": _WRITE_ANNOTATIONS,
    "people_manage": _WRITE_ANNOTATIONS,
    "project_updates": _WRITE_ANNOTATIONS,
    "plan_gantt": _WRITE_ANNOTATIONS,
    "task_manage": _WRITE_ANNOTATIONS,
    "okr_manage": _WRITE_ANNOTATIONS,
    "report_manage": _WRITE_ANNOTATIONS,
    "vault_check": _WRITE_ANNOTATIONS,
    "open_web": _OPEN_WEB_ANNOTATIONS,
}
_WEB_VIEWS = (
    "overview",
    "inbox",
    "activity",
    "plan",
    "project-gantt",
    "offplan-gantt",
    "okr",
    "reports",
    "records",
    "record",
    "people",
    "person",
    "map",
    "check",
)


def _require_dict(value, label="arguments"):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"Expected object for {label}.")
    return value


def _require_str(args, key):
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or invalid string parameter '{key}'.")
    return value


def _optional_str(args, key):
    if key not in args or args[key] is None:
        return None
    value = args[key]
    if not isinstance(value, str):
        raise ValueError(f"Parameter '{key}' must be a string.")
    return value


def _optional_bool(args, key, default=False):
    if key not in args or args[key] is None:
        return default
    value = args[key]
    if type(value) is not bool:
        raise ValueError(f"Parameter '{key}' must be a boolean.")
    return value


def _require_bool(args, key):
    if key not in args or type(args[key]) is not bool:
        raise ValueError(f"Missing or invalid boolean parameter '{key}'.")
    return args[key]


def _int_param(args, key, default=None, *, minimum=None, maximum=None, required=False):
    if key not in args or args[key] is None:
        if required:
            raise ValueError(f"Missing required integer parameter '{key}'.")
        return default
    value = args[key]
    if type(value) is not int:
        raise ValueError(f"Parameter '{key}' must be an integer.")
    if minimum is not None and value < minimum:
        raise ValueError(f"Parameter '{key}' must be >= {minimum}.")
    if maximum is not None and value > maximum:
        raise ValueError(f"Parameter '{key}' must be <= {maximum}.")
    return value


def _pick_id(args, *keys):
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value
    raise ValueError(f"Missing required identifier ({'/'.join(keys)}).")


def _request_id(args):
    if args.get("request_id") is None:
        return str(uuid.uuid4())
    return _require_str(args, "request_id")


def _format_error(exc, lang="ru"):
    text = str(exc) or exc.__class__.__name__
    if lang == "en":
        text = web_language.english_message(text)
    return text


def _tool_definitions():
    tools = [
        {
            "name": "vault_overview",
            "description": (
                "Inspect vault card counts, direction states, inbox arrivals, folder inventory, "
                "relation map, or actionable attention summary with MCP server status (mode='attention')."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["brief", "states", "arrivals", "folders", "map", "attention"],
                        "default": "brief",
                    },
                    "direction": {"type": "string", "description": "Filter brief or states by direction ID."},
                    "kind": {
                        "type": "string",
                        "enum": ["meeting", "report", "thread", "recipe", "image", "attachment", "other"],
                        "description": "Filter arrivals by material kind.",
                    },
                    "day": {"type": "string", "description": "Filter arrivals by YYYY-MM-DD or 'undated'."},
                    "map_action": {
                        "type": "string",
                        "enum": ["home", "search", "focus", "group", "source"],
                        "default": "home",
                        "description": "Map operation when mode='map'.",
                    },
                    "id": {"type": "string", "description": "Card or source ID for mode='map'."},
                    "group": {
                        "type": "string",
                        "enum": ["directions", "projects", "notes", "tasks", "plans", "unassigned", "broken"],
                        "description": "Relation group key when map_action='group'.",
                    },
                    "query": {"type": "string", "description": "Search or filter text for mode='map'."},
                    "line": {"type": "integer", "minimum": 1, "description": "Source line for map_action='source'."},
                    "revision": {"type": "string", "description": "Optional source revision for map_action='source'."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
            },
        },
        {
            "name": "vault_search",
            "description": (
                "Unified FTS5 search across cards, tasks (including Archive/Tasks), plans (including Gantt groups), "
                "OKRs, reports, inbox, originals, and unmanaged Markdown with line-level citations. "
                "Russian stemming and ё/е folding are automatic (do not duplicate е/ё or case queries). "
                "Working cards/notes/reports rank ahead of raw Sources/Originals/ unless scopes=['original']."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search keywords. Russian stemming and ё/е folding are automatic — pass one clean query without е/ё duplicates.",
                    },
                    "mode": {"type": "string", "enum": ["search"], "default": "search"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "scopes": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(search.UNIFIED_SCOPES)},
                        "description": "Optional scope filter. Working cards/notes/reports rank ahead of Sources/Originals/ unless scopes=['original']; 'task' includes Archive/Tasks when history is 'include'/'only'.",
                    },
                    "direction": {"type": "string"},
                    "directions": {"type": "array", "items": {"type": "string"}},
                    "history": {
                        "type": "string",
                        "enum": list(search.HISTORY_MODES),
                        "default": "exclude",
                        "description": "How to search historical sections and archives: 'exclude' (default, current content only), 'include' (both current content and history/archives in one call — use for past events/retrospectives), 'only' (history sections and archives only; excludes notes/originals/reports without history sections).",
                    },
                    "match_mode": {
                        "type": "string",
                        "enum": list(search.MATCH_MODES),
                        "default": "any",
                        "description": "'any' (default) ranks all-term matches first then falls back to partial matches; 'all' returns only hits matching every query term without partial OR fallback.",
                    },
                    "compact": {
                        "type": "boolean",
                        "default": True,
                        "description": "Clip long matched lines to ~300-char query-centered snippets to avoid response spilling (default true; pass false for full raw lines).",
                    },
                    "with_owner_context": {"type": "boolean", "default": False},
                },
                "required": ["query"],
            },
        },
        {
            "name": "read_lines",
            "description": (
                "Safely read 1..200 lines (1-based) from one vault Markdown/text file (path, start, end) "
                "or up to 15 excerpts (max 600 lines total across all items) in one batch call via "
                "items=[{path, start, end}]. Lines are prefixed with '<line>: ' by default (numbered=true)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start": {"type": "integer", "minimum": 1},
                    "end": {"type": "integer", "minimum": 1},
                    "numbered": {
                        "type": "boolean",
                        "default": True,
                        "description": "Prefix each line with '<line>: ' for exact citation verification (default true).",
                    },
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 15,
                        "description": "Batch of up to 15 excerpts; each item spans at most 200 lines and total requested lines across all items must not exceed 600.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "start": {"type": "integer", "minimum": 1},
                                "end": {"type": "integer", "minimum": 1},
                            },
                            "required": ["path", "start", "end"],
                        },
                    },
                },
            },
        },
        {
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
        },
        {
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
        },
        {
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
                    "dry_run": {"type": "boolean", "default": False},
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
        },
        {
            "name": "inbox_manage",
            "description": (
                "Capture text or files into Inbox (optionally running text/OCR extraction via ocr=true), "
                "extract text from images, PDF, XLSX, DOCX, PPTX, or Keynote (.key) in Inbox/, Sources/Originals/, or Sources/Attachments/ (action='extract_text'), inspect pending items/originals/triage/rules, "
                "run compact windowed triage (action='prepare_chunk' -> action='apply_chunk' with D/P/U/K aliases and line+anchor), "
                "process meetings or batch decisions, resolve questions, save direction rules, or archive processed items."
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
                            "apply",
                            "archive",
                            "rules",
                            "save_rule",
                        ],
                    },
                    "text": {"type": "string"},
                    "title": {"type": "string"},
                    "file_path": {"type": "string"},
                    "path": {"type": "string"},
                    "chunk_id": {"type": "string"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "window_size": {"type": "integer", "minimum": 10, "maximum": 60, "default": 40},
                    "overlap": {"type": "integer", "minimum": 0, "maximum": 10, "default": 5},
                    "include_krs": {"type": "boolean", "default": True},
                    "default_context": {"type": "boolean", "default": False},
                    "suggestions": {"type": "array", "items": {"type": "object"}},
                    "ocr": {"type": "boolean", "default": False},
                    "force": {"type": "boolean", "default": False},
                    "max_pages": {"type": "integer", "minimum": 1, "maximum": 200},
                    "id": {"type": "string"},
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
        },
        {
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
                    "payload_path": {"type": "string", "description": "Optional path to a JSON file containing {units, people, ...} for large org_sync payloads."},
                    "mode": {"type": "string", "enum": ["upsert", "full"], "default": "upsert"},
                    "default_placement": {"type": "string", "enum": ["directory", "root"], "default": "directory"},
                    "source_path": {"type": "string", "description": "Optional relative source path in Sources/Originals/ or Inbox/ for org_sync audit history."},
                    "dry_run": {"type": "boolean", "default": True},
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
                },
                "required": ["action"],
            },
        },
        {
            "name": "project_updates",
            "description": (
                "Read or write source-backed briefs, desk items («На столе»), and events for projects and directions, "
                "close desk items, or rotate history archives (quarterly for projects, monthly for directions)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write", "close_desk", "archive_history"]},
                    "id": {"type": "string"},
                    "revision": {"type": "string"},
                    "field": {"type": "string", "enum": ["brief", "desk", "event"]},
                    "text": {"type": "string"},
                    "date": {"type": "string"},
                    "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                    "accepted_manual_revision": {"type": "string"},
                    "entry_id": {"type": "string"},
                    "resolution": {"type": "string"},
                    "record_event": {"type": "boolean", "default": True},
                    "sources": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "line": {"type": "integer", "minimum": 1},
                                "quote": {"type": "string"},
                            },
                            "required": ["path", "line"],
                        },
                    },
                    "include_archived": {"type": "boolean", "default": True},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "as_of": {"type": "string"},
                    "apply": {"type": "string"},
                    "auto_archive": {"type": "boolean", "default": False},
                    "reviewed_links": {"type": ["object", "array"]},
                    "compact": {"type": "boolean", "default": False, "description": "Return compact citations without raw quote bloat on action='read'."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action", "id"],
            },
        },
        {
            "name": "plan_gantt",
            "description": (
                "List, view, create, and close plans, inspect plan tree/activity/project Gantt, "
                "manage hierarchy/scope/project membership, and review Gantt feedback."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "list",
                            "view",
                            "project_gantt",
                            "create",
                            "set_project",
                            "close_preview",
                            "close_apply",
                            "feedback",
                            "ack_feedback",
                            "tree",
                            "set_parent",
                            "set_scope",
                            "project_history",
                            "activity",
                            "unpackaged_activity",
                            "offplan_gantt",
                            "work_suggestions",
                            "close_with_cascade",
                        ],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "project_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "task_ids": {"type": "array", "items": {"type": "string"}},
                    "result_id": {"type": "string"},
                    "parent_id": {"type": ["string", "null"]},
                    "kind": {"type": "string", "enum": ["task", "key_result", "objective", "group", "project"]},
                    "target_kind": {"type": "string", "enum": ["project", "key_result", "task"]},
                    "row_id": {"type": "string"},
                    "reason": {"type": ["string", "null"]},
                    "resolution": {"type": "string", "enum": ["measured", "accepted_by_stakeholder", "cancelled"]},
                    "date": {"type": "string"},
                    "source": {"type": "object"},
                    "owner_confirmed": {"type": "boolean", "default": True},
                    "include_project": {"type": "boolean", "default": True},
                    "include_tasks": {"type": "boolean", "default": True},
                    "include_criteria": {"type": "boolean", "default": True},
                    "force_project": {"type": "boolean", "default": False},
                    "dry_run": {"type": "boolean", "default": False},
                    "title": {"type": "string"},
                    "present": {"type": "boolean"},
                    "pending": {"type": "boolean", "default": False},
                    "include_standalone": {"type": "boolean", "default": False},
                    "include_completed": {"type": "boolean", "default": False},
                    "view": {"type": "string", "enum": ["projects", "plans", "unassigned"], "default": "projects"},
                    "direction": {"type": "string"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "revision": {"type": "string"},
                    "token": {"type": "string"},
                    "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                    "request_id": {"type": "string"},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "task_manage",
            "description": "List, inspect, create, schedule, link dependencies, run forecast scenarios, update readiness, and edit Gantt details for tasks and plan summary rows.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "list",
                            "show",
                            "create",
                            "add_to_plan",
                            "schedule",
                            "dependency",
                            "scenario",
                            "readiness",
                            "gantt_edit",
                            "set_resolution",
                            "close_with_cascade",
                        ],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "task_ids": {"type": "array", "items": {"type": "string"}},
                    "title": {"type": "string"},
                    "kind": {"type": "string"},
                    "target_kind": {"type": "string", "enum": ["project", "key_result", "task"]},
                    "resolution": {"type": "string", "enum": ["measured", "accepted_by_stakeholder", "cancelled"]},
                    "include_project": {"type": "boolean", "default": True},
                    "include_tasks": {"type": "boolean", "default": True},
                    "include_criteria": {"type": "boolean", "default": True},
                    "force_project": {"type": "boolean", "default": False},
                    "dry_run": {"type": "boolean", "default": False},
                    "project": {"type": "string"},
                    "direction": {"type": "string"},
                    "due": {"type": "string"},
                    "field": {"type": "string"},
                    "value": {},
                    "text": {"type": "string"},
                    "date": {"type": ["string", "null"]},
                    "forecast": {"type": "string"},
                    "predecessor": {"type": "string"},
                    "remove": {"type": "boolean", "default": False},
                    "history": {"type": "boolean", "default": False},
                    "manual": {"type": "boolean", "default": False},
                    "changes": {"type": "boolean", "default": False},
                    "work_events": {"type": "boolean", "default": False},
                    "revision": {"type": "string"},
                    "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                    "reason": {"type": "string"},
                    "source": {"type": "object"},
                    "sources": {"type": "array", "items": {"type": "object"}},
                    "owner_confirmed": {"type": "boolean", "default": False},
                    "count": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
                    "entry_id": {"type": "string"},
                    "accepted_manual_revision": {"type": "string"},
                    "review_on": {"type": "string"},
                    "candidates": {"type": "boolean", "default": False},
                    "request_id": {"type": "string"},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "okr_manage",
            "description": (
                "Manage objectives, key results, initiatives, task/project links, wording, "
                "criteria, measurements, weights, and weighted OKR progress."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "board",
                            "list",
                            "show",
                            "create_objective",
                            "create_kr",
                            "link",
                            "unlink",
                            "measure",
                            "weight",
                            "progress",
                            "assign",
                            "context_project",
                            "rename",
                            "create_initiative",
                            "criterion_show",
                            "criterion_add",
                            "criterion_target",
                            "criterion_measure",
                            "criterion_weight",
                            "criterion_resolve",
                            "close_with_cascade",
                            "unpackaged_activity",
                            "work_suggestions",
                        ],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "objective_id": {"type": "string"},
                    "result_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "task_ids": {"type": "array", "items": {"type": "string"}},
                    "project_id": {"type": "string"},
                    "criterion_id": {"type": "string"},
                    "direction": {"type": "string"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "title": {"type": "string"},
                    "objective": {"type": "string"},
                    "kind": {"type": "string"},
                    "target_kind": {"type": "string", "enum": ["project", "key_result", "task"]},
                    "resolution": {"type": "string", "enum": ["measured", "accepted_by_stakeholder", "cancelled"]},
                    "reason": {"type": "string"},
                    "owner_confirmed": {"type": "boolean", "default": True},
                    "include_project": {"type": "boolean", "default": True},
                    "include_tasks": {"type": "boolean", "default": True},
                    "include_criteria": {"type": "boolean", "default": True},
                    "force_project": {"type": "boolean", "default": False},
                    "dry_run": {"type": "boolean", "default": False},
                    "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                    "present": {"type": "boolean"},
                    "primary": {"type": "boolean", "default": False},
                    "operator": {"type": "string", "enum": ["<=", ">=", "="]},
                    "unit": {"type": "string"},
                    "target": {},
                    "value": {},
                    "weight": {},
                    "baseline": {"type": ["boolean", "object"]},
                    "date": {"type": "string"},
                    "source": {"type": "object"},
                    "revision": {"type": "string"},
                    "request_id": {"type": "string"},
                    "view": {"type": "string", "enum": ["objectives", "results", "tasks", "gaps"]},
                    "section": {"type": "string", "enum": ["tasks", "history", "criteria", "projects"]},
                    "history": {"type": "string", "enum": ["measurements", "baselines", "targets", "resolutions"]},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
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
                    "compact": {"type": "boolean", "default": True, "description": "Return compact period_events without duplicate items/groups or raw source quotes (default true; pass false for full payload)."},
                    "language": {"type": "string", "enum": ["ru", "en"]},
                    "request_id": {"type": "string"},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "vault_check",
            "description": (
                "Verify vault integrity, batch-verify citations (action='verify_citations'), "
                "refresh summaries and histories, rebuild search indexes, migrate legacy Markdown "
                "comment state to Settings/State/, initialize a vault (action='init', optional with_skills=true), "
                "or install/update bundled skills (action='install_skills')."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "check",
                            "refresh_all",
                            "rebuild",
                            "migrate_state",
                            "init",
                            "install_skills",
                            "verify_citations",
                        ],
                        "default": "check",
                    },
                    "snapshot": {"type": "string"},
                    "apply": {"type": "boolean", "default": False},
                    "strip_markdown": {"type": "boolean", "default": False},
                    "rebind_citations": {"type": "boolean", "default": True},
                    "with_skills": {"type": "boolean", "default": False},
                    "force": {"type": "boolean", "default": False},
                    "language": {"type": "string", "enum": ["ru", "en"]},
                    "citations": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "ref": {"type": "string"},
                                "section": {"type": "string"},
                                "archivePlan": {"type": "string"},
                                "path": {"type": "string"},
                                "line": {"type": "integer", "minimum": 1},
                                "quote": {"type": "string"},
                            },
                            "required": ["line"],
                        },
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
            },
        },
        {
            "name": "inbox_read",
            "description": (
                "Read-only inspection of Inbox items, pending queue, original excerpts, owner triage questions, "
                "direction routing rules, and compact Local-LLM friendly windowed triage chunks (action='prepare_chunk')."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "new", "read", "original", "triage", "rules", "prepare_chunk"],
                    },
                    "path": {"type": "string"},
                    "source_id": {"type": "string"},
                    "id": {"type": "string"},
                    "direction": {"type": "string"},
                    "remaining": {"type": "boolean", "default": False},
                    "start": {"type": "integer", "minimum": 1},
                    "start_line": {"type": "integer", "minimum": 1},
                    "window_size": {"type": "integer", "minimum": 10, "maximum": 60, "default": 40},
                    "overlap": {"type": "integer", "minimum": 0, "maximum": 10, "default": 5},
                    "include_krs": {"type": "boolean", "default": True},
                    "column": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "people_read",
            "description": (
                "Read-only inspection of people directory (filterable by team/subtree/placement/status/leads_only), "
                "shared/personal facts, teams, org hierarchy tree (org_tree), reporting/escalation chain (org_chain), "
                "fact evidence, owner/team context, and consolidated person review packets (review_packet)."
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
                },
                "required": ["action"],
            },
        },
        {
            "name": "plan_read",
            "description": (
                "Read-only inspection of plans, Gantt views, project Gantt, off-plan (non-OKR) projects Gantt, "
                "plan tree/activity/history, unpackaged direction activity outside OKRs, project/OKR link suggestions, "
                "pending Gantt feedback, tasks, readiness summaries, forecast scenario previews, and project/direction updates. "
                "When plan_id/id is omitted and exactly one active plan exists, it is selected automatically. "
                "Responses default to compact=true (pass compact=false for full raw Web-UI/quote payloads)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "list",
                            "view",
                            "project_gantt",
                            "offplan_gantt",
                            "feedback",
                            "tree",
                            "project_history",
                            "activity",
                            "unpackaged_activity",
                            "work_suggestions",
                            "task_list",
                            "task_show",
                            "task_scenario",
                            "task_readiness",
                            "project_updates",
                        ],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "project_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "kind": {"type": "string"},
                    "view": {"type": "string", "enum": ["projects", "plans", "unassigned"], "default": "projects"},
                    "direction": {"type": "string"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "pending": {"type": "boolean", "default": False},
                    "history": {"type": "boolean", "default": False},
                    "manual": {"type": "boolean", "default": False},
                    "changes": {"type": "boolean", "default": False},
                    "work_events": {"type": "boolean", "default": False},
                    "include_archived": {"type": "boolean", "default": True},
                    "include_standalone": {"type": "boolean", "default": False},
                    "include_completed": {"type": "boolean", "default": False},
                    "forecast": {"type": "string"},
                    "review_on": {"type": "string"},
                    "candidates": {"type": "boolean", "default": False},
                    "compact": {"type": "boolean", "default": True, "description": "Return compact payloads without heavy embedded quotes/Web-UI trees (default true; pass false for full payload)."},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "okr_read",
            "description": (
                "Read-only inspection of OKR boards, objectives, key results (action='show' accepts either a KR ID or an Objective ID), "
                "criteria, weighted OKR progress, unpackaged activity outside OKR key results (action='unpackaged_activity'; start/end optional), "
                "and suggestions for off-plan projects or extra KR initiatives (action='work_suggestions'). "
                "When plan_id/id is omitted on board/progress and exactly one active plan exists, it is selected automatically. "
                "Responses default to compact=true (pass compact=false for full raw payloads)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["board", "list", "show", "progress", "criterion_show", "unpackaged_activity", "work_suggestions"],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "objective_id": {"type": "string"},
                    "result_id": {"type": "string"},
                    "criterion_id": {"type": "string"},
                    "direction": {"type": "string"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "view": {"type": "string", "enum": ["objectives", "results", "tasks", "gaps"]},
                    "section": {"type": "string", "enum": ["tasks", "history", "criteria", "projects"]},
                    "history": {"type": "string", "enum": ["measurements", "baselines", "targets", "resolutions"]},
                    "compact": {"type": "boolean", "default": True, "description": "Return compact OKR board/show/analytics payloads (default true; pass false for full raw payload)."},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "report_read",
            "description": (
                "Read-only inspection of report issues, verified report sources, templates, recurring series, "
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
                    "template_id": {"type": "string"},
                    "version": {"type": "integer", "minimum": 1},
                    "status": {"type": "string", "enum": ["draft", "final", "posted"]},
                    "origin": {"type": "string", "enum": ["builtin", "custom"]},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                    "due_on": {"type": "string"},
                    "brief": {"type": "boolean", "default": False},
                    "timezone": {"type": "string", "default": "UTC"},
                    "previous": {"type": "string"},
                    "warnings_only": {"type": "boolean", "default": False},
                    "compact": {"type": "boolean", "default": True, "description": "Return compact period_events without duplicate items/groups or raw source quotes (default true; pass false for full payload)."},
                    "language": {"type": "string", "enum": ["ru", "en"]},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "vault_inspect",
            "description": (
                "Read-only vault diagnostics: integrity checks (action='check'), batch citation verification "
                "(action='verify_citations'), incoming card reference lookup (action='find_references'), "
                "and non-destructive state migration preview (action='migrate_state_preview')."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["check", "verify_citations", "find_references", "migrate_state_preview"],
                        "default": "check",
                    },
                    "id": {"type": "string"},
                    "snapshot": {"type": "string"},
                    "citations": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "ref": {"type": "string"},
                                "section": {"type": "string"},
                                "archivePlan": {"type": "string"},
                                "path": {"type": "string"},
                                "line": {"type": "integer", "minimum": 1},
                                "quote": {"type": "string"},
                            },
                            "required": ["line"],
                        },
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
            },
        },
        {
            "name": "open_web",
            "description": (
                "Start, reuse, or restart (restart=true) the local Second Brain Web UI HTTP server "
                "in the background and return a URL for the requested view (including Gantt presentation "
                "mode via present=true). Pass open_browser=true to open it in the system browser."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "view": {"type": "string", "enum": list(_WEB_VIEWS), "default": "overview"},
                    "id": {"type": "string"},
                    "present": {"type": "boolean", "default": False},
                    "lang": {"type": "string", "enum": ["ru", "en"]},
                    "open_browser": {"type": "boolean", "default": False},
                    "restart": {"type": "boolean", "default": False},
                },
            },
        },
    ]
    for tool in tools:
        tool["annotations"] = dict(_TOOL_ANNOTATIONS[tool["name"]])
    return tools

