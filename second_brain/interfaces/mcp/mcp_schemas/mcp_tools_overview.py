"""MCP tool schemas for vault overview, search, line reading, checks, and web UI."""

from __future__ import annotations

from typing import Any

from ....personalization import api as personalization_api
from ....search import api as search
from ....vault import api as vault_api
from .mcp_tools_common import WEB_VIEWS, compact_option
from .mcp_tools_personalization import context_selection_properties


def tool_vault_overview() -> dict[str, Any]:
    return {
        "name": "vault_overview",
        "description": (
            "Vault counts, direction states, folders, map, attention with MCP status or inbox arrivals. "
            "For mode='arrivals', materials=true, choose arrival_view and optionally one exact direction_title "
            "or project_title instead of IDs. Cite verified meetingDateQuote and line directly. "
            "Read originalPath or path for extra content only, never dateSource. Check scope.complete and "
            "unknownCount. Receipt proves neither uploader nor day completeness."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["brief", "states", "arrivals", "folders", "map", "attention"],
                    "default": "brief",
                },
                "direction": {"type": "string", "description": "Filter brief, states or arrivals by direction ID."},
                "project_id": {"type": "string", "minLength": 1, "description": "Arrivals only. Intersects direction by ID."},
                "direction_title": {"type": "string", "minLength": 1, "description": "Unique direction title with arrival_view."},
                "project_title": {"type": "string", "minLength": 1, "description": "Unique project title with arrival_view."},
                "kind": {
                    "type": "string",
                    "enum": ["meeting", "report", "thread", "recipe", "image", "attachment", "other"],
                    "description": "Filter arrivals by material kind.",
                },
                "day": {"type": "string", "description": "Receipt day YYYY-MM-DD or 'undated'. Maxima span all receipt days."},
                "materials": {
                    "type": "boolean",
                    "description": "Arrivals only. Coverage precedes date filters. Archive counts are global.",
                },
                "arrival_view": {
                    "type": "string", "enum": ["table", "boundary"],
                    "description": "Requires materials=true. table lists distinct matches (selection.total) then "
                                   "unknownItems with missing dates. Follow nextOffset with unchanged filters. "
                                   "boundary requires kind=meeting without date filters and gives resume, tied "
                                   "latestMeeting and latestArrival, calendar and missing dates. Default limit 20.",
                },
                "received_from": {
                    "type": "string", "description": "First local receipt day inclusive (YYYY-MM-DD). Requires materials=true, excludes day.",
                },
                "received_to": {
                    "type": "string", "description": "Last local receipt day inclusive (YYYY-MM-DD). Requires materials=true, excludes day.",
                },
                "meeting_from": {
                    "type": "string", "description": "First meeting date inclusive (YYYY-MM-DD). Requires materials=true, kind='meeting'.",
                },
                "meeting_to": {
                    "type": "string", "description": "Last meeting date inclusive (YYYY-MM-DD). Requires materials=true, kind='meeting'.",
                },
                "resume": {
                    "type": "boolean",
                    "description": "For materials without arrival_view, add intake guidance before filters. Default limit 1. "
                                   "Repeat ifUnverified with deduplication. Use ifComplete only with separate proof of day completeness.",
                },
                "as_of": {
                    "type": "string",
                    "description": "With materials=true, mark receipt at or before this instant, e.g. 2026-05-01T10:00:00+03:00. "
                                   "receivedByCutoff is null if undated. No filtering or proof of historical knowledge.",
                },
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
    }


