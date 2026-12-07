"""Stdio JSON-RPC 2.0 MCP server for a Second Brain Markdown vault."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
import errno
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
from typing import Any, Callable, Sequence, TextIO
from urllib.parse import quote
import webbrowser

from . import (
    mcp_extensions,
    mcp_inbox_tools,
    mcp_people_tools,
    mcp_planning,
    mcp_record_tools,
    mcp_report_tools,
    mcp_vault_tools,
    web_language,
    webserver,
)
from .core.api import vault_language
from .planning import api as planning
from .people.api import build_server_instructions
from .mcp_schemas import (
    SERVER_INSTRUCTIONS,
    SERVER_NAME,
    SERVER_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    WEB_VIEWS,
    format_error,
    optional_bool,
    optional_str,
    require_dict,
    require_str,
    tool_definitions as tool_definitions,
)

__all__ = ["SecondBrainMCPServer", "serve_stdio", "main", "tool_definitions"]


class SecondBrainMCPServer:
    """In-process and stdio dispatcher for Second Brain MCP tools."""

    def __init__(self, vault_root: str | Path, *, lang: str | None = None, web_port: int = 0) -> None:
        self.root = Path(vault_root).expanduser().absolute().resolve()
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("Choose English (en) or Russian (ru).")
        if type(web_port) is not int or not 0 <= web_port <= 65535:
            raise ValueError("Web port must be an integer between 0 and 65535.")
        self.lang = lang
        self.web_port = web_port
        self._started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._web_lock = threading.Lock()
        self._httpd: Any = None
        self._web_thread: threading.Thread | None = None

    def _server_diagnostics(self) -> dict[str, Any]:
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

    def close(self) -> None:
        with self._web_lock:
            httpd, thread = self._httpd, self._web_thread
            self._httpd, self._web_thread = None, None
        webserver.stop_background(httpd, thread)

    def _effective_lang(self) -> str:
        resolved: str = self.lang or vault_language(self.root)
        return resolved

    def _ensure_web_server(self, lang: str | None = None, *, restart: bool = False) -> tuple[str, int, bool, bool]:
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
            port = int(self._httpd.server_port)
        origin = f"http://127.0.0.1:{port}"
        return origin, port, restarted, port_fallback

    def _web_hash(self, view: str, record_id: str | None, present: bool) -> str:
        if view not in WEB_VIEWS:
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

    def tool_vault_overview(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_vault_tools.tool_vault_overview(
            self.root,
            args,
            server_diagnostics=self._server_diagnostics,
        )

    def _tool_vault_search(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_vault_tools.tool_vault_search(self.root, args)

    def _tool_read_lines(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_vault_tools.tool_read_lines(self.root, args, lang=self._effective_lang())

    def tool_record_get(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_record_tools.tool_record_get(self.root, args)

    def _tool_record_write(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_record_tools.tool_record_write(self.root, args)

    def _tool_record_lifecycle(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_record_tools.tool_record_lifecycle(self.root, args)

    def tool_inbox_manage(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_inbox_tools.tool_inbox_manage(self.root, args, lang=self._effective_lang())

    def tool_people_manage(self, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
        return mcp_people_tools.tool_people_manage(self.root, args, default_compact=default_compact)

    def _tool_project_updates(self, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
        return mcp_report_tools.tool_project_updates(self.root, args, default_compact=default_compact)

    def tool_plan_gantt(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_planning.tool_plan_gantt(self.root, args)

    def _tool_task_manage(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_planning.tool_task_manage(self.root, args)

    def tool_okr_manage(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_planning.tool_okr_manage(self.root, args)

    def _tool_report_manage(self, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
        return mcp_report_tools.tool_report_manage(self.root, args, default_compact=default_compact)

    def _tool_vault_check(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_vault_tools.tool_vault_check(
            self.root,
            args,
            default_lang=self.lang,
            effective_lang=self._effective_lang(),
        )

    def _tool_inbox_read(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_inbox_tools.tool_inbox_read(self.root, args, lang=self._effective_lang())

    def _tool_people_read(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_people_tools.tool_people_read(self.root, args)

    def _tool_plan_read(self, args: dict[str, Any]) -> dict[str, Any]:
        action = require_str(args, "action")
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
            if "revision" in args or optional_bool(args, "apply", False):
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

    def _tool_okr_read(self, args: dict[str, Any]) -> dict[str, Any]:
        action = require_str(args, "action")
        allowed = {"board", "list", "show", "progress", "criterion_show", "unpackaged_activity", "work_suggestions"}
        if action not in allowed:
            raise ValueError(f"Action '{action}' is not read-only; use okr_manage for writes.")
        return mcp_planning.tool_okr_manage(self.root, args, default_compact=True)

    def _tool_report_read(self, args: dict[str, Any]) -> dict[str, Any]:
        return mcp_report_tools.tool_report_read(self.root, args)

    def _tool_vault_inspect(self, args: dict[str, Any]) -> dict[str, Any] | list[dict[str, Any]]:
        return mcp_vault_tools.tool_vault_inspect(
            self.root,
            args,
            default_lang=self.lang,
            effective_lang=self._effective_lang(),
        )

    def _tool_open_web(self, args: dict[str, Any]) -> dict[str, Any]:
        view = optional_str(args, "view") or "overview"
        record_id = optional_str(args, "id")
        present = optional_bool(args, "present", False)
        lang = optional_str(args, "lang")
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("Parameter 'lang' must be 'ru' or 'en'.")
        open_browser = optional_bool(args, "open_browser", False)
        restart = optional_bool(args, "restart", False)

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
        payload: dict[str, Any] = {"url": url, "origin": origin, "port": port, "running": True}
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

    def call_tool(self, name: str, arguments: Any) -> dict[str, Any]:
        handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "vault_overview": self.tool_vault_overview,
            "vault_search": self._tool_vault_search,
            "read_lines": self._tool_read_lines,
            "record_get": self.tool_record_get,
            "record_write": self._tool_record_write,
            "record_lifecycle": self._tool_record_lifecycle,
            "inbox_manage": self.tool_inbox_manage,
            "people_manage": self.tool_people_manage,
            "project_updates": self._tool_project_updates,
            "plan_gantt": self.tool_plan_gantt,
            "task_manage": self._tool_task_manage,
            "okr_manage": self.tool_okr_manage,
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
            args = require_dict(arguments)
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
            message = format_error(exc, self._effective_lang())
            return {
                "content": [{"type": "text", "text": message}],
                "isError": True,
            }

    def handle_message(self, raw_line: str) -> dict[str, Any] | None:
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
                "instructions": build_server_instructions(self.root, SERVER_INSTRUCTIONS),
            }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tool_definitions()}}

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


def serve_stdio(
    vault_root: str | Path,
    *,
    lang: str | None = None,
    web_port: int = 0,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> None:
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


def main(argv: Sequence[str] | None = None) -> int:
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
