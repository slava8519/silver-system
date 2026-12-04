"""Stdio JSON-RPC 2.0 MCP server for a Second Brain Markdown vault."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace
from urllib.parse import quote
import uuid
import webbrowser

from . import (
    batch,
    brief,
    capture,
    cycles,
    dependencies,
    direction_overview,
    gantt,
    gantt_feedback,
    gantt_groups,
    history_archive,
    inbox,
    inbox_activity,
    inbox_archive,
    intake_cli,
    lifecycle,
    okr,
    okr_cli,
    okr_progress,
    okr_progress_cli,
    people,
    plan_dates,
    plan_readiness,
    planning,
    project_gantt,
    project_membership,
    project_updates,
    query as vault_query,
    refresh,
    report_cli,
    reports,
    routing,
    schedule,
    search,
    search_index,
    storage,
    teams,
    vault_check as vault_check_mod,
    web_language,
    webserver,
    weekly_report,
    workspace,
)

SERVER_NAME = "second-brain"
SERVER_VERSION = "0.1.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
_WEB_VIEWS = (
    "overview",
    "inbox",
    "activity",
    "plan",
    "project-gantt",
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


def _format_error(exc, lang="ru"):
    text = str(exc) or exc.__class__.__name__
    if lang == "en":
        text = web_language.english_message(text)
    return text


def _tool_definitions():
    return [
        {
            "name": "vault_overview",
            "description": "Inspect vault card counts, direction states, inbox arrivals, or folder inventory.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "enum": ["brief", "states", "arrivals", "folders"], "default": "brief"},
                    "direction": {"type": "string", "description": "Filter brief or states by direction ID."},
                    "kind": {
                        "type": "string",
                        "enum": ["meeting", "report", "thread", "recipe", "image", "attachment", "other"],
                        "description": "Filter arrivals by material kind.",
                    },
                    "day": {"type": "string", "description": "Filter arrivals by YYYY-MM-DD or 'undated'."},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "offset": {"type": "integer", "minimum": 0},
                },
            },
        },
        {
            "name": "vault_search",
            "description": (
                "Unified FTS5 search across cards, tasks, plans, OKRs, reports, inbox, originals, "
                "and unmanaged Markdown, or source-backed Q&A via mode='ask'."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "mode": {"type": "string", "enum": ["search", "ask"], "default": "search"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "scopes": {
                        "type": "array",
                        "items": {"type": "string", "enum": list(search.UNIFIED_SCOPES)},
                    },
                    "direction": {"type": "string"},
                    "history": {"type": "boolean", "default": False},
                },
                "required": ["query"],
            },
        },
        {
            "name": "read_lines",
            "description": "Safely read a bounded 1-based line range from a vault Markdown or plain-text file.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start": {"type": "integer", "minimum": 1},
                    "end": {"type": "integer", "minimum": 1},
                },
                "required": ["path", "start", "end"],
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
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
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
            "description": "Find incoming references, safely archive, delete, rename cards, or merge duplicate people.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["find_references", "archive", "delete", "rename", "merge_people"],
                    },
                    "id": {"type": "string"},
                    "revision": {"type": "string"},
                    "new_title": {"type": "string"},
                    "force": {"type": "boolean", "default": False},
                    "dry_run": {"type": "boolean", "default": False},
                    "keep_id": {"type": "string"},
                    "merge_id": {"type": "string"},
                    "keep_revision": {"type": "string"},
                    "merge_revision": {"type": "string"},
                },
                "required": ["action"],
            },
        },
        {
            "name": "inbox_manage",
            "description": "Capture text into Inbox, inspect pending items/triage/rules, resolve questions, or archive processed items.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["capture_text", "list", "new", "read", "triage", "resolve", "archive", "rules"],
                    },
                    "text": {"type": "string"},
                    "title": {"type": "string"},
                    "path": {"type": "string"},
                    "id": {"type": "string"},
                    "clarification": {"type": "string"},
                    "revision": {"type": "string"},
                    "direction": {"type": "string"},
                    "apply": {"type": "boolean", "default": False},
                    "start": {"type": "integer", "minimum": 1},
                    "column": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "people_manage",
            "description": "List/show/create people, manage teams and membership, and read or set owner context.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "show", "create", "teams", "team_show", "team_member", "owner_context"],
                    },
                    "id": {"type": "string"},
                    "name": {"type": "string"},
                    "kind": {"type": "string", "enum": ["person", "team"], "default": "person"},
                    "match": {"type": "string"},
                    "direction": {"type": "string"},
                    "person": {"type": "string"},
                    "present": {"type": "boolean"},
                    "owner": {"type": ["string", "null"]},
                    "team": {"type": ["string", "null"]},
                    "revision": {"type": "string"},
                    "request_id": {"type": "string"},
                    "personal": {"type": "boolean", "default": False},
                    "history": {"type": "boolean", "default": False},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "project_updates",
            "description": "Read or write source-backed project briefs and events, or rotate quarterly project history.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write", "archive_history"]},
                    "id": {"type": "string"},
                    "revision": {"type": "string"},
                    "field": {"type": "string", "enum": ["brief", "event"]},
                    "text": {"type": "string"},
                    "date": {"type": "string"},
                    "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                    "accepted_manual_revision": {"type": "string"},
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
                    "as_of": {"type": "string"},
                    "apply": {"type": "string"},
                    "reviewed_links": {"type": ["object", "array"]},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action", "id"],
            },
        },
        {
            "name": "plan_gantt",
            "description": "List, view, create, and close plans, inspect project Gantt, manage plan projects, and review Gantt feedback.",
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
                        ],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "project_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "title": {"type": "string"},
                    "present": {"type": "boolean"},
                    "revision": {"type": "string"},
                    "token": {"type": "string"},
                    "actor": {"type": "string", "enum": ["ai", "manual"], "default": "ai"},
                    "request_id": {"type": "string"},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "task_manage",
            "description": "List, inspect, create, schedule, link dependencies, run forecast scenarios, update readiness, and edit Gantt details for tasks.",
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
                        ],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "title": {"type": "string"},
                    "kind": {"type": "string"},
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
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "okr_manage",
            "description": "Manage objectives, key results, task links, measurements, weights, and weighted OKR progress.",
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
                        ],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "objective_id": {"type": "string"},
                    "result_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "task_ids": {"type": "array", "items": {"type": "string"}},
                    "direction": {"type": "string"},
                    "title": {"type": "string"},
                    "objective": {"type": "string"},
                    "unit": {"type": "string"},
                    "target": {},
                    "value": {},
                    "weight": {},
                    "date": {"type": "string"},
                    "source": {"type": "object"},
                    "revision": {"type": "string"},
                    "request_id": {"type": "string"},
                    "view": {"type": "string", "enum": ["objectives", "results", "tasks", "gaps"]},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "report_manage",
            "description": "List, inspect, save, edit, and finalize reports, templates, recurring series, and weekly reviews.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "show", "save", "edit", "finalize", "templates", "series", "weekly_review"],
                    },
                    "id": {"type": "string"},
                    "plan_id": {"type": "string"},
                    "series_id": {"type": "string"},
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
                    "language": {"type": "string", "enum": ["ru", "en"]},
                    "request_id": {"type": "string"},
                    "match": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "offset": {"type": "integer", "minimum": 0},
                },
                "required": ["action"],
            },
        },
        {
            "name": "vault_check",
            "description": "Verify vault integrity and citations, or refresh summaries, histories, and search indexes.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["check", "refresh_all"], "default": "check"},
                    "snapshot": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "offset": {"type": "integer", "minimum": 0},
                },
            },
        },
        {
            "name": "open_web",
            "description": (
                "Start or reuse the local Second Brain Web UI HTTP server in the background and return a URL "
                "for the requested view (including Gantt presentation mode via present=true)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "view": {"type": "string", "enum": list(_WEB_VIEWS), "default": "overview"},
                    "id": {"type": "string"},
                    "present": {"type": "boolean", "default": False},
                    "lang": {"type": "string", "enum": ["ru", "en"]},
                    "open_browser": {"type": "boolean", "default": False},
                },
            },
        },
    ]


class SecondBrainMCPServer:
    """In-process and stdio dispatcher for Second Brain MCP tools."""

    def __init__(self, vault_root, *, lang=None, web_port=0):
        self.root = Path(vault_root).expanduser().absolute().resolve()
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("Choose English (en) or Russian (ru).")
        if type(web_port) is not int or not 0 <= web_port <= 65535:
            raise ValueError("Web port must be an integer between 0 and 65535.")
        self.lang = lang
        self.web_port = web_port
        self._web_lock = threading.Lock()
        self._httpd = None
        self._web_thread = None

    def close(self):
        with self._web_lock:
            httpd, thread = self._httpd, self._web_thread
            self._httpd, self._web_thread = None, None
        webserver.stop_background(httpd, thread)

    def _effective_lang(self):
        return self.lang or storage.vault_language(self.root)

    def _ensure_web_server(self, lang=None):
        with self._web_lock:
            if self._httpd is None or (self._web_thread is not None and not self._web_thread.is_alive()):
                self._httpd, self._web_thread = webserver.start_background(
                    self.root,
                    port=self.web_port,
                    mode="work",
                    language=lang or self.lang,
                )
            port = self._httpd.server_port
        origin = f"http://127.0.0.1:{port}"
        return origin, port

    def _web_hash(self, view, record_id, present):
        if view not in _WEB_VIEWS:
            raise ValueError(f"Unsupported view '{view}'.")
        if present and view in ("plan", "project-gantt") and not record_id:
            raise ValueError("Parameter 'id' is required when present=true.")
        if view in ("plan", "project-gantt"):
            if not record_id:
                return "#activity?view=plans" if view == "plan" else "#activity?view=projects"
            suffix = "?present=1" if present else ""
            return f"#{view}/{quote(record_id, safe='')}{suffix}"
        if view == "okr":
            if not record_id:
                return "#okr"
            plan_ids = {plan["id"] for plan in planning.Planning(self.root).plans()}
            if record_id in plan_ids:
                return f"#okr?plan={quote(record_id, safe='')}"
            return f"#okr/{quote(record_id, safe='')}"
        if view == "reports":
            return f"#reports/issue?id={quote(record_id, safe='')}" if record_id else "#reports"
        if view == "record":
            return f"#record/{quote(record_id, safe='')}" if record_id else "#records"
        if view == "person":
            return f"#person/{quote(record_id, safe='')}" if record_id else "#people"
        if view == "inbox":
            return f"#inbox?path={quote(record_id, safe='')}" if record_id else "#inbox"
        if view == "map":
            return f"#map?id={quote(record_id, safe='')}" if record_id else "#map"
        return f"#{view}"

    def _tool_vault_overview(self, args):
        mode = _optional_str(args, "mode") or "brief"
        direction = _optional_str(args, "direction")
        kind = _optional_str(args, "kind")
        day = _optional_str(args, "day")
        limit = _int_param(args, "limit", None, minimum=1, maximum=20)
        offset = _int_param(args, "offset", 0, minimum=0)
        if mode == "brief":
            if kind is not None or day is not None:
                raise ValueError("Parameters 'kind' and 'day' require mode='arrivals'.")
            return brief.overview(workspace.Workspace(self.root).overview(), direction)
        if mode == "states":
            if kind is not None or day is not None:
                raise ValueError("Parameters 'kind' and 'day' require mode='arrivals'.")
            return direction_overview.direction_overview(
                self.root,
                direction=direction,
                limit=limit or brief.DEFAULT_LIMIT,
                offset=offset,
            )
        if mode == "arrivals":
            if direction is not None:
                raise ValueError("Parameter 'direction' is not supported for mode='arrivals'.")
            return inbox_activity.inbox_activity(
                self.root,
                kind=kind,
                day=day,
                limit=limit or 3,
                offset=offset,
            )
        if mode == "folders":
            if direction is not None or kind is not None or day is not None:
                raise ValueError("Folder listing only accepts limit and offset.")
            return brief.page(
                workspace.Workspace(self.root).overview()["folders"],
                limit or brief.DEFAULT_LIMIT,
                offset,
            )
        raise ValueError(f"Unsupported overview mode '{mode}'.")

    def _tool_vault_search(self, args):
        query = _require_str(args, "query")
        mode = _optional_str(args, "mode") or "search"
        direction = _optional_str(args, "direction")
        history = _optional_bool(args, "history", False)
        scopes = args.get("scopes")
        if mode == "search":
            limit = _int_param(args, "limit", 10, minimum=1, maximum=100)
            hits = search.unified_search(
                self.root,
                query,
                limit=limit,
                scopes=scopes,
                direction=direction,
                history=history,
            )
            return {"items": hits, "total": len(hits)}
        if mode == "ask":
            if scopes is not None:
                raise ValueError("Parameter 'scopes' is only supported for mode='search'.")
            limit = _int_param(args, "limit", brief.DEFAULT_LIMIT, minimum=1, maximum=20)
            payload = {"query": query, "history": history, "limit": limit}
            if direction is not None:
                payload["directionIds"] = [direction]
            result = vault_query.WorkspaceQuery(self.root).ask(payload)
            return brief.answer(result, limit)
        raise ValueError(f"Unsupported search mode '{mode}'.")

    def _tool_read_lines(self, args):
        path = _require_str(args, "path")
        start = _int_param(args, "start", required=True, minimum=1)
        end = _int_param(args, "end", required=True, minimum=1)
        return search.read_lines(self.root, path, start, end)

    def _tool_record_get(self, args):
        record_id = _optional_str(args, "id")
        if record_id is not None:
            if _optional_bool(args, "brief", False):
                return brief.record(workspace.Workspace(self.root).get_record(record_id, current=True))
            path = storage.find_record(self.root, record_id)
            record = storage.read_record(path)
            if record["type"] == "project":
                record["projectStart"] = record.get("project_start")
            return {**record, "path": path.relative_to(self.root).as_posix()}

        kind = _optional_str(args, "type")
        if kind is not None and kind not in storage.KINDS:
            raise ValueError(f"Unsupported record type '{kind}'.")
        direction = _optional_str(args, "direction")
        match_raw = _optional_str(args, "match")
        match = None
        if match_raw is not None:
            match = search._normalize(match_raw.strip())
            if not match:
                raise ValueError("Укажите фрагмент названия или алиаса.")
        limit = _int_param(args, "limit", 10, minimum=1, maximum=20)
        offset = _int_param(args, "offset", 0, minimum=0)

        def candidates(records):
            for path, record in records:
                if direction and record["direction"] != direction:
                    continue
                if kind and record["type"] != kind:
                    continue
                if match and not any(
                    match in search._normalize(name) for name in (record["title"], *record["aliases"])
                ):
                    continue
                yield {
                    "id": record["id"],
                    "type": record["type"],
                    "title": record["title"],
                    "direction": record["direction"],
                    "path": path.relative_to(self.root).as_posix(),
                }

        with search_index.optional(self.root, allow_sync=False) as db:
            if direction:
                if db is None:
                    parent = storage.read_record(storage.find_record(self.root, direction))
                else:
                    parent = search_index.find(db, direction)
                if parent["type"] != "direction":
                    raise ValueError("Для --direction требуется ID направления.")
            records = (
                search_index.records(self.root, db, kind=kind, direction=direction)
                if db is not None
                else storage.iter_records(self.root)
            )
            result = brief.page(candidates(records), limit, offset)
            for item in result["items"]:
                brief.clip_fields(item, ("title",))
            return result

    def _tool_record_write(self, args):
        action = _require_str(args, "action")
        ws = workspace.Workspace(self.root)
        field_map = (
            ("title", "title"),
            ("body", "body"),
            ("aliases", "aliases"),
            ("direction", "direction"),
            ("status", "status"),
            ("due", "due"),
            ("project_start", "projectStart"),
            ("next_step", "nextStep"),
        )
        if action == "create":
            payload = {"type": _require_str(args, "type"), "title": _require_str(args, "title")}
            for src_key, dst_key in field_map:
                if src_key != "title" and src_key in args and args[src_key] is not None:
                    payload[dst_key] = args[src_key]
            if "request_id" in args and args["request_id"] is not None:
                payload["requestId"] = args["request_id"]
            record = ws.create_record(payload)
        elif action == "edit":
            payload = {"id": _require_str(args, "id"), "revision": _require_str(args, "revision")}
            changed = False
            for src_key, dst_key in field_map:
                if src_key in args:
                    payload[dst_key] = args[src_key]
                    changed = True
            if not changed:
                raise ValueError("Укажите, какое поле карточки обновить.")
            record = ws.edit_record(payload)
        else:
            raise ValueError(f"Unsupported record_write action '{action}'.")

        receipt = {key: record[key] for key in ("id", "type", "title", "direction", "path", "revision")}
        warnings = record.get("projectUpdates", {}).get("warnings")
        if warnings:
            receipt["warnings"] = warnings
        return receipt

    def _tool_record_lifecycle(self, args):
        action = _require_str(args, "action")
        dry_run = _optional_bool(args, "dry_run", False)
        force = _optional_bool(args, "force", False)
        if action == "find_references":
            record_id = _require_str(args, "id")
            refs = lifecycle.find_references(self.root, record_id)
            return {"id": record_id, "references": refs, "total": len(refs)}
        if action == "archive":
            return lifecycle.archive_record(
                self.root,
                _require_str(args, "id"),
                _require_str(args, "revision"),
                force=force,
                dry_run=dry_run,
            )
        if action == "delete":
            return lifecycle.delete_record(
                self.root,
                _require_str(args, "id"),
                _require_str(args, "revision"),
                force=force,
                dry_run=dry_run,
            )
        if action == "rename":
            return lifecycle.rename_record(
                self.root,
                _require_str(args, "id"),
                _require_str(args, "revision"),
                _require_str(args, "new_title"),
                dry_run=dry_run,
            )
        if action == "merge_people":
            return lifecycle.merge_people(
                self.root,
                _require_str(args, "keep_id"),
                _require_str(args, "merge_id"),
                _require_str(args, "keep_revision"),
                _require_str(args, "merge_revision"),
                dry_run=dry_run,
            )
        raise ValueError(f"Unsupported record_lifecycle action '{action}'.")

    def _tool_inbox_manage(self, args):
        action = _require_str(args, "action")
        limit = _int_param(args, "limit", 10, minimum=1, maximum=20)
        offset = _int_param(args, "offset", 0, minimum=0)
        if action == "capture_text":
            return capture.Capture(self.root).save_text(
                _require_str(args, "text"),
                _optional_str(args, "title"),
            )
        if action == "list":
            return brief.page(inbox.Inbox(self.root).list_items(), limit, offset)
        if action == "new":
            return brief.page(batch.Batch(self.root).pending(), limit, offset)
        if action == "read":
            start = _int_param(args, "start", 1, minimum=1)
            column = _int_param(args, "column", 1, minimum=1)
            page = inbox.Inbox(self.root).preview(_require_str(args, "path"), start, limit)
            return intake_cli._excerpt(page, column)
        if action == "triage":
            return brief.page(batch.Batch(self.root).triage(), limit, offset)
        if action == "resolve":
            return batch.Batch(self.root).resolve(
                _require_str(args, "id"),
                _require_str(args, "clarification"),
                revision=_optional_str(args, "revision"),
            )
        if action == "archive":
            apply_move = _optional_bool(args, "apply", False)
            return inbox_archive.archive_inbox(self.root, apply=apply_move, limit=limit)
        if action == "rules":
            direction = _optional_str(args, "direction")
            rows = routing.Routing(self.root).rules()
            return brief.page((r for r in rows if not direction or r["direction"] == direction), limit, offset)
        raise ValueError(f"Unsupported inbox_manage action '{action}'.")

    def _tool_people_manage(self, args):
        action = _require_str(args, "action")
        if action == "list":
            limit = _int_param(args, "limit", 20, minimum=1, maximum=100)
            offset = _int_param(args, "offset", 0, minimum=0)
            return people.People(self.root).candidate_page(
                _optional_str(args, "match") or "",
                limit=limit,
                direction_id=_optional_str(args, "direction"),
                offset=offset,
            )
        if action == "show":
            limit = _int_param(args, "limit", 10, minimum=1, maximum=20)
            offset = _int_param(args, "offset", 0, minimum=0)
            direction = _optional_str(args, "direction")
            personal = _optional_bool(args, "personal", False)
            include_history = _optional_bool(args, "history", False)
            card = people.People(self.root).detail(_require_str(args, "id"), personal=personal)
            facts = (f for f in card["facts"] if not direction or f["direction"] == direction)
            page = brief.page(facts, limit, offset)
            displayed = []
            for fact in page["items"]:
                item = dict(fact)
                if not include_history:
                    item.pop("history", None)
                brief.clip_fields(item, ("text", "quote"))
                displayed.append(item)
            return {**card, "facts": displayed, "total": page["total"], "truncated": page["truncated"]}

        service = teams.Teams(self.root)
        if action == "create":
            kind = _optional_str(args, "kind") or "person"
            if kind not in ("person", "team"):
                raise ValueError("Parameter 'kind' must be 'person' or 'team'.")
            name = _require_str(args, "name")
            req_id = _optional_str(args, "request_id") or str(uuid.uuid4())
            created = (
                service.create_person(name, request_id=req_id)
                if kind == "person"
                else service.create(name, request_id=req_id)
            )
            return brief.named_card({k: created[k] for k in ("id", "name", "path", "revision") if k in created})
        if action == "teams":
            limit = _int_param(args, "limit", 20, minimum=1, maximum=20)
            offset = _int_param(args, "offset", 0, minimum=0)
            person_id = _optional_str(args, "person")
            match = _optional_str(args, "match") or ""
            page = (
                service.for_person(person_id, match=match, limit=limit, offset=offset)
                if person_id is not None
                else service.list(match=match, limit=limit, offset=offset)
            )
            return {**page, "items": [brief.named_card(t) for t in page["items"]]}
        if action == "team_show":
            limit = _int_param(args, "limit", 20, minimum=1, maximum=20)
            offset = _int_param(args, "offset", 0, minimum=0)
            team = service.show(_require_str(args, "id"), limit=limit, offset=offset)
            return {**brief.named_card(team), "members": [brief.named_card(m) for m in team["members"]]}
        if action == "team_member":
            result = service.member(
                _require_str(args, "id"),
                _require_str(args, "person"),
                present=_require_bool(args, "present"),
                revision=_require_str(args, "revision"),
            )
            return brief.named_card({k: result[k] for k in ("id", "name", "path", "revision", "total") if k in result})
        if action == "owner_context":
            limit = _int_param(args, "limit", 10, minimum=1, maximum=20)
            offset = _int_param(args, "offset", 0, minimum=0)
            changes = {key: args[key] for key in ("owner", "team") if key in args}
            if changes:
                revision = _require_str(args, "revision")
                result = service.set_context(revision=revision, **changes)
                receipt = {
                    k: result[k] for k in ("owner", "team", "ownerLine", "teamLine", "path", "revision", "total")
                }
                return brief.owner_context(receipt)
            return brief.owner_context(service.context(limit=limit, offset=offset))
        raise ValueError(f"Unsupported people_manage action '{action}'.")

    def _tool_project_updates(self, args):
        action = _require_str(args, "action")
        project_id = _require_str(args, "id")
        if action == "read":
            limit = _int_param(args, "limit", 5, minimum=1, maximum=20)
            offset = _int_param(args, "offset", 0, minimum=0)
            include_archived = _optional_bool(args, "include_archived", True)
            result = project_updates.read_updates(
                self.root,
                project_id,
                limit=limit,
                offset=offset,
                include_archived=include_archived,
            )
        elif action == "write":
            result = project_updates.write_update(
                self.root,
                project_id,
                field=_require_str(args, "field"),
                revision=_require_str(args, "revision"),
                text=_require_str(args, "text"),
                actor=_optional_str(args, "actor") or "ai",
                sources=args.get("sources"),
                date=_optional_str(args, "date"),
                accepted_manual_revision=_optional_str(args, "accepted_manual_revision"),
            )
        elif action == "archive_history":
            return history_archive.rotate(
                self.root,
                project_id,
                as_of=_optional_str(args, "as_of"),
                apply=_optional_str(args, "apply"),
                reviewed_links=args.get("reviewed_links"),
            )
        else:
            raise ValueError(f"Unsupported project_updates action '{action}'.")

        for row in [result["brief"], *result["events"]]:
            if row:
                brief.clip_fields(row, ("text",))
        return result

    def _tool_plan_gantt(self, args):
        action = _require_str(args, "action")
        limit = _int_param(args, "limit", 10, minimum=1, maximum=20)
        offset = _int_param(args, "offset", 0, minimum=0)
        if action == "list":
            query = search._normalize((_optional_str(args, "match") or "").strip())
            rows = planning.Planning(self.root).plans()
            page = brief.page((item for item in rows if query in search._normalize(item["title"])), limit, offset)
            for item in page["items"]:
                brief.clip_fields(item, ("title",))
            return page
        if action == "view":
            return gantt.Gantt(self.root).view(_pick_id(args, "id", "plan_id"))
        if action == "project_gantt":
            return project_gantt.ProjectGantt(self.root).view(_pick_id(args, "id", "project_id"))
        if action == "create":
            plan = planning.Planning(self.root).create_plan(
                _require_str(args, "title"),
                request_id=_optional_str(args, "request_id"),
            )
            return {k: plan[k] for k in ("id", "title", "path", "revision")}
        if action == "set_project":
            plan_id = _pick_id(args, "id", "plan_id")
            project_id = _require_str(args, "project_id")
            revision = _require_str(args, "revision")
            actor = _optional_str(args, "actor") or "ai"
            membership = project_membership.ProjectMembership(self.root)
            task_id = _optional_str(args, "task_id")
            if task_id is not None:
                return membership.add_task(plan_id, project_id, task_id, revision=revision, actor=actor)
            return membership.set(
                plan_id,
                project_id,
                present=_require_bool(args, "present"),
                revision=revision,
                actor=actor,
            )
        if action == "close_preview":
            return cycles.Cycles(self.root).preview(_pick_id(args, "id", "plan_id"))
        if action == "close_apply":
            return cycles.Cycles(self.root).close(
                _pick_id(args, "id", "plan_id"),
                _require_str(args, "revision"),
            )
        if action == "feedback":
            plan_id = _optional_str(args, "plan_id") or _optional_str(args, "id")
            return brief.page(gantt_feedback.GanttFeedback(self.root).pending(plan_id), limit, offset)
        if action == "ack_feedback":
            return gantt_feedback.GanttFeedback(self.root).acknowledge(
                _require_str(args, "id"),
                _require_str(args, "token"),
            )
        raise ValueError(f"Unsupported plan_gantt action '{action}'.")

    def _tool_task_manage(self, args):
        action = _require_str(args, "action")
        limit = _int_param(args, "limit", 10, minimum=1, maximum=20)
        offset = _int_param(args, "offset", 0, minimum=0)
        plan_svc = planning.Planning(self.root)
        if action == "list":
            project_id = _optional_str(args, "project")
            direction_id = _optional_str(args, "direction")
            query = search._normalize((_optional_str(args, "match") or "").strip())
            rows = (
                item
                for item in plan_svc.tasks()
                if (not project_id or item["project"] == project_id)
                and (not direction_id or item["direction"] == direction_id)
                and query in search._normalize(item["title"])
            )
            page = brief.page(rows, limit, offset)
            for item in page["items"]:
                brief.clip_fields(item, ("title",))
                item.pop("revision", None)
            return page
        if action == "show":
            return gantt.Gantt(self.root).detail(_pick_id(args, "id", "task_id"))
        if action == "create":
            kind = _optional_str(args, "kind") or "task"
            if kind not in ("task", "milestone"):
                raise ValueError("Task kind must be 'task' or 'milestone'.")
            return plan_svc.create_task(
                _require_str(args, "title"),
                project=_optional_str(args, "project"),
                direction=_optional_str(args, "direction"),
                due=_optional_str(args, "due"),
                request_id=_optional_str(args, "request_id"),
                kind=kind,
            )
        if action == "add_to_plan":
            task_id = _pick_id(args, "task_id", "id")
            plan = plan_svc.add_task(
                _require_str(args, "plan_id"),
                task_id,
                expected_revision=_optional_str(args, "revision"),
            )
            return {k: plan[k] for k in ("id", "title", "path", "revision")} | {"taskId": task_id}
        if action == "schedule":
            task_id = _pick_id(args, "id", "task_id")
            field = _optional_str(args, "field")
            if _optional_bool(args, "history", False):
                rows = (
                    plan_dates.Deadlines(self.root).history(task_id)
                    if field == "due"
                    else schedule.Schedule(self.root).history(task_id)
                )
                return brief.page(reversed(rows), limit, offset)
            if field is None:
                row = plan_svc.task(task_id)
                return {
                    k: row[k]
                    for k in (
                        "id",
                        "title",
                        "path",
                        "baseline",
                        "baselineLine",
                        "due",
                        "dueLine",
                        "forecast",
                        "forecastLine",
                        "completed",
                        "completedLine",
                    )
                    if k in row
                }
            if "value" not in args:
                raise ValueError("Provide 'value' (YYYY-MM-DD or null) to preview or apply a date change.")
            revision = _optional_str(args, "revision")
            if field == "due":
                deadlines = plan_dates.Deadlines(self.root)
                return (
                    deadlines.apply(task_id, args["value"], revision)
                    if revision is not None
                    else deadlines.preview(task_id, args["value"])
                )
            if field in ("forecast", "completed"):
                svc = schedule.Schedule(self.root)
                evidence = {
                    "actor": _optional_str(args, "actor") or "ai",
                    "reason": _optional_str(args, "reason"),
                    "sources": args.get("sources"),
                    "owner_confirmed": _optional_bool(args, "owner_confirmed", False),
                }
                return (
                    svc.apply(task_id, field, args["value"], revision, **evidence)
                    if revision is not None
                    else svc.preview(task_id, field, args["value"], **evidence)
                )
            raise ValueError("Schedule field must be 'due', 'forecast', or 'completed'.")
        if action == "dependency":
            task_id = _pick_id(args, "id", "task_id")
            svc = dependencies.Dependencies(self.root)
            if _optional_bool(args, "history", False):
                return brief.page(reversed(svc.history(task_id)), limit, offset)
            predecessor = _optional_str(args, "predecessor")
            if predecessor is not None:
                return svc.link(
                    task_id,
                    predecessor,
                    remove=_optional_bool(args, "remove", False),
                    actor=_optional_str(args, "actor") or "ai",
                )
            return svc.links(task_id)
        if action == "scenario":
            task_id = _pick_id(args, "id", "task_id")
            forecast = _require_str(args, "forecast")
            revision = _optional_str(args, "revision")
            actor = _optional_str(args, "actor") or "ai"
            svc = dependencies.Dependencies(self.root)
            return (
                svc.apply(task_id, forecast, revision, actor=actor)
                if revision is not None
                else svc.preview(task_id, forecast, actor=actor)
            )
        if action == "readiness":
            plan_id = _optional_str(args, "plan_id")
            if plan_id is not None and "value" not in args:
                return plan_readiness.plan_readiness(
                    self.root,
                    plan_id,
                    review_on=_optional_str(args, "review_on"),
                    candidates=_optional_bool(args, "candidates", False),
                    limit=limit,
                    offset=offset,
                )
            task_id = _pick_id(args, "id", "task_id")
            svc = okr_progress.Progress(self.root)
            if "value" not in args:
                return svc.readiness(task_id, limit=limit, offset=offset)
            return svc.set_readiness(
                task_id,
                value=args["value"],
                date=_require_str(args, "date"),
                kind=_require_str(args, "kind"),
                revision=_require_str(args, "revision"),
                actor=_optional_str(args, "actor") or "ai",
                reason=_optional_str(args, "reason"),
                source=args.get("source"),
                owner_confirmed=_optional_bool(args, "owner_confirmed", False),
                count=args.get("count"),
            )
        if action == "gantt_edit":
            row_id = _pick_id(args, "id", "task_id")
            kind = _optional_str(args, "kind") or "task"
            field = _require_str(args, "field")
            actor = _optional_str(args, "actor") or "ai"
            revision = _require_str(args, "revision")
            data = {"id": row_id, "field": field, "actor": actor, "revision": revision}
            if "text" in args and args["text"] is not None:
                data["text"] = args["text"]
            if "value" in args:
                data["value"] = args["value"]
            if "date" in args:
                data["date"] = args["date"]
            if "entry_id" in args and args["entry_id"] is not None:
                data["entryId"] = args["entry_id"]
            if "sources" in args and args["sources"] is not None:
                data["sources"] = args["sources"]
            accepted = _optional_str(args, "accepted_manual_revision")
            if kind == "task":
                return gantt.Gantt(self.root).edit(data, accepted_manual_revision=accepted)
            return gantt_groups.GanttGroups(self.root).edit(
                _require_str(args, "plan_id"),
                kind,
                row_id,
                data,
                accepted_manual_revision=accepted,
            )
        raise ValueError(f"Unsupported task_manage action '{action}'.")

    def _tool_okr_manage(self, args):
        action = _require_str(args, "action")
        limit = _int_param(args, "limit", brief.DEFAULT_LIMIT, minimum=1, maximum=20)
        offset = _int_param(args, "offset", 0, minimum=0)
        service = okr.KeyResults(self.root)
        if action == "board":
            plan_id = _pick_id(args, "plan_id", "id")
            board = service.board(plan_id)
            view = _optional_str(args, "view")
            if view is None:
                return board
            proxy = SimpleNamespace(
                view=view,
                objective=_optional_str(args, "objective_id"),
                result=_optional_str(args, "result_id"),
                limit=limit,
                offset=offset,
            )
            return okr_cli._board_page(board, proxy)
        if action == "list":
            query = search._normalize((_optional_str(args, "match") or "").strip())
            rows = (
                row
                for row in service.list(direction=_optional_str(args, "direction"))
                if any(query in search._normalize(row[k]) for k in ("title", "objective"))
            )
            page = brief.page(rows, limit, offset)
            page["items"] = [
                {**okr_cli._summary(r), "measurement": okr_cli._short_measurement(r["measurement"])}
                for r in page["items"]
            ]
            return page
        if action == "show":
            return service.show(_require_str(args, "id"))
        if action == "create_objective":
            return service.create_objective(
                _require_str(args, "title"),
                plan_id=_require_str(args, "plan_id"),
                direction=_require_str(args, "direction"),
                request_id=_optional_str(args, "request_id"),
            )
        if action == "create_kr":
            return service.create(
                _require_str(args, "title"),
                objective=_optional_str(args, "objective"),
                objective_id=_optional_str(args, "objective_id"),
                direction=_optional_str(args, "direction"),
                unit=_optional_str(args, "unit"),
                target=args.get("target"),
                task_ids=args.get("task_ids") or (),
                request_id=_optional_str(args, "request_id"),
            )
        if action == "link":
            return service.link(
                _require_str(args, "id"),
                _require_str(args, "task_id"),
                _require_str(args, "revision"),
            )
        if action == "unlink":
            return service.unlink(
                _require_str(args, "id"),
                _require_str(args, "task_id"),
                _require_str(args, "revision"),
            )
        if action == "measure":
            source = _require_dict(args.get("source"), "source")
            if not source:
                raise ValueError("Parameter 'source' is required.")
            return service.measure(
                _require_str(args, "id"),
                value=args.get("value"),
                date=_require_str(args, "date"),
                source=source,
                revision=_require_str(args, "revision"),
            )
        if action == "weight":
            if "weight" not in args:
                raise ValueError("Parameter 'weight' is required (number or null).")
            return okr_progress.Progress(self.root).set_weight(
                _pick_id(args, "id", "result_id"),
                task_id=_optional_str(args, "task_id"),
                weight=args["weight"],
                revision=_require_str(args, "revision"),
            )
        if action == "progress":
            proxy = SimpleNamespace(
                plan=_pick_id(args, "plan_id", "id"),
                objective=_optional_str(args, "objective_id"),
                result=_optional_str(args, "result_id"),
                limit=limit,
                offset=offset,
            )
            return okr_progress_cli._progress_page(okr_progress.Progress(self.root), proxy)
        raise ValueError(f"Unsupported okr_manage action '{action}'.")

    def _tool_report_manage(self, args):
        action = _require_str(args, "action")
        limit = _int_param(args, "limit", 20, minimum=1, maximum=20)
        offset = _int_param(args, "offset", 0, minimum=0)
        language = _optional_str(args, "language")
        if action == "list":
            return reports.list_issues(
                self.root,
                series_id=_optional_str(args, "series_id"),
                match=_optional_str(args, "match"),
                status=_optional_str(args, "status"),
                limit=limit,
                offset=offset,
            )
        if action == "show":
            issue = reports.get_issue(self.root, _require_str(args, "id"))
            return report_cli._receipt(issue) if _optional_bool(args, "brief", False) else issue
        if action == "save":
            return reports.save_issue(
                self.root,
                title=_require_str(args, "title"),
                template_id=_require_str(args, "template_id"),
                template_version=_int_param(args, "template_version", required=True, minimum=1),
                body=_require_str(args, "body"),
                sources=args.get("sources"),
                series_id=_optional_str(args, "series_id"),
                start=_optional_str(args, "start"),
                end=_optional_str(args, "end"),
                as_of=_optional_str(args, "as_of"),
                request_id=_optional_str(args, "request_id"),
                template_revision=_optional_str(args, "template_revision"),
                draft=_optional_bool(args, "draft", False),
                language=language,
            )
        if action == "edit":
            return reports.edit_issue(
                self.root,
                _require_str(args, "id"),
                revision=_require_str(args, "revision"),
                body=_require_str(args, "body"),
                sources=args.get("sources"),
            )
        if action == "finalize":
            return reports.finalize_issue(
                self.root,
                _require_str(args, "id"),
                revision=_require_str(args, "revision"),
                reviewed_unavailable=args.get("reviewed_unavailable"),
            )
        if action == "templates":
            body = _optional_str(args, "body")
            if body is not None:
                return reports.save_template(
                    self.root,
                    title=_require_str(args, "title"),
                    audience=_require_str(args, "audience"),
                    guidance=_require_str(args, "guidance"),
                    body=body,
                    id=_optional_str(args, "id"),
                    revision=_optional_str(args, "revision"),
                    request_id=_optional_str(args, "request_id"),
                    language=language,
                )
            template_id = _optional_str(args, "id")
            if template_id is not None:
                return reports.get_template(
                    self.root,
                    template_id,
                    version=_int_param(args, "version", None, minimum=1),
                    language=language,
                )
            return reports.list_templates(
                self.root,
                origin=_optional_str(args, "origin"),
                match=_optional_str(args, "match"),
                language=language,
                limit=limit,
                offset=offset,
            )
        if action == "series":
            title = _optional_str(args, "title")
            if title is not None:
                return reports.create_series(
                    self.root,
                    title=title,
                    template_id=_require_str(args, "template_id"),
                    cadence=_require_str(args, "cadence"),
                    start=_require_str(args, "start"),
                    request_id=_optional_str(args, "request_id"),
                    language=language,
                )
            series_id = _optional_str(args, "id")
            if series_id is not None:
                return reports.get_series(self.root, series_id)
            return reports.list_series(
                self.root,
                due_on=_optional_str(args, "due_on"),
                limit=limit,
                offset=offset,
            )
        if action == "weekly_review":
            limit_wr = _int_param(args, "limit", brief.DEFAULT_LIMIT, minimum=1, maximum=20)
            return weekly_report.weekly_review(
                self.root,
                _pick_id(args, "plan_id", "id"),
                start=_optional_str(args, "start"),
                end=_optional_str(args, "end"),
                timezone_name=_optional_str(args, "timezone") or "UTC",
                gantt_url=_optional_str(args, "gantt_url"),
                previous=_optional_str(args, "previous"),
                save=_optional_bool(args, "save", False),
                warnings_only=_optional_bool(args, "warnings_only", False),
                limit=limit_wr,
                offset=offset,
            )
        raise ValueError(f"Unsupported report_manage action '{action}'.")

    def _tool_vault_check(self, args):
        action = _optional_str(args, "action") or "check"
        limit = _int_param(args, "limit", brief.DEFAULT_LIMIT, minimum=1, maximum=20)
        offset = _int_param(args, "offset", 0, minimum=0)
        if action == "check":
            return vault_check_mod.check_vault(
                self.root,
                limit=limit,
                offset=offset,
                snapshot=_optional_str(args, "snapshot"),
            )
        if action == "refresh_all":
            return refresh.refresh_all(self.root, limit=limit, offset=offset)
        raise ValueError(f"Unsupported vault_check action '{action}'.")

    def _tool_open_web(self, args):
        view = _optional_str(args, "view") or "overview"
        record_id = _optional_str(args, "id")
        present = _optional_bool(args, "present", False)
        lang = _optional_str(args, "lang")
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("Parameter 'lang' must be 'ru' or 'en'.")
        open_browser = _optional_bool(args, "open_browser", False)

        fragment = self._web_hash(view, record_id, present)
        origin, port = self._ensure_web_server(lang=lang)
        query = f"?lang={lang}" if lang is not None else ""
        url = f"{origin}/{query}{fragment}"
        if open_browser:
            if sys.platform == "darwin":
                subprocess.Popen(
                    ["/usr/bin/open", url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                webbrowser.open(url)
        return {"url": url, "origin": origin, "port": port, "running": True}

    def call_tool(self, name, arguments):
        handlers = {
            "vault_overview": self._tool_vault_overview,
            "vault_search": self._tool_vault_search,
            "read_lines": self._tool_read_lines,
            "record_get": self._tool_record_get,
            "record_write": self._tool_record_write,
            "record_lifecycle": self._tool_record_lifecycle,
            "inbox_manage": self._tool_inbox_manage,
            "people_manage": self._tool_people_manage,
            "project_updates": self._tool_project_updates,
            "plan_gantt": self._tool_plan_gantt,
            "task_manage": self._tool_task_manage,
            "okr_manage": self._tool_okr_manage,
            "report_manage": self._tool_report_manage,
            "vault_check": self._tool_vault_check,
            "open_web": self._tool_open_web,
        }
        handler = handlers.get(name)
        if handler is None:
            return {
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                "isError": True,
            }
        try:
            args = _require_dict(arguments)
            with redirect_stdout(sys.stderr):
                result = handler(args)
            if not isinstance(result, dict):
                result = {"result": result}
            return {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "structuredContent": result,
                "isError": False,
            }
        except (ValueError, FileNotFoundError, OSError, sqlite3.Error, UnicodeError, TypeError) as exc:
            message = _format_error(exc, self._effective_lang())
            return {
                "content": [{"type": "text", "text": message}],
                "isError": True,
            }

    def handle_message(self, raw_line):
        if not raw_line.strip():
            return None
        try:
            msg = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc.msg}"}}

        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            req_id = msg.get("id") if isinstance(msg, dict) and isinstance(msg.get("id"), (str, int)) else None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request"}}

        method = msg["method"]
        has_id = "id" in msg
        req_id = msg.get("id")
        params = msg.get("params")

        if method == "notifications/initialized" or (not has_id and method.startswith("notifications/")):
            return None
        if not has_id:
            return None

        if method == "initialize":
            client_version = params.get("protocolVersion") if isinstance(params, dict) else None
            protocol = (
                client_version
                if client_version in SUPPORTED_PROTOCOL_VERSIONS
                else SUPPORTED_PROTOCOL_VERSIONS[0]
            )
            result = {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _tool_definitions()}}

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": self.call_tool(params["name"], params.get("arguments")),
            }

        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve_stdio(vault_root, *, lang=None, web_port=0, stdin=None, stdout=None):
    """Run the newline-delimited JSON-RPC 2.0 MCP loop until stdin EOF."""
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    server = SecondBrainMCPServer(vault_root, lang=lang, web_port=web_port)
    try:
        while True:
            line = in_stream.readline()
            if not line:
                break
            response = server.handle_message(line)
            if response is not None:
                try:
                    out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
                    out_stream.flush()
                except BrokenPipeError:
                    break
    finally:
        server.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Second Brain stdio MCP server")
    parser.add_argument("--vault", required=True, type=Path, help="path to the Markdown vault")
    parser.add_argument("--lang", choices=web_language.LANGUAGES, help="interface and diagnostic language")
    parser.add_argument("--web-port", type=int, default=0, help="local Web UI port (0 = automatic)")
    args = parser.parse_args(argv)
    root = args.vault.expanduser().absolute().resolve()
    if not root.is_dir():
        print(f"Vault directory not found: {root}", file=sys.stderr)
        return 1
    try:
        serve_stdio(root, lang=args.lang, web_port=args.web_port)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