def tool_vault_search() -> dict[str, Any]:
    return {
        "name": "vault_search",
        "description": (
            "Unified FTS5 search across cards, tasks (including Archive/Tasks), plans (including Gantt groups), "
            "OKRs, reports, inbox, originals, and unmanaged Markdown with line-level citations. "
            "Russian stemming and ё/е folding are automatic (do not duplicate е/ё or case queries); "
            "supports uppercase OR-groups ('A B OR C D'), quoted phrases, atomic dates (23.07.26 / 2026-07-23), "
            "pagination (offset, totalMatching, truncated), per-file multi-hit lookup (path / path_prefix / hits_per_file), "
            "and automatic migration-snapshot deduplication. "
            "Working cards/notes/reports rank ahead of raw Sources/Originals/ unless scopes=['original']. "
            "For identities, roles, owner or team membership use people_read only. For distinct terms try "
            "match_mode='all' before paging broad matches. Hits are capped per file even on the last page."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keywords. Russian stemming and ё/е folding are automatic; supports uppercase OR-groups ('A B OR C D'), quoted phrases, and atomic dates (23.07.26 / 2026-07-23).",
                },
                "mode": {"type": "string", "enum": ["search"], "default": "search"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Result offset for pagination (use nextOffset when truncated=true).",
                },
                "scopes": {
                    "type": "array",
                    "items": {"type": "string", "enum": list(search.UNIFIED_SCOPES)},
                    "description": "Optional scope filter. Working cards/notes/reports rank ahead of Sources/Originals/ unless scopes=['original']; 'task' includes Archive/Tasks when history is 'include'/'only'.",
                },
                "direction": {"type": "string"},
                "directions": {"type": "array", "items": {"type": "string"}},
                "path": {
                    "type": "string",
                    "description": "Restrict search to one vault-relative file path (defaults hits_per_file to 5 to surface multiple passages in long transcripts).",
                },
                "path_prefix": {
                    "type": "string",
                    "description": "Search strictly under a literal folder prefix. _ and % are ordinary characters. Mutually exclusive with path.",
                },
                "hits_per_file": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "default": 1,
                    "description": "Maximum matching lines returned per file (1..10; default 1, or 5 when path is provided).",
                },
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
                    "description": "'any' (default) ranks all-term/branch matches first then falls back to partial matches; 'all' returns only hits matching every term of at least one OR-branch.",
                },
                "include_snapshots": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include migration/card snapshots in Sources/Originals/ that duplicate live cards (default false so scopes=['original'] returns raw transcripts and extracted attachments).",
                },
                "compact": compact_option("return query-centered snippets instead of full search hits."),
                "max_chars": {
                    "type": "integer",
                    "minimum": 1000,
                    "maximum": 40000,
                    "description": "UTF-8 byte limit for structuredContent (default 8500 when compact=true). Resume with offset=nextOffset. An undersized budget returns an error.",
                },
                "with_owner_context": {"type": "boolean", "default": False},
            },
            "required": ["query"],
        },
    }


def tool_read_lines() -> dict[str, Any]:
    char_offset = {
        "type": "integer", "minimum": 0, "default": 0,
        "description": "Resume the first rendered line at nextCharOffset (Unicode characters, including line number if enabled).",
    }
    return {
        "name": "read_lines",
        "description": (
            "Safely read 1..200 lines (1-based) from one vault Markdown/text file (path, start, end) "
            "or up to 15 excerpts (max 600 lines total across all items) in one batch call via "
            "items=[{path, start, end}]. Lines are prefixed with '<line>: ' by default (numbered=true). "
            "Use paths returned by search, cards, reports or arrivals (originalPath/path). "
            "Read .md in Directions/, Projects/, Notes/, Tasks/, Plans/, Reports/, Archive/Tasks/ "
            "and project/direction history archives. Inbox/, Sources/Originals/ and Sources/Extracted/ "
            "also allow .txt. Use people_read for people and owner context. "
            "No root pages, Sources/Arrivals/ metadata or Settings/State JSON. "
            "One invalid path rejects the entire batch. "
            "Responses stay within a UTF-8 byte budget (max_chars 1000..40000, default ~9000) to avoid output spilling "
            "and return truncated=true with nextStart when trimmed. Resume each trimmed excerpt with "
            "start=nextStart, char_offset=nextCharOffset (default 0), same end and numbered. "
            "If nextOffset is present, also repeat the original batch with offset=nextOffset for remaining items."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start": {"type": "integer", "minimum": 1},
                "end": {"type": "integer", "minimum": 1},
                "char_offset": char_offset,
                "offset": {
                    "type": "integer", "minimum": 0, "maximum": 14,
                    "description": "Batch only. Zero-based index of the first item to read. Pass nextOffset if present.",
                },
                "numbered": {
                    "type": "boolean",
                    "default": True,
                    "description": "Prefix each line with '<line>: ' for exact citation verification (default true).",
                },
                "max_chars": {
                    "type": "integer",
                    "minimum": 1000,
                    "maximum": 40000,
                    "description": "UTF-8 byte cap for structuredContent (default 9000). An undersized budget returns an error.",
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
                            "char_offset": char_offset,
                        },
                        "required": ["path", "start", "end"],
                    },
                },
            },
        },
    }


