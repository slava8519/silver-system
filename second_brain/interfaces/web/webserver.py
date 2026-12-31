"""Local HTTP transport for the working vault."""

from __future__ import annotations

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
from socketserver import TCPServer
import sqlite3
import threading
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from . import intake_web, personalization_web, planning_web, web_language, work_control, workspace_web
from .work_control import Endpoint
from ..gateway_guard import GatewayBinding, directory_binding
from ...core.api import ConflictError, vault_language
from ...inbox.api import Capture, CaptureTooLarge, MAX_FILE_BYTES, MAX_TEXT_BYTES
from ...people.api import People
from ...search.api import WorkspaceQuery
from ...vault.api import OpLogStorageUnavailableError, OpLogVisibilityError, Workspace

WEB = Path(__file__).resolve().parents[2] / "web"
DEFAULT_WEB_PORT = 8766


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("invalid_fields")
        obj[key] = value
    return obj


def _reject_json_constant(_value: str) -> Any:
    raise ValueError("invalid_fields")


def _parse_strict_json(content: bytes) -> dict[str, Any]:
    data = json.loads(
        content.decode("utf-8"),
        object_pairs_hook=_reject_duplicate_keys,
        parse_constant=_reject_json_constant,
    )
    if not isinstance(data, dict):
        raise ValueError("invalid_fields")
    return data


