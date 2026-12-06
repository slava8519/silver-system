"""Stdio JSON-RPC 2.0 MCP server for a Second Brain Markdown vault."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import threading
from types import SimpleNamespace
from urllib.parse import quote
import uuid
import webbrowser

from . import (
    attention,
    batch,
    brief,
    capture,
    direction_analytics,
    direction_overview,
    extract_text,
    history_archive,
    inbox,
    inbox_activity,
    inbox_archive,
    inbox_chunks,
    intake_cli,
    lifecycle,
    mcp_compact,
    mcp_extensions,
    mcp_planning,
    mcp_schemas,
    org_graph,
    org_sync,
    people,
    planning,
    project_updates,
    query as vault_query,
    refresh,
    relation_map,
    report_cli,
    reports,
    routing,
    search,
    search_index,
    skills_install,
    state_migrate,
    state_store,
    storage,
    teams,
    vault_check as vault_check_mod,
    web_language,
    webserver,
    weekly_report,
    workspace,
)
from .mcp_schemas import (
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    SERVER_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    _WEB_VIEWS,
    _format_error,
    _int_param,
    _optional_bool,
    _optional_str,
    _pick_id,
    _request_id,
    _require_bool,
    _require_dict,
    _require_str,
    _tool_definitions,
)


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
        self._started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._web_lock = threading.Lock()
        self._httpd = None
        self._web_thread = None

    def _server_diagnostics(self):
        with self._web_lock:
            running = self._httpd is not None and (self._web_thread is None or self._web_thread.is_alive())
            port = self._httpd.server_port if running else None
        return {
            "name": SERVER_NAME,
            "version": SERVER_VERSION,
            "vault": str(self.root),
            "lang": self._effective_lang(),
            "startedAt": self._started_at,
            "configuredWebPort": self.web_port,
            "webRunning": running,
            "webPort": port,
            "webUrl": f"http://127.0.0.1:{port}/" if running and port is not None else None,
        }

    def close(self):
        with self._web_lock:
            httpd, thread = self._httpd, self._web_thread
            self._httpd, self._web_thread = None, None
        webserver.stop_background(httpd, thread)

    def _effective_lang(self):
        return self.lang or storage.vault_language(self.root)

    def _ensure_web_server(self, lang=None, *, restart=False):
        restarted = False
        port_fallback = False
        with self._web_lock:
            if self._httpd is not None and (restart or (self._web_thread is not None and not self._web_thread.is_alive())):
                was_running = self._web_thread is None or self._web_thread.is_alive()
                httpd, thread = self._httpd, self._web_thread
                self._httpd, self._web_thread = None, None
                webserver.stop_background(httpd, thread)
                restarted = bool(restart and was_running)
            if self._httpd is None:
                try:
                    self._httpd, self._web_thread = webserver.start_background(
                        self.root,
                        port=self.web_port,
                        mode="work",
                        language=lang or self.lang,
                    )
                except OSError as exc:
                    if self.web_port != 0 and exc.errno == errno.EADDRINUSE:
                        self._httpd, self._web_thread = webserver.start_background(
                            self.root,
                            port=0,
                            mode="work",
                            language=lang or self.lang,
                        )
                        port_fallback = True
                    else:
                        raise
            port = self._httpd.server_port
        origin = f"http://127.0.0.1:{port}"
        return origin, port, restarted, port_fallback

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
        if view == "offplan-gantt":
            return f"#offplan-gantt?direction={quote(record_id, safe='')}" if record_id else "#offplan-gantt"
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
        limit = _int_param(args, "limit", None, minimum=1, maximum=100)
        offset = _int_param(args, "offset", 0, minimum=0)
        map_keys = ("map_action", "id", "group", "query", "line", "revision")
        if mode != "map" and any(args.get(k) is not None for k in map_keys):
            raise ValueError("Parameters 'map_action', 'id', 'group', 'query', 'line', and 'revision' require mode='map'.")
        if mode == "brief":
            if kind is not None or day is not None:
                raise ValueError("Parameters 'kind' and 'day' require mode='arrivals'.")
            return brief.overview(workspace.Workspace(self.root).overview(), direction)
        if mode == "attention":
            if direction is not None or kind is not None or day is not None or offset != 0:
                raise ValueError("Attention overview only accepts optional limit.")
            return {
                **attention.overview_attention(self.root, upcoming_limit=limit or 5),
                "server": self._server_diagnostics(),
            }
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
        if mode == "map":
            if direction is not None or kind is not None or day is not None:
                raise ValueError("Parameters 'direction', 'kind', and 'day' are not supported for mode='map'.")
            map_action = _optional_str(args, "map_action") or "home"
            service = relation_map.RelationMap(self.root)
            if map_action == "source":
                if args.get("group") is not None or args.get("query") is not None:
                    raise ValueError("Parameters 'group' and 'query' are not supported for map_action='source'.")
                return service.read_source(
                    _require_str(args, "id"),
                    _int_param(args, "line", required=True, minimum=1),
                    _optional_str(args, "revision"),
                )
            if args.get("line") is not None or args.get("revision") is not None:
                raise ValueError("Parameters 'line' and 'revision' require map_action='source'.")
            map_limit = limit or brief.DEFAULT_LIMIT
            if map_action == "search":
                if args.get("id") is not None or args.get("group") is not None:
                    raise ValueError("Parameters 'id' and 'group' are not supported for map_action='search'.")
                return service.query(action="search", query=_require_str(args, "query"), limit=map_limit, offset=offset)
            if map_action == "focus":
                if args.get("group") is not None or args.get("query") is not None:
                    raise ValueError("Parameters 'group' and 'query' are not supported for map_action='focus'.")
                return service.query(action="focus", id=_require_str(args, "id"), limit=map_limit, offset=offset)
            if map_action == "group":
                return service.query(
                    action="group",
                    id=_optional_str(args, "id"),
                    group=_require_str(args, "group"),
                    query=_optional_str(args, "query") or "",
                    limit=map_limit,
                    offset=offset,
                )
            if map_action == "home":
                if args.get("id") is not None or args.get("group") is not None:
                    raise ValueError("Parameters 'id' and 'group' are not supported for map_action='home'.")
                return service.query(
                    action="home",
                    query=_optional_str(args, "query") or "",
                    limit=map_limit,
                    offset=offset,
                )
            raise ValueError(f"Unsupported map_action '{map_action}'.")
        raise ValueError(f"Unsupported overview mode '{mode}'.")

    def _tool_vault_search(self, args):
        query = _require_str(args, "query")
        mode = _optional_str(args, "mode") or "search"
        if mode != "search":
            raise ValueError(f"Unsupported search mode '{mode}'. Use mode='search'.")
        direction = _optional_str(args, "direction")
        directions = args.get("directions")
        if direction is not None and directions is not None:
            raise ValueError("Specify either 'direction' or 'directions', not both.")
        if directions is not None:
            if (
                not isinstance(directions, list)
                or not directions
                or not all(isinstance(d, str) and d.strip() for d in directions)
            ):
                raise ValueError("Parameter 'directions' must be a non-empty array of strings.")
        raw_history = args.get("history", "exclude")
        history = "exclude" if raw_history is None else raw_history
        match_mode = _optional_str(args, "match_mode") or "any"
        with_owner_context = _optional_bool(args, "with_owner_context", False)
        compact = _optional_bool(args, "compact", True)
        scopes = args.get("scopes")
        limit = _int_param(args, "limit", 10, minimum=1, maximum=100)
        warnings = []
        hits = search.unified_search(
            self.root,
            query,
            limit=limit,
            scopes=scopes,
            direction=direction,
            directions=directions,
            history=history,
            match_mode=match_mode,
            warnings=warnings,
        )
        if compact:
            hits = mcp_compact.compact_search_hits(hits, query)
        result = {"items": hits, "total": len(hits)}
        if warnings:
            result["warnings"] = warnings
        if with_owner_context:
            ctx_limit = min(limit, 20)
            result["ownerContext"] = brief.owner_context(org_graph.owner_context(self.root, limit=ctx_limit))
        return result

    def _tool_read_lines(self, args):
        items = args.get("items")
        numbered = _optional_bool(args, "numbered", True)
        has_single = any(args.get(k) is not None for k in ("path", "start", "end"))
        if items is not None:
            if has_single:
                raise ValueError("Specify either 'items' or ('path', 'start', 'end'), not both.")
            if not isinstance(items, list) or not 1 <= len(items) <= 15:
                raise ValueError("Parameter 'items' must be a list of 1 to 15 read requests.")
            parsed = []
            total_requested = 0
            for idx, entry in enumerate(items):
                if not isinstance(entry, dict):
                    raise ValueError(f"Item #{idx + 1} in 'items' must be an object.")
                path = _require_str(entry, "path")
                start = _int_param(entry, "start", required=True, minimum=1)
                end = _int_param(entry, "end", required=True, minimum=1)
                if end < start:
                    raise ValueError(f"Item #{idx + 1}: 'end' must be >= 'start'.")
                span = end - start + 1
                total_requested += span
                parsed.append((path, start, end))
            if total_requested > 600:
                raise ValueError("Total requested lines across batch 'items' must not exceed 600.")
            results = []
            errors = 0
            for path, start, end in parsed:
                try:
                    results.append(search.read_lines(self.root, path, start, end, numbered=numbered))
                except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
                    errors += 1
                    results.append({
                        "path": path,
                        "start": start,
                        "end": end,
                        "error": _format_error(exc, self._effective_lang()),
                    })
            return {"items": results, "total": len(results), "errors": errors}
        path = _require_str(args, "path")
        start = _int_param(args, "start", required=True, minimum=1)
        end = _int_param(args, "end", required=True, minimum=1)
        return search.read_lines(self.root, path, start, end, numbered=numbered)

    def _tool_record_get(self, args):
        record_id = _optional_str(args, "id")
        if record_id is not None:
            if _optional_bool(args, "brief", False):
                return brief.record(workspace.Workspace(self.root).get_record(record_id, current=True))
            path = storage.find_record(self.root, record_id)
            record = storage.read_record(path)
            state_store.apply_revision(self.root, record)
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
        limit = _int_param(args, "limit", 10, minimum=1, maximum=100)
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
        if action == "promote_to_project":
            title = _optional_str(args, "title") or _optional_str(args, "new_title")
            if not title:
                raise ValueError("Parameter 'title' is required for promote_to_project.")
            return lifecycle.promote_to_project(
                self.root,
                _require_str(args, "id"),
                _require_str(args, "revision"),
                title,
                entry_ids=args.get("entry_ids"),
                desk_texts=args.get("desk_texts"),
                summary=_optional_str(args, "summary"),
                status=_optional_str(args, "status"),
                due=_optional_str(args, "due"),
                project_start=_optional_str(args, "project_start"),
                next_step=_optional_str(args, "next_step"),
                close_desk_items=_optional_bool(args, "close_desk_items", True),
                dry_run=dry_run,
                request_id=_optional_str(args, "request_id"),
            )
        raise ValueError(f"Unsupported record_lifecycle action '{action}'.")

    def _tool_inbox_manage(self, args):
        action = _require_str(args, "action")
        max_limit = 80 if action in ("read", "original") else 100
        limit = _int_param(args, "limit", 10, minimum=1, maximum=max_limit)
        offset = _int_param(args, "offset", 0, minimum=0)
        if action == "capture_text":
            return capture.Capture(self.root).save_text(
                _require_str(args, "text"),
                _optional_str(args, "title"),
            )
        if action == "capture_file":
            raw_path = _require_str(args, "file_path")
            if "\0" in raw_path:
                raise ValueError("Укажите путь к обычному файлу.")
            file_path = Path(raw_path).expanduser()
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            try:
                fd = os.open(file_path, flags)
            except OSError as exc:
                raise ValueError("Укажите путь к обычному файлу.") from exc
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError("Укажите путь к обычному файлу.")
                data = stream.read(capture.MAX_FILE_BYTES + 1)
            saved = capture.Capture(self.root).save_file(file_path.name, data)
            if _optional_bool(args, "ocr", False) and extract_text.is_extractable(saved["path"]):
                saved["extracted"] = extract_text.extract_inbox_text(
                    self.root,
                    saved["path"],
                    max_pages=_int_param(args, "max_pages", extract_text.DEFAULT_MAX_PAGES, minimum=1, maximum=extract_text.MAX_PAGES_LIMIT),
                    language=self._effective_lang(),
                )
            return saved
        if action == "extract_text":
            return extract_text.extract_inbox_text(
                self.root,
                _require_str(args, "path"),
                force=_optional_bool(args, "force", False),
                max_pages=_int_param(args, "max_pages", extract_text.DEFAULT_MAX_PAGES, minimum=1, maximum=extract_text.MAX_PAGES_LIMIT),
                language=self._effective_lang(),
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
        if action == "original":
            source_id = _pick_id(args, "source_id", "id")
            start = _int_param(args, "start", 1, minimum=1)
            column = _int_param(args, "column", 1, minimum=1)
            remaining_only = _optional_bool(args, "remaining", False)
            svc = inbox.Inbox(self.root)
            page = svc.remaining(source_id, start, limit) if remaining_only else svc.original(source_id, start, limit)
            return intake_cli._excerpt(page, column)
        if action == "prepare_chunk":
            start_line = args.get("start_line")
            if start_line is not None and (type(start_line) is not int or start_line < 1):
                raise ValueError("Parameter 'start_line' must be a positive integer.")
            window_size = _int_param(args, "window_size", 40, minimum=10, maximum=60)
            overlap = _int_param(args, "overlap", 5, minimum=0, maximum=10)
            return inbox_chunks.prepare_chunk(
                self.root,
                path=_optional_str(args, "path"),
                start_line=start_line,
                window_size=window_size,
                overlap=overlap,
                direction=_optional_str(args, "direction"),
                include_krs=_optional_bool(args, "include_krs", True),
            )
        if action == "apply_chunk":
            actions = args.get("actions")
            if not isinstance(actions, list) or not all(isinstance(item, dict) for item in actions):
                raise ValueError("Parameter 'actions' must be an array of objects.")
            suggestions = args.get("suggestions")
            if suggestions is not None and (not isinstance(suggestions, list) or not all(isinstance(item, dict) for item in suggestions)):
                raise ValueError("Parameter 'suggestions' must be an array of objects.")
            return inbox_chunks.apply_chunk(
                self.root,
                chunk_id=_require_str(args, "chunk_id"),
                actions=actions,
                default_context=_optional_bool(args, "default_context", False),
                suggestions=suggestions,
            )
        if action == "process":
            person = _require_dict(args.get("person"), "person")
            if not person:
                raise ValueError("Parameter 'person' must be a non-empty object.")
            facts = args.get("facts")
            if not isinstance(facts, list) or not all(isinstance(item, dict) for item in facts):
                raise ValueError("Parameter 'facts' must be an array of objects.")
            request = {
                "path": _require_str(args, "path"),
                "revision": _require_str(args, "revision"),
                "person": person,
                "facts": facts,
            }
            remaining = _optional_str(args, "remaining")
            if remaining is not None:
                request["remaining"] = remaining
            return inbox.Inbox(self.root).process(request)
        if action == "triage":
            return brief.page(batch.Batch(self.root).triage(), limit, offset)
        if action == "resolve":
            return batch.Batch(self.root).resolve(
                _require_str(args, "id"),
                _require_str(args, "clarification"),
                revision=_optional_str(args, "revision"),
            )
        if action == "apply":
            actions = args.get("actions")
            if not isinstance(actions, list) or not all(isinstance(item, dict) for item in actions):
                raise ValueError("Parameter 'actions' must be an array of objects.")
            plan = {
                "path": _require_str(args, "path"),
                "revision": _require_str(args, "revision"),
                "actions": actions,
            }
            triage_id = _optional_str(args, "triage_id")
            if triage_id is not None:
                plan["triage_id"] = triage_id
            clarification_revision = _optional_str(args, "clarification_revision")
            if clarification_revision is not None:
                plan["clarification_revision"] = clarification_revision
            return batch.Batch(self.root).apply(plan)
        if action == "archive":
            apply_move = _optional_bool(args, "apply", False)
            return inbox_archive.archive_inbox(self.root, apply=apply_move, limit=limit)
        if action == "rules":
            direction = _optional_str(args, "direction")
            rows = routing.Routing(self.root).rules()
            return brief.page((r for r in rows if not direction or r["direction"] == direction), limit, offset)
        if action == "save_rule":
            data = {
                "direction": _require_str(args, "direction"),
                "instructions": _require_str(args, "instructions"),
            }
            if "project_fields" in args and args["project_fields"] is not None:
                data["project_fields"] = args["project_fields"]
            if "direction_fields" in args and args["direction_fields"] is not None:
                data["direction_fields"] = args["direction_fields"]
            if "person_visibilities" in args and args["person_visibilities"] is not None:
                data["person_visibilities"] = args["person_visibilities"]
            revision = _optional_str(args, "revision")
            if revision is not None:
                data["expected_revision"] = revision
            return routing.Routing(self.root).save_rule(data)
        raise ValueError(f"Unsupported inbox_manage action '{action}'.")

    def _tool_people_manage(self, args, *, default_compact=False):
        action = _require_str(args, "action")
        if action == "list":
            limit = _int_param(args, "limit", 20, minimum=1, maximum=100)
            offset = _int_param(args, "offset", 0, minimum=0)
            return org_graph.list_people(
                self.root,
                match=_optional_str(args, "match") or "",
                direction_id=_optional_str(args, "direction"),
                team_id=_optional_str(args, "team_id"),
                subtree=_optional_bool(args, "subtree", False),
                placement=_optional_str(args, "placement"),
                status=_optional_str(args, "status") or "active",
                leads_only=_optional_bool(args, "leads_only", False),
                limit=limit,
                offset=offset,
            )
        if action == "org_tree":
            depth = _int_param(args, "depth", 3, minimum=1, maximum=12)
            compact = _optional_bool(args, "compact", default_compact)
            tree = org_graph.org_tree(
                self.root,
                root_id=_optional_str(args, "root_id"),
                depth=depth,
                include_members=_optional_bool(args, "include_members", False),
                include_inactive=_optional_bool(args, "include_inactive", False),
            )
            return mcp_compact.compact_org_tree(tree) if compact else tree
        if action == "org_chain":
            compact = _optional_bool(args, "compact", default_compact)
            chain = org_graph.org_chain(
                self.root,
                _require_str(args, "id"),
                include_peers=_optional_bool(args, "include_peers", False),
            )
            return mcp_compact.compact_org_chain(chain) if compact else chain
        if action == "org_sync":
            return org_sync.org_sync(
                self.root,
                units=args.get("units"),
                people_items=args.get("people"),
                payload_path=_optional_str(args, "payload_path"),
                mode=_optional_str(args, "mode"),
                default_placement=_optional_str(args, "default_placement"),
                source_path=_optional_str(args, "source_path"),
                dry_run=_optional_bool(args, "dry_run", True),
                plan_hash=_optional_str(args, "plan_hash"),
            )
        if action == "show":
            limit = _int_param(args, "limit", 10, minimum=1, maximum=100)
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
        if action == "evidence":
            return inbox.Inbox(self.root).fact_evidence(
                _require_str(args, "id"),
                _require_str(args, "fact_id"),
                _optional_bool(args, "personal", False),
            )
        if action == "correct":
            updated = people.People(self.root).correct(
                {
                    "id": _require_str(args, "id"),
                    "factId": _require_str(args, "fact_id"),
                    "revision": _require_str(args, "revision"),
                    "text": _require_str(args, "text"),
                    "personal": _optional_bool(args, "personal", False),
                }
            )
            return brief.named_card({key: updated[key] for key in ("id", "name", "path", "revision")})
        if action == "person_update":
            changes = {
                key: args[key]
                for key in ("role", "focus", "contacts", "manager", "status", "aliases", "external_id", "name")
                if key in args
            }
            updated = people.People(self.root).update(
                _require_str(args, "id"),
                _require_str(args, "revision"),
                **changes,
            )
            return brief.named_card({k: updated[k] for k in ("id", "name", "path", "placement", "status", "role", "focus", "contacts", "manager", "aliases", "externalId", "revision") if k in updated})

        service = teams.Teams(self.root)
        if action == "create":
            kind = _optional_str(args, "kind") or "person"
            if kind not in ("person", "team"):
                raise ValueError("Parameter 'kind' must be 'person' or 'team'.")
            name = _require_str(args, "name")
            req_id = _request_id(args)
            if kind == "person":
                created = service.create_person(
                    name,
                    request_id=req_id,
                    placement=_optional_str(args, "placement") or "root",
                    role=_optional_str(args, "role"),
                    focus=_optional_str(args, "focus"),
                    contacts=args.get("contacts"),
                    status=_optional_str(args, "status"),
                    external_id=_optional_str(args, "external_id"),
                    aliases=args.get("aliases"),
                    manager=_optional_str(args, "manager"),
                )
            else:
                created = service.create(
                    name,
                    request_id=req_id,
                    group_kind=_optional_str(args, "group_kind"),
                    summary=_optional_str(args, "summary"),
                    parent=_optional_str(args, "parent"),
                    leads=args.get("leads"),
                    status=_optional_str(args, "status"),
                    aliases=args.get("aliases"),
                    external_id=_optional_str(args, "external_id"),
                )
            return brief.named_card({k: created[k] for k in ("id", "name", "path", "placement", "status", "groupKind", "revision") if k in created})
        if action == "teams":
            limit = _int_param(args, "limit", 20, minimum=1, maximum=100)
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
            limit = _int_param(args, "limit", 20, minimum=1, maximum=100)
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
        if action == "team_rename":
            result = service.rename(
                _require_str(args, "id"),
                _require_str(args, "name"),
                _require_str(args, "revision"),
            )
            return brief.named_card({k: result[k] for k in ("id", "name", "path", "revision", "total") if k in result})
        if action == "team_update":
            changes = {
                key: args[key]
                for key in ("parent", "leads", "group_kind", "summary", "status", "aliases", "external_id", "name")
                if key in args
            }
            result = service.update(
                _require_str(args, "id"),
                _require_str(args, "revision"),
                **changes,
            )
            return brief.named_card({k: result[k] for k in ("id", "name", "path", "groupKind", "status", "summary", "parent", "leads", "aliases", "externalId", "revision", "total") if k in result})
        if action == "owner_context":
            limit = _int_param(args, "limit", 10, minimum=1, maximum=100)
            offset = _int_param(args, "offset", 0, minimum=0)
            changes = {key: args[key] for key in ("owner", "team") if key in args}
            if changes:
                revision = _require_str(args, "revision")
                result = service.set_context(revision=revision, **changes)
                receipt = {
                    k: result[k] for k in ("owner", "team", "ownerLine", "teamLine", "path", "revision", "total")
                }
                return brief.owner_context(receipt)
            return brief.owner_context(org_graph.owner_context(self.root, limit=limit, offset=offset))
        if action == "review_packet":
            limit = _int_param(args, "limit", 20, minimum=1, maximum=100)
            compact = _optional_bool(args, "compact", default_compact)
            pkt = direction_analytics.person_review_packet(
                self.root,
                _require_str(args, "id"),
                start=_optional_str(args, "start"),
                end=_optional_str(args, "end"),
                personal=_optional_bool(args, "personal", False),
                limit=limit,
            )
            return mcp_compact.compact_review_packet(pkt) if compact else pkt
        raise ValueError(f"Unsupported people_manage action '{action}'.")

    def _tool_project_updates(self, args, *, default_compact=False):
        action = _require_str(args, "action")
        project_id = _require_str(args, "id")
        if action == "read":
            limit = _int_param(args, "limit", 5, minimum=1, maximum=100)
            offset = _int_param(args, "offset", 0, minimum=0)
            include_archived = _optional_bool(args, "include_archived", True)
            compact = _optional_bool(args, "compact", default_compact)
            result = project_updates.read_updates(
                self.root,
                project_id,
                limit=limit,
                offset=offset,
                start=_optional_str(args, "start"),
                end=_optional_str(args, "end"),
                include_archived=include_archived,
            )
            if compact:
                return mcp_compact.compact_project_updates(result)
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
        elif action == "close_desk":
            result = project_updates.close_desk(
                self.root,
                project_id,
                revision=_require_str(args, "revision"),
                entry_id=_optional_str(args, "entry_id"),
                text=_optional_str(args, "text"),
                actor=_optional_str(args, "actor") or "ai",
                resolution=_optional_str(args, "resolution"),
                date=_optional_str(args, "date"),
                sources=args.get("sources"),
                record_event=_optional_bool(args, "record_event", True),
            )
        elif action == "archive_history":
            return history_archive.rotate(
                self.root,
                project_id,
                as_of=_optional_str(args, "as_of"),
                apply=_optional_str(args, "apply"),
                reviewed_links=args.get("reviewed_links"),
                auto_archive=_optional_bool(args, "auto_archive", False),
            )
        else:
            raise ValueError(f"Unsupported project_updates action '{action}'.")

        for row in [result["brief"], *result.get("desk", ()), *result["events"]]:
            if row:
                brief.clip_fields(row, ("text",))
        return result

    def _tool_plan_gantt(self, args):
        return mcp_planning.tool_plan_gantt(self.root, args)

    def _tool_task_manage(self, args):
        return mcp_planning.tool_task_manage(self.root, args)

    def _tool_okr_manage(self, args):
        return mcp_planning.tool_okr_manage(self.root, args)

    def _tool_report_manage(self, args, *, default_compact=False):
        action = _require_str(args, "action")
        limit = _int_param(args, "limit", 20, minimum=1, maximum=100)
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
        if action == "source":
            return reports.read_issue_source(
                self.root,
                _require_str(args, "id"),
                _int_param(args, "index", required=True, minimum=0),
            )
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
            limit_wr = _int_param(args, "limit", brief.DEFAULT_LIMIT, minimum=1, maximum=100)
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
        if action == "period_events":
            compact = _optional_bool(args, "compact", default_compact)
            res = direction_analytics.period_events(
                self.root,
                start=_require_str(args, "start"),
                end=_require_str(args, "end"),
                direction=_optional_str(args, "direction"),
                include_directions=_optional_bool(args, "include_directions", True),
                include_projects=_optional_bool(args, "include_projects", True),
                include_desk=_optional_bool(args, "include_desk", False),
                limit=limit,
                offset=offset,
            )
            return mcp_compact.compact_period_events(res) if compact else res
        raise ValueError(f"Unsupported report_manage action '{action}'.")

    def _tool_vault_check(self, args):
        action = _optional_str(args, "action") or "check"
        limit = _int_param(args, "limit", brief.DEFAULT_LIMIT, minimum=1, maximum=100)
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
        if action == "rebuild":
            search.rebuild(self.root)
            return {"vault": str(self.root), "index": "rebuilt"}
        if action == "migrate_state":
            return state_migrate.migrate_state(
                self.root,
                apply=_optional_bool(args, "apply", False),
                strip_markdown=_optional_bool(args, "strip_markdown", False),
                rebind_citations=_optional_bool(args, "rebind_citations", True),
            )
        if action == "init":
            lang = _optional_str(args, "language")
            if lang is not None and lang not in web_language.LANGUAGES:
                raise ValueError("Parameter 'language' must be 'ru' or 'en'.")
            storage.initialize(self.root, language=lang or self.lang)
            payload = {
                "vault": str(self.root),
                "initialized": True,
                "language": storage.vault_language(self.root),
            }
            if _optional_bool(args, "with_skills", False):
                payload["skills"] = skills_install.install_skills(
                    self.root,
                    language=lang or self.lang,
                    force=_optional_bool(args, "force", False),
                )
            return payload
        if action == "install_skills":
            lang = _optional_str(args, "language")
            if lang is not None and lang not in web_language.LANGUAGES:
                raise ValueError("Parameter 'language' must be 'ru' or 'en'.")
            return skills_install.install_skills(
                self.root,
                language=lang or self.lang,
                force=_optional_bool(args, "force", False),
            )
        if action == "verify_citations":
            return self._verify_citations(args.get("citations"))
        raise ValueError(f"Unsupported vault_check action '{action}'.")

    def _tool_inbox_read(self, args):
        action = _require_str(args, "action")
        allowed = {"list", "new", "read", "original", "triage", "rules", "prepare_chunk"}
        if action not in allowed:
            raise ValueError(f"Action '{action}' is not read-only; use inbox_manage for writes.")
        return self._tool_inbox_manage(args)

    def _tool_people_read(self, args):
        action = _require_str(args, "action")
        allowed = {"list", "show", "teams", "team_show", "org_tree", "org_chain", "owner_context", "evidence", "review_packet"}
        if action not in allowed:
            raise ValueError(f"Action '{action}' is not read-only; use people_manage for writes.")
        if action == "owner_context" and ({"owner", "team", "revision"} & args.keys()):
            raise ValueError("Modifying owner context is not allowed in people_read; use people_manage.")
        return self._tool_people_manage(args, default_compact=True)

    def _tool_plan_read(self, args):
        action = _require_str(args, "action")
        plan_actions = {
            "list", "view", "project_gantt", "offplan_gantt", "feedback",
            "tree", "project_history", "activity", "unpackaged_activity", "work_suggestions",
        }
        if action in plan_actions:
            return mcp_planning.tool_plan_gantt(self.root, args, default_compact=True)
        if action == "task_list":
            return self._tool_task_manage({**args, "action": "list"})
        if action == "task_show":
            return self._tool_task_manage({**args, "action": "show"})
        if action == "task_scenario":
            if "revision" in args or _optional_bool(args, "apply", False):
                raise ValueError("Applying a forecast scenario is not allowed in plan_read; use task_manage.")
            clean = {k: v for k, v in args.items() if k not in ("revision", "apply")}
            return self._tool_task_manage({**clean, "action": "scenario"})
        if action == "task_readiness":
            if any(k in args for k in ("value", "count", "revision", "source", "sources")):
                raise ValueError("Recording task readiness is not allowed in plan_read; use task_manage.")
            return self._tool_task_manage({**args, "action": "readiness"})
        if action == "project_updates":
            return self._tool_project_updates({**args, "action": "read"}, default_compact=True)
        raise ValueError(f"Action '{action}' is not supported in plan_read.")

    def _tool_okr_read(self, args):
        action = _require_str(args, "action")
        allowed = {"board", "list", "show", "progress", "criterion_show", "unpackaged_activity", "work_suggestions"}
        if action not in allowed:
            raise ValueError(f"Action '{action}' is not read-only; use okr_manage for writes.")
        return mcp_planning.tool_okr_manage(self.root, args, default_compact=True)

    def _tool_report_read(self, args):
        action = _require_str(args, "action")
        allowed = {"list", "show", "source", "templates", "series", "weekly_review", "period_events"}
        if action not in allowed:
            raise ValueError(f"Action '{action}' is not read-only; use report_manage for writes.")
        if action == "templates" and args.get("body") is not None:
            raise ValueError("Saving a report template is not allowed in report_read; use report_manage.")
        if action == "series" and args.get("title") is not None:
            raise ValueError("Creating a report series is not allowed in report_read; use report_manage.")
        if action == "weekly_review" and _optional_bool(args, "save", False):
            raise ValueError("Saving a weekly review is not allowed in report_read; use report_manage.")
        clean = {**args, "save": False} if action == "weekly_review" else args
        return self._tool_report_manage(clean, default_compact=True)

    def _tool_vault_inspect(self, args):
        action = _optional_str(args, "action") or "check"
        if action == "check":
            snapshot = _optional_str(args, "snapshot")
            if snapshot == "new":
                raise ValueError("Creating a check snapshot writes to disk; omit snapshot or use vault_check.")
            return self._tool_vault_check({**args, "action": "check"})
        if action == "verify_citations":
            return self._verify_citations(args.get("citations"))
        if action == "find_references":
            return lifecycle.find_references(self.root, _require_str(args, "id"))
        if action == "migrate_state_preview":
            return state_migrate.migrate_state(self.root, apply=False, strip_markdown=False)
        raise ValueError(f"Unsupported vault_inspect action '{action}'.")

    def _verify_citations(self, citations):
        if not isinstance(citations, list) or not 1 <= len(citations) <= 20:
            raise ValueError("Parameter 'citations' must be a list of 1 to 20 citation objects.")
        lang = self._effective_lang()
        reader = None
        results = []
        verified = 0
        failed = 0
        for index, raw in enumerate(citations):
            if not isinstance(raw, dict):
                failed += 1
                results.append({"index": index, "available": False, "error": "Citation entry must be an object."})
                continue
            has_card = raw.get("id") is not None or raw.get("ref") is not None
            has_path = raw.get("path") is not None
            if has_card and has_path:
                failed += 1
                results.append({
                    "index": index,
                    "available": False,
                    "error": "Provide either ('id', 'line', 'ref') or ('path', 'line', optional 'quote'), not both.",
                })
                continue
            if has_card:
                if reader is None:
                    reader = vault_query.WorkspaceQuery(self.root)
                try:
                    record, source = reader.open_citation(raw)
                    item = {
                        "index": index,
                        "available": True,
                        "kind": "card",
                        "id": record["id"],
                        "title": record["title"],
                        "path": source["path"],
                        "start": source["start"],
                        "end": source.get("end", source["start"]),
                        "lines": source["lines"],
                    }
                    if "evidence" in source:
                        item["evidence"] = source["evidence"]
                    verified += 1
                    results.append(item)
                except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
                    failed += 1
                    results.append({
                        "index": index,
                        "available": False,
                        "kind": "card",
                        "id": raw.get("id"),
                        "line": raw.get("line"),
                        "error": _format_error(exc, lang),
                    })
                continue
            if has_path:
                try:
                    rel_path = _require_str(raw, "path")
                    line = _int_param(raw, "line", required=True, minimum=1)
                    quote_text = _optional_str(raw, "quote")
                    excerpt = search.read_lines(self.root, rel_path, line, line)
                    actual = excerpt["text"]
                    item = {
                        "index": index,
                        "available": True,
                        "kind": "path",
                        "path": excerpt["path"],
                        "line": excerpt["start"],
                        "text": actual,
                    }
                    if quote_text is not None:
                        q_norm = " ".join(quote_text.split())
                        a_norm = " ".join(actual.split())
                        matched = bool(q_norm) and (quote_text in actual or q_norm in a_norm)
                        item["quoteMatched"] = matched
                        if not matched:
                            item["available"] = False
                            item["error"] = (
                                "Saved quotation does not match the current line text."
                                if lang == "en"
                                else "Сохранённая цитата не совпадает с текущим текстом строки."
                            )
                    if item["available"]:
                        verified += 1
                    else:
                        failed += 1
                    results.append(item)
                except (ValueError, FileNotFoundError, OSError, UnicodeError) as exc:
                    failed += 1
                    results.append({
                        "index": index,
                        "available": False,
                        "kind": "path",
                        "path": raw.get("path"),
                        "line": raw.get("line"),
                        "error": _format_error(exc, lang),
                    })
                continue
            failed += 1
            results.append({
                "index": index,
                "available": False,
                "error": "Citation must specify either ('id', 'line', 'ref') or ('path', 'line').",
            })
        return {
            "items": results,
            "total": len(results),
            "verified": verified,
            "failed": failed,
            "allVerified": failed == 0,
        }

    def _tool_open_web(self, args):
        view = _optional_str(args, "view") or "overview"
        record_id = _optional_str(args, "id")
        present = _optional_bool(args, "present", False)
        lang = _optional_str(args, "lang")
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("Parameter 'lang' must be 'ru' or 'en'.")
        open_browser = _optional_bool(args, "open_browser", False)
        restart = _optional_bool(args, "restart", False)

        fragment = self._web_hash(view, record_id, present)
        origin, port, restarted, port_fallback = self._ensure_web_server(lang=lang, restart=restart)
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
        payload = {"url": url, "origin": origin, "port": port, "running": True}
        if restarted:
            payload["restarted"] = True
        if port_fallback:
            payload["requestedPort"] = self.web_port
            payload["portFallback"] = True
            payload["warning"] = (
                f"Port {self.web_port} is already in use by another process; started on port {port}."
                if self._effective_lang() == "en"
                else f"Порт {self.web_port} занят другим процессом; веб-оболочка запущена на порту {port}."
            )
        return payload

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
            "inbox_read": self._tool_inbox_read,
            "people_read": self._tool_people_read,
            "plan_read": self._tool_plan_read,
            "okr_read": self._tool_okr_read,
            "report_read": self._tool_report_read,
            "vault_inspect": self._tool_vault_inspect,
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
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}],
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
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": org_graph.build_server_instructions(self.root, SERVER_INSTRUCTIONS),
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

        if method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"resources": mcp_extensions.list_resources(self._effective_lang())},
            }

        if method == "resources/templates/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"resourceTemplates": mcp_extensions.list_resource_templates(self._effective_lang())},
            }

        if method == "resources/read":
            if not isinstance(params, dict) or not isinstance(params.get("uri"), str):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
            try:
                with redirect_stdout(sys.stderr):
                    res = mcp_extensions.read_resource(self, params["uri"])
                return {"jsonrpc": "2.0", "id": req_id, "result": res}
            except mcp_extensions.MCPProtocolError as exc:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": exc.code, "message": exc.message}}

        if method == "prompts/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"prompts": mcp_extensions.list_prompts(self._effective_lang())},
            }

        if method == "prompts/get":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
            try:
                res = mcp_extensions.get_prompt(
                    params["name"],
                    params.get("arguments"),
                    lang=self._effective_lang(),
                )
                return {"jsonrpc": "2.0", "id": req_id, "result": res}
            except mcp_extensions.MCPProtocolError as exc:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": exc.code, "message": exc.message}}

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
    if root.exists() and not root.is_dir():
        print(f"Vault path is not a directory: {root}", file=sys.stderr)
        return 1
    if not root.exists() and not root.parent.is_dir():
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