def _citations() -> dict[str, Any]:
    return {
        "type": "array",
        "description": (
            "For each citation use path + line + optional quote, or id + line + ref. "
            "Never include ref with path. Check available and quoteMatched for literal quotations."
        ),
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
    }


def tool_vault_check() -> dict[str, Any]:
    return {
        "name": "vault_check",
        "description": (
            "Verify vault integrity, batch-verify citations (action='verify_citations'), "
            "refresh summaries and histories, rebuild search indexes, initialize a vault "
            "(action='init', optional with_skills=true), "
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
                        "init",
                        "install_skills",
                        "verify_citations",
                    ],
                    "default": "check",
                },
                "snapshot": {"type": "string"},
                "links": {"type": "boolean", "default": False,
                          "description": "Check local Markdown and wiki links only. Omit snapshot."},
                "with_skills": {"type": "boolean", "default": False},
                "force": {"type": "boolean", "default": False},
                "language": {"type": "string", "enum": ["ru", "en"]},
                "citations": _citations(),
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
        },
    }


def tool_vault_inspect() -> dict[str, Any]:
    return {
        "name": "vault_inspect",
        "description": (
            "Read-only vault diagnostics: integrity checks (action='check'), batch citation verification "
            "(action='verify_citations'), incoming links (action='find_references'), "
            "operation journal reads (action='ops_list' and action='ops_show', strictly personal=false, persist=false), "
            "or draft inspection (action='draft_list', 'draft_diff', 'draft_validate', strictly personal=false, persist=false). "
            "For a read-only preview use rename_preview with id, current revision and new_title, "
            "or delete_preview with id and current revision. No other fields. These previews never apply "
            "or authorize a change. A rename result shows the projected revision."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "check",
                        "verify_citations",
                        "find_references",
                        "rename_preview",
                        "delete_preview",
                        "ops_list",
                        "ops_show",
                        "draft_list",
                        "draft_diff",
                        "draft_validate",
                    ],
                    "default": "check",
                },
                "id": {"type": "string"},
                "op_id": {"type": "string", "description": "Operation ID for action='ops_show'."},
                "draft_id": {"type": "string", "description": "Draft ID for action='draft_diff' or action='draft_validate'."},
                "generation": {"type": "integer", "minimum": 0, "description": "Optional draft generation for draft_diff or draft_validate."},
                "status": {
                    "type": "string",
                    "enum": ["open", "validated", "conflicted", "committing", "committed", "discarded"],
                    "description": "Optional status filter for action='draft_list'.",
                },
                "kind": {"type": "string", "description": "Optional scenario kind filter for action='draft_list'."},
                "diff": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include paged UTF-8 text diff for action='ops_show' when permitted.",
                },
                "persist": {
                    "type": "boolean",
                    "const": False,
                    "description": "Read-only inspection only; must be false or omitted.",
                },
                "revision": {"type": "string", "description": "Current target revision for lifecycle previews."},
                "new_title": {"type": "string", "description": "Required only for rename_preview."},
                "snapshot": {"type": "string"},
                "links": {"type": "boolean", "default": False,
                          "description": "Check local Markdown and wiki links only. Omit snapshot."},
                "citations": _citations(),
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 65536,
                    "description": "Page size (1..100 for check/ops_list/draft_list/draft_diff; up to 65536 UTF-8 bytes for ops_show diff).",
                },
                "offset": {"type": "integer", "minimum": 0},
                "diff_limit": {"type": "integer", "minimum": 1, "maximum": 65536, "description": "UTF-8 byte page size for action='draft_diff'."},
                "diff_offset": {"type": "integer", "minimum": 0, "description": "UTF-8 byte offset for action='draft_diff'."},
            },
        },
    }