class VaultHTTPServer(ThreadingHTTPServer):
    # Older Python versions queue only five connections; parallel module imports
    # can then lose a socket before the browser finishes loading the workspace.
    request_queue_size = socket.SOMAXCONN
    max_connections = 64
    vault: Workspace
    reader: WorkspaceQuery
    people: People
    vault_binding: str
    language: str
    work_mode: bool
    owner_panel: personalization_web.OwnerPanel
    owner: work_control.OwnerSession
    work_control: str | None = None
    stop_proof: str = ""
    dashboard: Endpoint | None = None
    gateway: GatewayBinding | None = None
    connections: set[socket.socket]
    connection_lock: threading.Lock
    draining: bool = False

    def server_bind(self) -> None:
        # HTTPServer resolves the host name synchronously. The dashboard only
        # needs the literal loopback address and the port assigned by the OS.
        TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = self.server_address[1]

    def process_request(self, request: socket.socket | tuple[bytes, socket.socket], client_address: Any) -> None:
        if isinstance(request, socket.socket):
            with self.connection_lock:
                if self.draining or len(self.connections) >= self.max_connections:
                    request.close()
                    return
                self.connections.add(request)
        super().process_request(request, client_address)

    def close_request(self, request: socket.socket | tuple[bytes, socket.socket]) -> None:
        if isinstance(request, socket.socket):
            with self.connection_lock:
                self.connections.discard(request)
        super().close_request(request)

    def shutdown(self) -> None:
        self.draining = True
        super().shutdown()

    def release_readers(self) -> None:
        """Stop waiting for speculative browser connections when the MCP owner exits."""
        self.draining = True
        with self.connection_lock:
            for connection in self.connections:
                try:
                    # Handlers that already have a complete request can finish and reply.
                    connection.shutdown(socket.SHUT_RD)
                except OSError:
                    pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: VaultHTTPServer
    api_path: str = ""
    language: str = "ru"
    save_language: bool = False

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send_not_modified(self, etag: str, cache_control: str) -> None:
        self.send_response(304)
        self.send_header("Content-Language", self.language)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        if self.server.draining:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()

    def _send(
        self,
        status: int,
        data: Any,
        content_type: str = "application/json; charset=utf-8",
        *,
        download: str | None = None,
        cache_control: str = "no-store",
        etag: str | None = None,
    ) -> None:
        if content_type.startswith("text/html") and isinstance(data, bytes):
            owner = self.server.owner.authorized(self.headers.get("Cookie", ""))
            tag = f'<meta name="brain-vault" content="{self.server.vault_binding}" data-owner="{int(owner)}">'
            data = data.replace(b"<head>", b"<head>" + tag.encode(), 1)
        if self.language == "en" and isinstance(data, dict):
            data = web_language.english_response(getattr(self, "api_path", ""), data)
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                         "form-action 'self'")
        self.send_header("Content-Language", self.language)
        if self.save_language:
            name = web_language.cookie_name(self.server.vault_binding)
            self.send_header("Set-Cookie", f"{name}={self.language}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax")
        if download is not None:
            from urllib.parse import quote

            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(download, safe=""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        if etag is not None:
            self.send_header("ETag", etag)
        if self.server.draining or status >= 400:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def _body(self, limit: int, *, allow_empty: bool = False) -> bytes | None:
        length = int(self.headers.get("Content-Length", "-1"))
        if length > limit:
            self._send(413, {"error": "Материал превышает допустимый размер."})
            return None
        if length < 0 or (length == 0 and not allow_empty):
            raise ValueError("Запрос не содержит данных для сохранения.")
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("Передача прервалась до получения всех данных.")
        # A slow upload may span a directory swap or a profile revocation.
        self._check_vault()
        return body

    def _check_vault(self) -> None:
        if self.server.gateway is not None and (self.server.draining or not self.server.gateway.current()):
            raise ConflictError("Сеанс Gateway устарел. Откройте панель в новом сеансе.")
        if self.api_path == "/api/work/stop" and self.server.work_control:
            return  # The authenticated stop action doesn't access the vault.
        if directory_binding(self.server.vault.root) != self.server.vault_binding:
            raise ConflictError("Папка хранилища заменена. Перезапустите сервер для выбранного хранилища.")

    def _dispatch_post(self, path: str, params: dict[str, str], binding: str | None) -> None:
        capture_text = path == "/api/inbox/text"
        if path == "/api/inbox/file":
            if self.headers.get_content_type() != "application/octet-stream":
                self._send(415, {"error": "Передайте содержимое файла."})
                return
            content = self._body(MAX_FILE_BYTES, allow_empty=True)
            if content is not None:
                self._send(201, Capture(self.server.vault.root).save_file(params.get("name", ""), content))
            return
        if self.headers.get_content_type() != "application/json":
            self._send(415, {"error": "Ожидался запрос JSON."})
            return
        # JSON escapes can use six bytes for one character of pasted text.
        json_limit = 65536 if path.startswith(("/api/personalization/", "/api/glossary/")) else (
            6 * MAX_TEXT_BYTES + 4096 if capture_text else 64000
        )
        if path in (
            "/api/reports/issue",
            "/api/reports/template",
            "/api/reports/edit",
            "/api/records/create",
            "/api/records/edit",
        ):
            json_limit = 3 * 1024 * 1024  # Includes Markdown, citations and JSON Unicode escapes.
        content = self._body(json_limit)
        if content is None:
            return
        if path.startswith(("/api/personalization/", "/api/glossary/")):
            try:
                data = _parse_strict_json(content)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                if path.startswith(("/api/personalization/context/", "/api/glossary/")):
                    msg = (
                        "Проверьте поля запроса словаря."
                        if path.startswith("/api/glossary/")
                        else "Проверьте поля запроса ситуативных навыков."
                    )
                    self._send(
                        400,
                        {
                            "error": "invalid_fields",
                            "code": "invalid_fields",
                            "message": msg,
                        },
                    )
                    return
                raise
            endpoint = (
                "glossary/" + path.removeprefix("/api/glossary/")
                if path.startswith("/api/glossary/")
                else path.removeprefix("/api/personalization/")
            )
            self._send(*self.server.owner_panel.request(self.server.vault.root, endpoint, data))
            return
        data = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError("Ожидался объект JSON.")
        if path == "/api/work/stop" and self.server.work_control:
            proof = data.get("proof")
            if (
                set(data) != {"instance", "proof"}
                or data["instance"] != self.server.work_control
                or binding != self.server.vault_binding
                or not isinstance(proof, str)
                or not proof.isascii()
                or not hmac.compare_digest(proof, self.server.stop_proof)
            ):
                self._send(403, {"error": "Не удалось подтвердить остановку этой рабочей оболочки."})
                return
            self.server.draining = True
            self._send(200, {"stopping": True})
            self.server.shutdown()
            return
        plan_res = planning_web.planning_request(
            self.server.vault.root,
            path,
            data,
            post=True,
            vault_binding=self.server.vault_binding,
            work_control=self.server.work_control,
        )
        if plan_res is not None:
            status = 202 if plan_res.get("appliedPendingHistory") or plan_res.get("status") == "applied_pending_history" else 200
            self._send(status, plan_res)
            return
        session_scope = self.server.owner.cookie if self.server.owner.authorized(self.headers.get("Cookie", "")) else ""
        ws_res = workspace_web.post_workspace_route(
            self.server.vault, self.server.reader, self.server.people, path, data,
            language=self.language, session_scope=session_scope,
        )
        if ws_res is not None:
            self._send(*ws_res)
            return
        self._send(404, {"error": "Страница не найдена."})

    def _dispatch_get(self, path: str, params: dict[str, str], query_lists: dict[str, list[str]]) -> None:
        if path == work_control.PROBE:
            nonce = params.get("nonce", "")
            endpoint = self.server.dashboard
            if endpoint is None or len(nonce) != 32 or not all(c in "0123456789abcdef" for c in nonce):
                self._send(404, {})
            else:
                self._send(200, endpoint.proof(nonce), "text/plain")
            return
        intake_res = intake_web.intake_or_people_route(
            self.server.vault.root,
            self.server.people,
            path,
            params,
            request_path=self.path,
            language=self.language,
            original_path_decoded=True,
        )
        if intake_res is not None:
            status, payload, content_type, download = intake_res
            self._send(status, payload, content_type, download=download)
            return
        plan_res = planning_web.planning_request(
            self.server.vault.root,
            path,
            params,
            post=False,
            vault_binding=self.server.vault_binding,
            work_control=self.server.work_control,
        )
        if plan_res is not None:
            status = 202 if plan_res.get("appliedPendingHistory") or plan_res.get("status") == "applied_pending_history" else 200
            self._send(status, plan_res)
            return
        session_scope = self.server.owner.cookie if self.server.owner.authorized(self.headers.get("Cookie", "")) else ""
        ws_res = workspace_web.get_workspace_route(
            self.server.vault, path, params, language=self.language, session_scope=session_scope,
        )
        if ws_res is not None:
            self._send(*ws_res)
            return
        if path.startswith("/report-source/"):
            status, document, ctype = intake_web.report_source_document(
                self.server.vault.root,
                unquote(path.removeprefix("/report-source/")),
                int(params.get("index", -1)),
                request_path=self.path,
                language=self.language,
            )
            self._send(status, document, ctype)
            return
        if path.startswith("/source/"):
            status, document, ctype = intake_web.show_source_document(
                self.server.vault.root,
                self.server.reader,
                unquote(path[len("/source/"):]),
                query_lists,
                request_path=self.path,
                language=self.language,
            )
            self._send(status, document, ctype)
            return
        if path == "/guide":
            status, document, ctype = intake_web.guide_document(
                params.get("page", "guide"), request_path=self.path, language=self.language
            )
            self._send(status, document, ctype)
            return
        if not path.startswith("/api/"):
            static_res, effective_lang = intake_web.resolve_static_response(
                WEB, path, self.path, self.headers.get("If-None-Match"), language=self.language
            )
            self.language = effective_lang
            if static_res is not None:
                status, body, ctype, cache_control, etag = static_res
                if status == 304 and etag is not None:
                    self._send_not_modified(etag, cache_control)
                else:
                    self._send(status, body, ctype, cache_control=cache_control, etag=etag)
                return
        self._send(404, {"error": "Страница не найдена."})

    def _dispatch(self, post: bool) -> None:
        host = self.headers.get("Host", "")
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            allowed.update(("localhost", "127.0.0.1"))
        origins = self.headers.get_all("Origin") or []
        sites = self.headers.get_all("Sec-Fetch-Site") or []
        if (host not in allowed or self.headers.get_all("Host") != [host]
                or (origins and origins != [f"http://{host}"])
                or len(self.headers.get_all("X-Brain-Vault") or []) > 1):
            self._send(403, {"error": "Запрос разрешён только из локальной оболочки."})
            return
        url = urlsplit(self.path)
        path = url.path
        self.api_path = path
        arrivals = path == "/api/inbox/arrivals"
        query = parse_qs(url.query, keep_blank_values=arrivals)
        params = {key: values[0] for key, values in query.items()}
        document = path in ("/", "/about.html", "/guide", "/en", "/en/", "/en/about.html") or path.startswith(
            ("/source/", "/evidence/", "/original/", "/report-source/"))
        self.language = web_language.request_language(self.headers, params, self.server.vault_binding, self.server.language)
        self._check_vault()
        self.save_language = not post and document and params.get("lang") in web_language.LANGUAGES
        binding = self.headers.get("X-Brain-Vault")
        if binding is not None and binding != self.server.vault_binding:
            raise ConflictError("На этом порту открыто другое хранилище. Обновите страницу.")
        restricted = self.server.gateway is not None and self.server.gateway.restricted
        settings = path.startswith(("/api/personalization/", "/api/glossary/"))
        is_ops = path == "/api/ops" or path.startswith("/api/ops/")
        is_drafts = path == "/api/drafts" or path.startswith("/api/drafts/")
        private = is_ops or is_drafts or params.get("personal") == "1" or (post and (
            settings
            or self.server.gateway is not None
            or (self.server.dashboard is not None and path != "/api/work/stop")
            or path in ("/api/gateway", "/api/person/correct", "/api/inbox/resolve", "/api/people/update")
        ))
        if (restricted or (settings and (not post or url.query)) or
                (post and path != "/api/work/stop" and (binding != self.server.vault_binding
                 or not origins or (sites and sites != ["same-origin"])))):
            self._send(403, {"error": "Запрос разрешён только из локальной оболочки."})
            return
        if not post and path.startswith("/owner/"):
            if not self.server.owner.redeem(path.removeprefix("/owner/"), self.server.dashboard):
                self._send(403, {"error": "Запрос разрешён только из локальной оболочки."})
                return
            self.send_response(303)
            self.send_header("Set-Cookie", self.server.owner.cookie + "; Path=/; HttpOnly; SameSite=Strict")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Location", "/?lang=" + self.language if params.get("lang") else "/")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            if self.server.draining:
                self.close_connection = True
                self.send_header("Connection", "close")
            self.end_headers()
            return
        if private and not self.server.owner.authorized(self.headers.get("Cookie", "")):
            self._send(403, {"error": "Откройте панель через work --open-browser или по ссылке команды work."})
            return
        if post:
            self._dispatch_post(path, params, binding)
        else:
            if arrivals and any(len(values) != 1 for values in query.values()):
                raise ValueError("Supply each arrivals parameter once.")
            self._dispatch_get(path, params, query)

    def _handle(self, post: bool) -> None:
        try:
            self._dispatch(post)
        except CaptureTooLarge as error:
            self._send(413, {"error": str(error)})
        except OpLogVisibilityError as error:
            self._send(403, {"error": str(error)})
        except OpLogStorageUnavailableError as error:
            self._send(503, {"error": str(error)})
        except ConflictError as error:
            self._send(409, {"error": str(error)})
        except FileNotFoundError:
            if not self.server.vault.root.is_dir():
                self._send(404, {"error": "Хранилище недоступно. Проверьте, на месте ли его папка."})
            else:
                self._send(404, {"error": "Карточка или хранилище больше не доступны."})
        except (ValueError, UnicodeError) as error:
            self._send(400, {"error": str(error)})
        except (OSError, sqlite3.Error):
            self._send(409, {"error": "Файл изменился или недоступен. Обновите страницу и повторите."})

    def do_GET(self) -> None:
        self._handle(False)

    def do_POST(self) -> None:
        self._handle(True)


class WorkHandler(Handler):
    # Idle browser connections must release their workers during graceful shutdown.
    timeout = 10


def server(root: str | Path, port: int = DEFAULT_WEB_PORT, *, mode: str = "work", language: str | None = None) -> VaultHTTPServer:
    if language is not None and language not in web_language.LANGUAGES:
        raise ValueError("Choose English (en) or Russian (ru).")
    if not 0 <= port <= 65535:
        raise ValueError("Порт должен быть от 0 до 65535.")
    if mode != "work":
        raise ValueError("Неизвестный режим оболочки.")
    vault = Workspace(root)
    identity = directory_binding(vault.root)
    reader = WorkspaceQuery(root)
    people = People(root)
    httpd = VaultHTTPServer(("127.0.0.1", port), WorkHandler)
    httpd.daemon_threads = False  # server_close waits for accepted writes to finish.
    httpd.vault, httpd.reader = vault, reader
    httpd.people = people
    httpd.vault_binding = identity
    httpd.language = language or vault_language(vault.root)
    httpd.owner_panel = personalization_web.OwnerPanel()
    httpd.owner = work_control.OwnerSession(httpd.server_port)
    httpd.connection_lock = threading.Lock()
    httpd.connections = set()
    httpd.work_mode = True
    httpd.work_control = None
    return httpd


def serve(
    root: str | Path, port: int = DEFAULT_WEB_PORT, *, mode: str = "work",
    language: str | None = None, open_browser: bool = False,
) -> None:
    with server(root, port, mode=mode, language=language) as httpd, work_control.enable(httpd):
        work_control.watch_parent(httpd)
        selection = f"?lang={language}" if language else ""
        owner = work_control.owner_url(httpd.server_port, httpd.owner.key, selection)
        if open_browser:
            import webbrowser

            try:
                opened = webbrowser.open(owner)
            except (OSError, webbrowser.Error):
                opened = False
            if not opened:
                raise ValueError("Не удалось открыть браузер. Запустите work в личном терминале.")
            print(f"http://127.0.0.1:{httpd.server_port}/{selection}", flush=True)
        else:
            print(owner, flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


def start_background(
    root: str | Path,
    port: int = 0,
    *,
    mode: str = "work",
    language: str | None = None,
    binding: GatewayBinding | None = None,
) -> tuple[VaultHTTPServer, threading.Thread]:
    """Start the local vault HTTP server in a background daemon thread."""
    httpd = server(root, port, mode=mode, language=language)
    httpd.gateway = binding
    started = threading.Event()

    def _serve() -> None:
        started.set()
        httpd.serve_forever(poll_interval=0.1)

    thread = threading.Thread(
        target=_serve,
        name=f"second-brain-web-{httpd.server_port}",
        daemon=True,
    )
    thread.start()
    started.wait(timeout=2.0)
    return httpd, thread


def stop_background(
    httpd: VaultHTTPServer | None,
    thread: threading.Thread | None = None,
    *,
    timeout: float = 5.0,
) -> None:
    """Stop a background vault HTTP server cleanly."""
    if httpd is None:
        return
    try:
        if thread is None or thread.is_alive():
            httpd.shutdown()
    finally:
        if httpd.gateway is not None:
            httpd.release_readers()
        httpd.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
