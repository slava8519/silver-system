"""Stdio JSON-RPC 2.0 MCP server for a Second Brain Markdown vault."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
from typing import Any, Sequence, TextIO
from urllib.parse import quote
import webbrowser

from . import mcp_extensions, tool_registry
from .mcp_arguments import validate_dry_run
from .mcp_planning_common import CascadeArguments
from ..gateway_guard import directory_binding, gateway_binding
from ..web import web_language, webserver, work_control
from ...core.api import ConflictError, require_import_scope, vault_language
from ...people.api import build_server_instructions
from ...planning import api as planning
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


_FIELDS = {t["name"]: frozenset(t["inputSchema"]["properties"]) for t in tool_definitions()}


@dataclass(frozen=True)
class WebLaunch:
    port: int
    reused: bool = False
    restarted: bool = False
    fallback: bool = False


class SecondBrainMCPServer:
    """In-process and stdio dispatcher for Second Brain MCP tools."""

    def __init__(self, vault_root: str | Path, *, lang: str | None = None, web_port: int = 0) -> None:
        self.root = Path(vault_root).expanduser().absolute().resolve()
        self.binding = gateway_binding(self.root)
        self._directory = directory_binding(self.root) if self.root.is_dir() else None
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("Choose English (en) or Russian (ru).")
        if type(web_port) is not int or not 0 <= web_port <= 65535:
            raise ValueError("Web port must be an integer between 0 and 65535.")
        self.lang = lang
        self.web_port = web_port
        self._started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._web_lock = threading.Lock()
        self._httpd: webserver.VaultHTTPServer | None = None
        self._web_thread: threading.Thread | None = None

    def _server_diagnostics(self) -> dict[str, Any]:
        with self._web_lock:
            if self._httpd is not None and self._web_thread is not None and self._web_thread.is_alive():
                port: int | None = self._httpd.server_port
            else:
                port = work_control.running_port(self.root, self.binding)
        return {
            "name": SERVER_NAME,
            "version": SERVER_VERSION,
            "vault": str(self.root),
            "lang": self._effective_lang(),
            "startedAt": self._started_at,
            "configuredWebPort": self.web_port,
            "webRunning": port is not None,
            "webPort": port,
            "webUrl": f"http://127.0.0.1:{port}/" if port is not None else None,
        }

    def close(self) -> None:
        with self._web_lock:
            if self._httpd is not None and self._httpd.dashboard is not None:
                # The Gateway state directory may already have been removed.
                with suppress(OSError, ValueError):
                    with work_control.launch_lock(self._httpd.dashboard.path, create=False):
                        self._stop_web()
            if self._httpd is not None:
                self._stop_web(unregister=False)

    def _stop_web(self, *, unregister: bool = True) -> None:
        httpd, thread = self._httpd, self._web_thread
        self._httpd, self._web_thread = None, None
        webserver.stop_background(httpd, thread)
        if unregister and httpd is not None and httpd.dashboard is not None:
            httpd.dashboard.discard()

    def _effective_lang(self) -> str:
        resolved: str = self.lang or vault_language(self.root)
        return resolved

    def _start_web(self, path: Path, lang: str | None) -> tuple[int, bool]:
        def start(port: int) -> tuple[webserver.VaultHTTPServer, threading.Thread]:
            return webserver.start_background(
                self.root, port=port, mode="work", language=lang or self.lang, binding=self.binding,
            )

        fallback = False
        try:
            httpd, thread = start(self.web_port)
        except OSError as exc:
            if not self.web_port or exc.errno != errno.EADDRINUSE:
                raise
            httpd, thread = start(0)
            fallback = True
        try:
            httpd.dashboard = work_control.Endpoint(path, httpd.server_port)
            httpd.dashboard.publish()
        except BaseException:
            webserver.stop_background(httpd, thread)
            raise
        self._httpd, self._web_thread = httpd, thread
        return httpd.server_port, fallback

    def _ensure_web_server(self, lang: str | None, *, restart: bool) -> WebLaunch:
        with self._web_lock:
            path = work_control.dashboard_path(self.root, self.binding)
            with work_control.launch_lock(path):
                if self.binding is not None and not self.binding.current():
                    raise ValueError("stale_profile")
                restarted = False
                if self._httpd is not None:
                    alive = self._web_thread is not None and self._web_thread.is_alive()
                    if alive and not restart and self._httpd.dashboard and self._httpd.dashboard.path == path:
                        return WebLaunch(self._httpd.server_port, reused=True)
                    self._stop_web()
                    restarted = restart and alive
                port = work_control.find_dashboard(path)
                if port is not None:
                    if restart:
                        raise ValueError(
                            "Restart the dashboard in the chat that started it."
                            if self._effective_lang() == "en" else
                            "Перезапустите веб-оболочку в том чате, который её запустил."
                        )
                    return WebLaunch(port, reused=True)
                port, fallback = self._start_web(path, lang)
                return WebLaunch(port, restarted=restarted, fallback=fallback)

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
        if view == "gateway":
            return f"#gateway?environment={quote(record_id, safe='')}" if record_id else "#gateway"
        return f"#{view}"

    def tool_vault_overview(self, args: dict[str, Any]) -> dict[str, Any]:
        validate_dry_run("vault_overview", args)
        return tool_registry.tool_vault_overview(
            self.root,
            args,
            server_diagnostics=self._server_diagnostics,
        )

    def tool_record_get(self, args: dict[str, Any]) -> dict[str, Any]:
        validate_dry_run("record_get", args)
        return tool_registry.tool_record_get(self.root, args)

    def tool_inbox_manage(self, args: dict[str, Any]) -> dict[str, Any]:
        validate_dry_run("inbox_manage", args)
        if args.get("action") == "capture_file":
            require_import_scope(require_str(args, "file_path"), approved=False)
        return tool_registry.tool_inbox_manage(self.root, args, lang=self._effective_lang())

    def tool_people_manage(self, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
        validate_dry_run("people_manage", args)
        if "payload_path" in args:
            require_import_scope(require_str(args, "payload_path"), approved=False)
        return tool_registry.tool_people_manage(self.root, args, default_compact=default_compact)

    def tool_plan_gantt(self, args: dict[str, Any]) -> dict[str, Any]:
        validate_dry_run("plan_gantt", args)
        return tool_registry.tool_plan_gantt(self.root, args)

    def tool_okr_manage(self, args: dict[str, Any]) -> dict[str, Any]:
        validate_dry_run("okr_manage", args)
        return tool_registry.tool_okr_manage(self.root, args)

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
        confirmation = optional_str(args, "confirmation_id")
        if confirmation is not None:
            if view != "gateway" or record_id is not None or not re.fullmatch("[0-9a-f]{24}", confirmation):
                raise ValueError("Expected a Gateway confirmation ID with view=gateway and no id.")
            fragment = f"#gateway?confirmation={confirmation}"
        launch = self._ensure_web_server(lang=lang, restart=restart)
        port = launch.port
        origin = f"http://127.0.0.1:{port}"
        query = f"?lang={lang}" if lang is not None else ""
        url = f"{origin}/{query}{fragment}"
        if open_browser:
            privileged = work_control.browser_launch(self.root, self.binding, port, query, fragment)
            try:
                if sys.platform == "darwin":
                    subprocess.run(["/usr/bin/open", privileged], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, check=True, timeout=5)
                elif not webbrowser.open(privileged):
                    raise ValueError("dashboard_browser_unavailable")
            except (subprocess.SubprocessError, OSError, webbrowser.Error):
                # Browser launch exceptions can contain the single-use owner URL.
                raise ValueError("dashboard_browser_unavailable") from None
        payload: dict[str, Any] = {"url": url, "origin": origin, "port": port, "running": True}
        if launch.reused:
            payload["reused"] = True
        if launch.restarted:
            payload["restarted"] = True
        if launch.fallback:
            payload["requestedPort"] = self.web_port
            payload["portFallback"] = True
            payload["warning"] = (
                f"Port {self.web_port} is already in use by another process; started on port {port}."
                if self._effective_lang() == "en"
                else f"Порт {self.web_port} занят другим процессом; веб-оболочка запущена на порту {port}."
            )
        return payload

    def _tool_error(self, message: str, exc: Exception | None = None) -> dict[str, Any]:
        reply: dict[str, Any] = {"content": [{"type": "text", "text": message}], "isError": True}
        if self.binding is not None:
            category = "refused"
            if isinstance(exc, ConflictError):
                category = "conflict"
            elif isinstance(exc, (OSError, sqlite3.Error, TypeError, UnicodeError)):
                category = "technical"
            reply["_meta"] = {"second-brain/error": category}
        return reply

    def _current_directory(self) -> bool:
        try:
            if self._directory is None:
                return not self.root.exists()  # A new vault can be created with vault_check(init).
            return directory_binding(self.root) == self._directory
        except (OSError, ValueError, RuntimeError):
            return False

    def _directory_error(self) -> str:
        if self.lang == "en":
            return "Vault folder replaced or unavailable. Restart the server for the selected vault."
        return "Папка хранилища заменена или недоступна. Перезапустите сервер для выбранного хранилища."

    def call_tool(self, name: str, arguments: Any, *, meta: Any = None) -> dict[str, Any]:
        if not self._current_directory():
            return self._tool_error(self._directory_error())
        if self.binding is not None and ((self.binding.restricted and name != "record_get") or name == "ops_undo"):
            return self._tool_error("Method not found")
        handlers = tool_registry.build_tool_handlers(
            self.root,
            default_lang=self.lang,
            effective_lang=self._effective_lang,
            server_diagnostics=self._server_diagnostics,
            open_web=self._tool_open_web,
        )
        handler = handlers.get(name)
        if handler is None:
            return self._tool_error(f"Unknown tool: {name}")
        try:
            args = require_dict(arguments)
            validate_dry_run(name, args)
            unknown = args.keys() - _FIELDS[name]
            if unknown:
                raise ValueError(f"Unknown parameter for {name}: {min(map(str, unknown))[:80]}")
            approved = bool(self.binding and isinstance(meta, dict) and meta.get("second-brain/approved") is True)
            capture = name == "inbox_manage" and args.get("action") == "capture_file"
            if capture or (name == "people_manage" and "payload_path" in args):
                if self.binding is not None and not approved:
                    raise ValueError("Gateway approval is required for path imports.")
                field = "file_path" if capture else "payload_path"
                require_import_scope(require_str(args, field), approved=approved)
            if approved and args.get("action") in ("close_with_cascade", "set_resolution", "criterion_resolve"):
                # Only a bound Gateway worker receives a verified approval. Keep
                # explicit flags and the actual writer's identity independent.
                args = {"owner_confirmed": True, **args}
            if self.binding and args.get("action") == "close_with_cascade":
                args = CascadeArguments(args, meta)
            with redirect_stdout(sys.stderr):
                result = handler(args)
            if self._directory is None and name == "vault_check" and args.get("action") == "init":
                self._directory = directory_binding(self.root)
            if not isinstance(result, dict):
                result = {"result": result}
            revision = result.pop("cascadeRevision", None) if isinstance(args, CascadeArguments) else None
            reply: dict[str, Any] = {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}],
                "structuredContent": result,
                "isError": False,
            }
            if revision:
                reply["_meta"] = {"second-brain/cascade": revision}
            return reply
        except (ValueError, FileNotFoundError, OSError, sqlite3.Error, UnicodeError, TypeError) as exc:
            message = format_error(exc, self._effective_lang())
            return self._tool_error(message, exc)

    def handle_message(self, raw_line: str) -> dict[str, Any] | None:
        if not raw_line.strip():
            return None
        try:
            msg = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc.msg}"}}
        except (ValueError, RecursionError):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON parser limit exceeded"}}

        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            req_id = msg.get("id") if isinstance(msg, dict) and isinstance(msg.get("id"), (str, int)) else None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request"}}

        try:
            return self._dispatch(msg)
        except Exception:
            # Keep the stdio session alive without echoing paths or data from internal errors.
            if "id" not in msg:
                return None
            return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": "Internal error"}}

    def _dispatch(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg["method"]
        has_id = "id" in msg
        req_id = msg.get("id")
        params = msg.get("params")

        if method == "notifications/initialized" or (not has_id and method.startswith("notifications/")):
            return None
        if not has_id:
            return None

        if method != "tools/call" and not self._current_directory():
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": self._directory_error()}}

        restricted = self.binding is not None and self.binding.restricted
        if method == "initialize":
            client_version = params.get("protocolVersion") if isinstance(params, dict) else None
            protocol = (
                client_version
                if client_version in SUPPORTED_PROTOCOL_VERSIONS
                else SUPPORTED_PROTOCOL_VERSIONS[0]
            )
            result: dict[str, Any] = {
                "protocolVersion": protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
            if not restricted:
                result["capabilities"]["resources"] = {"subscribe": False, "listChanged": False}
                result["capabilities"]["prompts"] = {"listChanged": False}
                result["instructions"] = build_server_instructions(self.root, SERVER_INSTRUCTIONS)
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            tools = tool_definitions()
            if restricted:
                tools = [tool for tool in tools if tool["name"] == "record_get"]
            elif self.binding is not None:
                tools = [tool for tool in tools if tool["name"] != "ops_undo"]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}

        if restricted and (method != "tools/call" or not isinstance(params, dict) or params.get("name") != "record_get"):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "Method not found"}}

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": self.call_tool(params["name"], params.get("arguments"), meta=params.get("_meta")),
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
            if server.binding is not None and not server.binding.current():
                break
            response = server.handle_message(line)
            if response is not None:
                try:
                    try:
                        out_stream.write(json.dumps(response, ensure_ascii=False) + "\n")
                    except UnicodeEncodeError:
                        # An escaped unpaired surrogate in an incoming value can be echoed in an error.
                        out_stream.write(json.dumps(response, ensure_ascii=True) + "\n")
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