def tool_draft_manage() -> dict[str, Any]:
    return {
        "name": "draft_manage",
        "description": (
            "Create, list, show, diff, validate, discard, prune, or resolve items on transactional drafts. "
            "Creating from MCP forces owner_review; committing from MCP is refused with owner_review_required "
            "(open the authorized web dashboard to review and commit)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "list", "show", "diff", "validate", "commit", "discard", "prune", "resolve_item"],
                },
                "scenario": {"type": "string", "description": "Draft scenario for action='create' (e.g. 'weekly-review')."},
                "intent": {"type": "string", "description": "Short safe intent description for action='create'."},
                "approval_mode": {"type": "string", "enum": ["owner_review", "interactive"]},
                "draft_id": {"type": "string", "description": "Draft ID."},
                "id": {"type": "string", "description": "Alias for draft_id."},
                "generation": {"type": "integer", "minimum": 0, "description": "Target draft generation."},
                "status": {"type": "string", "description": "Status filter for list or item status ('resolved'|'dismissed') for resolve_item."},
                "kind": {"type": "string", "description": "Scenario kind filter for action='list'."},
                "persist": {"type": "boolean", "default": True, "description": "Persist validation status on action='validate'."},
                "review_revision": {"type": "string", "description": "Reviewed reviewRevision for discard or commit."},
                "request_id": {"type": "string", "description": "Idempotency key for commit."},
                "confirm": {"type": "boolean", "default": False},
                "reason": {"type": "string", "description": "Optional discard reason."},
                "item_id": {"type": "string", "description": "Review item ID for action='resolve_item'."},
                "resolution": {"type": "object", "description": "Optional resolution metadata for action='resolve_item'."},
                "older_than_days": {"type": "integer", "minimum": 0, "description": "Age threshold in days for action='prune' (default 14)."},
                "apply_revision": {"type": "string", "description": "previewRevision from prune preview to delete eligible drafts."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
                "diff_limit": {"type": "integer", "minimum": 1, "maximum": 65536},
                "diff_offset": {"type": "integer", "minimum": 0},
            },
            "required": ["action"],
        },
    }


def tool_context_bundle() -> dict[str, Any]:
    min_b = vault_api.CONTEXT_BUNDLE_MIN_MAX_BYTES
    max_b = vault_api.CONTEXT_BUNDLE_MAX_MAX_BYTES
    def_b = vault_api.CONTEXT_BUNDLE_DEFAULT_MAX_BYTES
    sel = context_selection_properties(for_bundle=True)
    return {
        "name": "context_bundle",
        "description": (
            "Assemble a read-only, privacy-filtered, byte-budgeted handoff bundle for a vault target "
            f"(all {len(personalization_api.TARGET_KINDS)} TargetKinds) and operation. Never reads People/*.md or Settings/Owner.md, and never "
            "evaluates 'when' conditions automatically unless votes and selection_revision are provided. "
            f"Respects max_bytes ({min_b}..{max_b}, default {def_b}) by tail-trimming verifiedContext and setting budgetTruncated."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": sel["target"],
                "operation": sel["operation"],
                "purpose": sel["purpose"],
                "audience": sel["audience"],
                "without_personalization": sel["without_personalization"],
                "include_glossary": {"type": "boolean", "default": False},
                "skip_skill_ids": sel["skip_skill_ids"],
                "votes": sel["votes"],
                "selection_revision": sel["selection_revision"],
                "max_bytes": {
                    "type": "integer",
                    "minimum": min_b,
                    "maximum": max_b,
                    "default": def_b,
                },
                "max_chars": {
                    "type": "integer",
                    "minimum": min_b,
                    "maximum": max_b,
                },
            },
            "required": ["target", "operation"],
            "additionalProperties": False,
        },
    }


def tool_open_web() -> dict[str, Any]:
    return {
        "name": "open_web",
        "description": (
            "Start, reuse, or restart (restart=true) the local Second Brain Web UI HTTP server "
            "in the background and return a URL for the requested view (including Gantt presentation "
            "mode via present=true). For Gateway connections, use view=gateway and optionally "
            "an environment note id to filter by source keys. To open a pending review for the owner, "
            'use view="gateway", confirmation_id from Gateway and open_browser=true. Only the system '
            "browser receives the private launch link. The returned URL is for navigation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "view": {"type": "string", "enum": list(WEB_VIEWS), "default": "overview"},
                "confirmation_id": {"type": "string", "pattern": "^[0-9a-f]{24}$",
                                    "description": "Pending Gateway request ID. Use with view=gateway and no id."},
                "id": {"type": "string"},
                "present": {"type": "boolean", "default": False},
                "lang": {"type": "string", "enum": ["ru", "en"]},
                "open_browser": {"type": "boolean", "default": False},
                "restart": {"type": "boolean", "default": False},
            },
        },
    }
