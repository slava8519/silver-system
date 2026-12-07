"""Local HTTP transport for the working vault."""

from datetime import date, timedelta
import hashlib
import hmac
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import socket
import sqlite3
import threading
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import attention, brief, check_snapshots, direction_analytics, extract_text, lifecycle, okr_web, report_web, state_store, storage, text_utils, web_language, work_control
from .batch import Batch
from .capture import Capture, CaptureTooLarge, MAX_FILE_BYTES, MAX_TEXT_BYTES
from .citations import line_ref
from .cycles import Cycles
from .dependencies import Dependencies
from .direction_overview import direction_overview
from .gantt import Gantt
from .gantt_feedback import GanttFeedback
from .gantt_group_cards import work_events
from .gantt_groups import GanttGroups
from .guide_web import handbook
from .history_archive import rotate
from .inbox import Inbox
from .inbox_activity import inbox_activity
from .offplan_gantt import OffplanGantt
from .okr import KeyResults
from .okr_progress import Progress, enrich_card
from . import org_graph
from .people import People
from .plan_dates import Deadlines
from .plan_scope import set_scope
from .plan_tree import set_parent
from .planning import Planning
from .project_activity import ProjectActivity
from .project_feedback import ProjectFeedback
from .project_gantt import ProjectGantt
from .project_membership import ProjectMembership
from .project_updates import close_desk, read_updates, write_update
from .query import WorkspaceQuery
from .relation_map import RelationMap
from .reports import read_issue_source
from .routing import Routing
from .schedule import Schedule
from .search import unified_search, visible_body_lines
from .teams import Teams
from .vault_check import check_vault
from .weekly_report import published_issues
from .workspace import Workspace

WEB = Path(__file__).resolve().parent / "web"
_STATIC_ASSET_EXTENSIONS = {".css", ".js", ".jpg", ".jpeg", ".webp", ".png", ".svg", ".ico", ".woff2"}
_STATIC_CACHE_CONTROL = "private, max-age=300"


class VaultHTTPServer(ThreadingHTTPServer):
    # Older Python versions queue only five connections; parallel module imports
    # can then lose a socket before the browser finishes loading the workspace.
    request_queue_size = socket.SOMAXCONN


class Handler(BaseHTTPRequestHandler):
    language = "ru"
    save_language = False

    def _text(self, russian, english):
        return english if self.language == "en" else russian

    def _source_document(self, title, content, back, label):
        brand = self._text("Второй мозг", "Second Brain")
        switch = web_language.switch_link(self.path, self.language)
        return f"""<!doctype html>
<html lang="{self.language}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · {brand}</title><link rel="icon" href="data:,"><link rel="stylesheet" href="/app.css">
<script type="module" src="/language-switch.js"></script></head>
<body><main><p><a class="back-link" href="{escape(back, quote=True)}">← {escape(label)}</a> · {switch}</p>
<article class="panel"><h1 class="panel-heading">{escape(title)}</h1>{content}</article></main></body></html>""".encode()

    def log_message(self, format, *args):
        pass

    @staticmethod
    def _etag_matches(header_value, etag):
        if not header_value or not etag:
            return False
        for candidate in header_value.split(","):
            token = candidate.strip()
            if token == "*":
                return True
            if token.startswith("W/"):
                token = token[2:].strip()
            if token == etag:
                return True
        return False

    def _send_not_modified(self, etag, cache_control):
        self.send_response(304)
        self.send_header("Content-Language", self.language)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()

    def _send(self, status, data, content_type="application/json; charset=utf-8", *, download=None,
              cache_control="no-store", etag=None):
        if self.language == "en" and isinstance(data, dict):
            data = web_language.english_response(getattr(self, "api_path", ""), data)
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Language", self.language)
        if self.save_language:
            name = web_language.cookie_name(self.server.vault_binding)
            self.send_header("Set-Cookie", f"{name}={self.language}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax")
        if download is not None:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(download, safe=""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        if etag is not None:
            self.send_header("ETag", etag)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def _body(self, limit, *, allow_empty=False):
        length = int(self.headers.get("Content-Length", "-1"))
        if length > limit:
            self._send(413, {"error": "Материал превышает допустимый размер."})
            return None
        if length < 0 or (length == 0 and not allow_empty):
            raise ValueError("Запрос не содержит данных для сохранения.")
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("Передача прервалась до получения всех данных.")
        return body

    def _dispatch(self, post):
        host = self.headers.get("Host", "")
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            allowed.update(("localhost", "127.0.0.1"))
        if host not in allowed or self.headers.get("Origin", f"http://{host}") != f"http://{host}":
            self._send(403, {"error": "Запрос разрешён только из локальной оболочки."})
            return
        url = urlsplit(self.path)
        path = url.path
        self.api_path = path
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        document = path in ("/", "/about.html", "/guide") or path.startswith(("/source/", "/evidence/", "/original/", "/report-source/"))
        self.language = web_language.request_language(self.headers, params, self.server.vault_binding, self.server.language)
        self.save_language = not post and document and params.get("lang") in web_language.LANGUAGES
        binding = self.headers.get("X-Brain-Vault")
        if binding is not None and binding != self.server.vault_binding:
            raise storage.ConflictError("На этом порту открыто другое хранилище. Обновите страницу.")
        if post:
            capture_text = path == "/api/inbox/text"
            if path == "/api/inbox/file":
                if self.headers.get_content_type() != "application/octet-stream":
                    self._send(415, {"error": "Передайте содержимое файла."})
                    return
                content = self._body(MAX_FILE_BYTES, allow_empty=True)
                if content is not None:
                    self._send(201, Capture(self.server.vault.root).save_file(params.get("name"), content))
                return
            if self.headers.get_content_type() != "application/json":
                self._send(415, {"error": "Ожидался запрос JSON."})
                return
            # JSON escapes can use six bytes for one character of pasted text.
            json_limit = 6 * MAX_TEXT_BYTES + 4096 if capture_text else 64000
            if path in ("/api/reports/issue", "/api/reports/template", "/api/reports/edit",
                        "/api/records/create", "/api/records/edit"):
                json_limit = 3 * 1024 * 1024  # Includes Markdown, citations and JSON Unicode escapes.
            content = self._body(json_limit)
            if content is None:
                return
            data = json.loads(content)
            if not isinstance(data, dict):
                raise ValueError("Ожидался объект JSON.")
            if path == "/api/project-history/archive":
                if (not {"id", "revision"} <= data.keys() or data.keys() - {"id", "revision", "asOf"}
                        or not isinstance(data["revision"], str) or not data["revision"]):
                    raise ValueError("Для архивации подтвердите предпросмотр этого проекта.")
                self._send(200, rotate(self.server.vault.root, data["id"], as_of=data.get("asOf"), apply=data["revision"]))
                return
            if path == "/api/work/stop" and self.server.work_control:
                proof = data.get("proof")
                if (set(data) != {"instance", "proof"} or data["instance"] != self.server.work_control
                        or binding != self.server.vault_binding or not isinstance(proof, str)
                        or not proof.isascii() or not hmac.compare_digest(proof, self.server.stop_proof)):
                    self._send(403, {"error": "Не удалось подтвердить остановку этой рабочей оболочки."})
                    return
                self._send(200, {"stopping": True})
                self.server.shutdown()
                return
            if self._team_request(path, data, post=True):
                return
            if self._planning_request(path, data, post=True):
                return
            if path.startswith("/api/reports/"):
                self._send(200, report_web.write(self.server.vault.root, path.removeprefix("/api/reports/"), data,
                                                 language=self.language))
                return
            if capture_text:
                if data.keys() - {"text", "title"}:
                    raise ValueError("Для заметки передайте текст и при желании название.")
                self._send(201, Capture(self.server.vault.root).save_text(data.get("text"), data.get("title")))
                return
            if path == "/api/citation":
                _, source = self.server.reader.open_citation(data)
                self._send(200, source)
                return
            if path == "/api/records/create":
                self._send(201, self.server.vault.create_record(data))
                return
            if path == "/api/records/edit":
                self._send(200, self.server.vault.edit_record(data))
                return
            if path == "/api/project-brief":
                if data.keys() != {"id", "text", "revision"}:
                    raise ValueError("Укажите карточку, текст сводки и прочитанную версию.")
                result = write_update(self.server.vault.root, data["id"], field="brief", text=data["text"],
                                      revision=data["revision"], actor="manual")
                self._send(200, result)
                return
            if path == "/api/stream/desk":
                action = data.get("action")
                if action == "add":
                    if not {"action", "id", "text", "revision"} <= data.keys() or data.keys() - {"action", "id", "text", "revision", "date"}:
                        raise ValueError("Для добавления пункта «На столе» укажите id, text и revision.")
                    result = write_update(self.server.vault.root, data["id"], field="desk", text=data["text"],
                                          revision=data["revision"], date=data.get("date"), actor="manual")
                    self._send(200, result)
                    return
                if action == "close":
                    allowed = {"action", "id", "revision", "entryId", "text", "resolution", "date", "recordEvent"}
                    if not {"action", "id", "revision"} <= data.keys() or data.keys() - allowed:
                        raise ValueError("Для закрытия пункта «На столе» укажите id, revision и entryId или text.")
                    result = close_desk(
                        self.server.vault.root, data["id"], revision=data["revision"],
                        entry_id=data.get("entryId"), text=data.get("text"), actor="manual",
                        resolution=data.get("resolution"), date=data.get("date"),
                        record_event=data.get("recordEvent", True),
                    )
                    self._send(200, result)
                    return
                raise ValueError("Для /api/stream/desk укажите action: add или close.")
            if path == "/api/lifecycle/promote-to-project":
                allowed = {
                    "id", "revision", "title", "entryIds", "deskTexts", "summary",
                    "status", "due", "projectStart", "nextStep", "closeDeskItems", "dryRun", "requestId",
                }
                if not {"id", "revision", "title"} <= data.keys() or data.keys() - allowed:
                    raise ValueError("Для выделения проекта укажите id направления, revision и title.")
                result = lifecycle.promote_to_project(
                    self.server.vault.root,
                    data["id"],
                    data["revision"],
                    data["title"],
                    entry_ids=data.get("entryIds"),
                    desk_texts=data.get("deskTexts"),
                    summary=data.get("summary"),
                    status=data.get("status"),
                    due=data.get("due"),
                    project_start=data.get("projectStart"),
                    next_step=data.get("nextStep"),
                    close_desk_items=data.get("closeDeskItems", True),
                    dry_run=data.get("dryRun", False),
                    request_id=data.get("requestId"),
                )
                self._send(200 if data.get("dryRun") else 201, result)
                return
            if path == "/api/inbox/process":
                self._send(200, Inbox(self.server.vault.root).process(data))
                return
            if path == "/api/inbox/ocr":
                if data.keys() - {"path", "force", "maxPages"}:
                    raise ValueError("Для распознавания укажите путь к изображению или PDF во входящих.")
                force = data.get("force", False)
                if type(force) is not bool:
                    raise ValueError("Параметр force должен быть логическим.")
                max_pages = data.get("maxPages", extract_text.DEFAULT_MAX_PAGES)
                self._send(
                    200,
                    extract_text.extract_inbox_text(
                        self.server.vault.root,
                        data.get("path"),
                        force=force,
                        max_pages=max_pages,
                        language=self.language,
                    ),
                )
                return
            if path == "/api/inbox/resolve":
                self._send(200, Batch(self.server.vault.root).resolve(data.get("id"), data.get("clarification"),
                                                                     revision=data.get("revision")))
                return
            if path == "/api/inbox/rule":
                self._send(200, Routing(self.server.vault.root).save_rule(data))
                return
            if path == "/api/person/correct":
                self._send(200, self.server.people.correct(data))
                return
        elif path == "/api/workspace/context":
            self._send(200, self.server.vault.context(directions=params.get("directions") == "1"))
            return
        elif path == "/api/workspace":
            self._send(200, {**self.server.vault.overview(), "root": str(self.server.vault.root)})
            return
        elif path == "/api/search":
            self._send(200, self._unified_search(params))
            return
        elif path == "/api/overview/attention":
            self._send(200, self._overview_attention())
            return
        elif path == "/api/check":
            limit = int(params.get("limit", brief.DEFAULT_LIMIT))
            offset = int(params.get("offset", 0))
            self._send(200, check_vault(self.server.vault.root, limit=limit, offset=offset,
                                        snapshot=params.get("snapshot")))
            return
        elif path == "/api/direction-states":
            result = direction_overview(self.server.vault.root, limit=int(params.get("limit", 5)),
                                        offset=int(params.get("offset", 0)), direction=params.get("direction"))
            self._send(200, result)
            return
        elif path == "/api/inbox/arrivals":
            self._send(200, inbox_activity(self.server.vault.root, kind=params.get("kind"), day=params.get("day"),
                                           limit=int(params.get("limit", 3)), offset=int(params.get("offset", 0))))
            return
        elif path in ("/api/map", "/api/map/source"):
            service = RelationMap(self.server.vault.root)
            if path == "/api/map/source":
                result = service.read_source(params.get("id"), int(params.get("line", 0)), params.get("revision"))
            else:
                action = params.get("action", "home")
                result = service.query(action, id=params.get("id"), group=params.get("group"),
                                       query=params.get("query", ""), offset=int(params.get("offset", 0)),
                                       limit=int(params.get("limit", 5)))
                if action == "focus":
                    result = {**result, "root": str(self.server.vault.root)}
            self._send(200, result)
            return
        elif self._team_request(path, params, post=False):
            return
        elif self._intake_page(path, params):
            return
        elif self._planning_request(path, params, post=False):
            return
        elif path.startswith("/api/reports/"):
            self._send(200, report_web.read(self.server.vault.root, path.removeprefix("/api/reports/"), params,
                                            language=self.language))
            return
        elif path.startswith("/report-source/"):
            identifier = unquote(path.removeprefix("/report-source/"))
            source = read_issue_source(self.server.vault.root, identifier, int(params.get("index", -1)))
            back = "/#reports/issue?id=" + quote(identifier, safe="")
            document = self._source_document(self._text("Источник отчёта", "Report source"),
                                             report_web.source_html(source, self.language), back,
                                             self._text("Выпуск отчёта", "Report issue"))
            self._send(200, document, "text/html; charset=utf-8")
            return
        elif path == "/api/project-history/archive":
            self._send(200, rotate(self.server.vault.root, params.get("id"), as_of=params.get("asOf")))
            return
        elif path == "/api/project-updates":
            result = read_updates(
                self.server.vault.root, params.get("id"),
                start=params.get("start"), end=params.get("end"),
                include_archived=params.get("includeArchived") != "0",
                limit=int(params.get("limit", 5)), offset=int(params.get("offset", 0)),
            )
            self._send(200, result)
            return
        elif path == "/api/record":
            current = params.get("view") == "current"
            if "path" in params:
                target = params["path"]
                try:
                    record = self.server.vault.linked_record(target, short=params.get("short") == "1", current=current)
                except FileNotFoundError:
                    if self.server.vault.root.is_dir():
                        message = f"Документ «{target}» не найден. Проверьте имя или путь в исходной записи."
                    else:
                        message = "Хранилище недоступно. Проверьте, на месте ли его папка."
                    self._send(404, {"error": message})
                    return
            elif params.get("id"):
                record = self.server.vault.get_record(params["id"], current=current, revision=params.get("revision"),
                                                      line=int(params["line"]) if "line" in params else None)
            else:
                raise ValueError("Укажите ID карточки.")
            self._send(200, {**record, "vaultName": self.server.vault.root.name, "root": str(self.server.vault.root)})
            return
        elif path.startswith("/source/"):
            self._show_document(unquote(path[len("/source/"):]), parse_qs(url.query))
            return
        elif path == "/guide":
            html = handbook(params.get("page", "guide"), self.language, self.path)
            self._send(200, html.encode(), "text/html; charset=utf-8")
            return
        elif not path.startswith("/api/"):
            relative = Path(unquote(path.lstrip("/")) or "workspace.html")
            if relative.parts[:1] == ("en",):
                self.language = "en"
                relative = Path(*relative.parts[1:])
            if relative.parts and all(not p.startswith(".") for p in relative.parts):
                file = (WEB / relative).resolve()
                if self.language == "en" and relative.name in ("about.html", "workspace.html") and len(relative.parts) == 1:
                    file = (WEB / "en" / relative).resolve()
                suffix = file.suffix.lower()
                if WEB in file.parents and file.is_file() and (suffix == ".html" or suffix in _STATIC_ASSET_EXTENSIONS):
                    if suffix == ".html":
                        html = file.read_text(encoding="utf-8")
                        if self.language == "en":
                            html = html.replace('type="module" src="/', 'type="module" src="/en/')
                        html = web_language.page_controls(html, self.path, self.language)
                        self._send(200, html.encode(), "text/html; charset=utf-8")
                    else:
                        raw = file.read_bytes()
                        etag = f'"{hashlib.sha256(raw).hexdigest()[:16]}"'
                        if self._etag_matches(self.headers.get("If-None-Match"), etag):
                            self._send_not_modified(etag, _STATIC_CACHE_CONTROL)
                        else:
                            self._send(
                                200,
                                raw,
                                mimetypes.guess_type(file.name)[0] or "application/octet-stream",
                                cache_control=_STATIC_CACHE_CONTROL,
                                etag=etag,
                            )
                    return
        self._send(404, {"error": "Страница не найдена."})

    def _unified_search(self, params):
        root = self.server.vault.root
        query = (params.get("q") or "").strip()
        try:
            limit = int(params.get("limit", "12"))
        except ValueError as error:
            raise ValueError("Укажите целое число результатов.") from error
        limit = max(1, min(limit, 30))
        scope_raw = (params.get("scope") or "").strip()
        scopes = [part.strip() for part in scope_raw.split(",") if part.strip()] if scope_raw else None
        if not query:
            return {"query": "", "items": [], "vaultName": root.name, "root": str(root)}
        items = unified_search(root, query, limit=limit, scopes=scopes)
        task_ids = {item["id"] for item in items if item.get("type") == "task" and item.get("id")}
        task_plans = {}
        task_projects = {}
        if task_ids:
            try:
                planning_svc = Planning(root)
                for summary, members in planning_svc.active_memberships():
                    for member_id in members:
                        if member_id in task_ids and member_id not in task_plans:
                            task_plans[member_id] = summary
                unplanned = task_ids - task_plans.keys()
                if unplanned:
                    for _, _, rec, _ in planning_svc.entries("task", unplanned):
                        if rec.get("project"):
                            task_projects[rec["id"]] = rec["project"]
            except (OSError, ValueError, KeyError):
                pass
        enriched = []
        for item in items:
            entry = dict(item)
            if entry.get("type") == "task" and entry.get("id"):
                tid = entry["id"]
                chosen = task_plans.get(tid)
                if chosen:
                    entry["planId"] = chosen["id"]
                    entry["planTitle"] = chosen.get("title") or ""
                elif tid in task_projects:
                    entry["projectId"] = task_projects[tid]
            enriched.append(entry)
        return {"query": query, "items": enriched, "vaultName": root.name, "root": str(root)}

    def _overview_attention(self):
        return attention.overview_attention(self.server.vault.root)

    def _team_request(self, path, data, *, post):
        reads = {"/api/teams", "/api/team", "/api/person/teams", "/api/people/context",
                 "/api/org/tree", "/api/org/chain"}
        writes = {"/api/people/create", "/api/teams/create", "/api/teams/rename",
                  "/api/teams/member", "/api/teams/update", "/api/people/update", "/api/people/context"}
        if path not in (writes if post else reads):
            return False
        root = self.server.vault.root
        service = Teams(root)
        status = 200
        if not post:
            if path == "/api/org/tree":
                depth = int(data.get("depth", 5))
                result = org_graph.org_tree(
                    root,
                    root_id=data.get("rootId") or None,
                    depth=depth,
                    include_members=data.get("includeMembers") in ("1", "true"),
                    include_inactive=data.get("includeInactive") in ("1", "true"),
                )
            elif path == "/api/org/chain":
                result = org_graph.org_chain(
                    root,
                    data.get("id", ""),
                    include_peers=data.get("includePeers") in ("1", "true"),
                )
            else:
                page = {"limit": int(data.get("limit", 20)), "offset": int(data.get("offset", 0))}
                if path == "/api/teams":
                    result = service.list(match=data.get("match", ""), **page)
                elif path == "/api/team":
                    result = service.show(data.get("id"), **page)
                elif path == "/api/person/teams":
                    result = service.for_person(data.get("id"), match=data.get("match", ""), **page)
                else:
                    result = org_graph.owner_context(root, **page)
        elif path == "/api/people/create":
            allowed = {"name", "requestId", "placement", "role", "focus", "contacts", "status", "manager", "aliases", "externalId"}
            if not {"name", "requestId"}.issubset(data.keys()) or data.keys() - allowed:
                raise ValueError("Для создания укажите имя и ключ запроса.")
            result = service.create_person(
                data["name"],
                request_id=data["requestId"],
                placement=data.get("placement", "root"),
                role=data.get("role"),
                focus=data.get("focus"),
                contacts=data.get("contacts"),
                status=data.get("status"),
                external_id=data.get("externalId"),
                aliases=data.get("aliases"),
                manager=data.get("manager"),
            )
            status = 201
        elif path == "/api/teams/create":
            allowed = {"name", "requestId", "groupKind", "summary", "parent", "leads", "status", "aliases", "externalId"}
            if not {"name", "requestId"}.issubset(data.keys()) or data.keys() - allowed:
                raise ValueError("Для создания укажите имя и ключ запроса.")
            result = service.create(
                data["name"],
                request_id=data["requestId"],
                group_kind=data.get("groupKind"),
                summary=data.get("summary"),
                parent=data.get("parent"),
                leads=data.get("leads"),
                status=data.get("status"),
                aliases=data.get("aliases"),
                external_id=data.get("externalId"),
            )
            status = 201
        elif path == "/api/teams/rename":
            if data.keys() != {"id", "name", "revision"}:
                raise ValueError("Для переименования укажите команду, название и прочитанную версию.")
            result = service.rename(data["id"], data["name"], data["revision"])
        elif path == "/api/teams/member":
            if data.keys() != {"id", "person", "present", "revision"} or type(data["present"]) is not bool:
                raise ValueError("Укажите команду, участника, действие и прочитанную версию.")
            result = service.member(data["id"], data["person"], present=data["present"], revision=data["revision"])
        elif path == "/api/teams/update":
            if "id" not in data or "revision" not in data:
                raise ValueError("Укажите ID подразделения и прочитанную версию.")
            key_map = {
                "parent": "parent", "leads": "leads", "groupKind": "group_kind", "group_kind": "group_kind",
                "summary": "summary", "status": "status", "aliases": "aliases",
                "externalId": "external_id", "external_id": "external_id", "name": "name",
            }
            if data.keys() - {"id", "revision", *key_map}:
                raise ValueError("В запросе обновления подразделения есть неподдерживаемые поля.")
            changes = {key_map[k]: data[k] for k in data if k in key_map}
            result = service.update(data["id"], data["revision"], **changes)
        elif path == "/api/people/update":
            if "id" not in data or "revision" not in data:
                raise ValueError("Укажите ID человека и прочитанную версию.")
            key_map = {
                "role": "role", "focus": "focus", "contacts": "contacts", "manager": "manager",
                "status": "status", "aliases": "aliases", "externalId": "external_id",
                "external_id": "external_id", "name": "name",
            }
            if data.keys() - {"id", "revision", *key_map}:
                raise ValueError("В запросе обновления карточки человека есть неподдерживаемые поля.")
            changes = {key_map[k]: data[k] for k in data if k in key_map}
            result = People(root).update(data["id"], data["revision"], **changes)
        else:
            if "revision" not in data or not ({"owner", "team"} & data.keys()) or data.keys() - {"revision", "owner", "team"}:
                raise ValueError("Укажите прочитанную версию профиля и выбор человека или команды.")
            result = service.set_context(**data)
        self._send(status, result)
        return True

    def _planning_request(self, path, data, *, post):
        if not path.startswith("/api/plan"):
            return False
        row_actions = {"/api/plan/task/edit", "/api/plan/dependency", "/api/plan/okr/readiness",
                       "/api/plan/due/preview", "/api/plan/due/apply",
                       "/api/plan/schedule/preview", "/api/plan/schedule/apply",
                       "/api/plan/scenario/preview", "/api/plan/scenario/apply"}
        context_keys = data.keys() & {"planId", "projectId"}
        if post and context_keys and path in row_actions:
            root = self.server.vault.root
            if len(context_keys) != 1:
                raise ValueError("Укажите одно представление, из которого открыта работа.")
            with storage.vault_lock(root, write=not path.endswith("/preview")):
                planning = Planning(root)
                if "projectId" in context_keys:
                    project_id = data["projectId"]
                    if not isinstance(project_id, str) or not project_id:
                        raise ValueError("Укажите проект.")
                    try:
                        project = storage.read_record(storage.find_record(root, project_id))
                    except FileNotFoundError as error:
                        raise storage.ConflictError("Карточка проекта больше недоступна. Обновите Гант.") from error
                    if project["type"] != "project":
                        raise storage.ConflictError("Карточка проекта изменилась. Обновите Гант.")
                    if planning.task(data.get("id"))["project"] != project_id:
                        raise storage.ConflictError("Работа больше не входит в этот проект. Обновите Гант.")
                else:
                    plan = planning.view(data["planId"])
                    if plan["status"] == "closed":
                        raise storage.ConflictError("План уже закрыт. Для изменения работы откройте текущую карточку.")
                    if not any(row["id"] == data.get("id") for row in plan["items"]):
                        raise storage.ConflictError("Состав плана изменился. Откройте план заново.")
                result = self._plan_data(path, {k: v for k, v in data.items() if k not in context_keys},
                                         post=True, gantt_view=True)
        else:
            result = self._plan_data(path, data, post=post)
        if result is None:
            return False
        self._send(200, result)
        return True

    def _plan_data(self, path, data, *, post, gantt_view=False):

        root = self.server.vault.root
        identifier = data.get("id")
        if not post and path == "/api/planning-vault":
            result = {"root": str(root), "name": root.name, "binding": self.server.vault_binding}
            if self.server.work_control:
                result["workControl"] = self.server.work_control
        elif not post and path == "/api/plans":
            result = {"items": Planning(root).plans(), "name": root.name, "root": str(root)}
        elif not post and path == "/api/plan/activity":
            result = ProjectActivity(root).catalog()
        elif post and path == "/api/plan/project-membership":
            if data.keys() != {"id", "projectId", "present", "revision"} or type(data["present"]) is not bool:
                raise ValueError("Укажите план, проект, действие и прочитанную версию плана.")
            result = ProjectMembership(root).set(identifier, data["projectId"], present=data["present"],
                                                 revision=data["revision"], actor="manual")
        elif post and path == "/api/plan/project-task":
            if data.keys() != {"id", "projectId", "taskId", "revision"}:
                raise ValueError("Укажите план, проект, выбранную работу и прочитанную версию плана.")
            result = ProjectMembership(root).add_task(identifier, data["projectId"], data["taskId"],
                                                       revision=data["revision"], actor="manual")
        elif not post and path in ("/api/plan/feedback", "/api/plan/project-history"):
            limit, offset = int(data.get("limit", brief.DEFAULT_LIMIT)), int(data.get("offset", 0))
            if not 1 <= limit <= 100 or offset < 0:
                raise ValueError("Укажите от 1 до 100 записей и неотрицательное смещение.")
            if path.endswith("/feedback"):
                result = brief.page(GanttFeedback(root).pending(data.get("planId")), limit, offset)
            else:
                if data.get("pending", "0") not in ("0", "1"):
                    raise ValueError("Для несверенной истории укажите pending=1.")
                result = ProjectFeedback(root).history(identifier, pending=data.get("pending") == "1",
                                                       limit=limit, offset=offset)
        elif post and path == "/api/plan/reviewed":
            if data.keys() != {"id", "token"}:
                raise ValueError("Укажите ID и отпечаток прочитанных ручных правок.")
            result = GanttFeedback(root).acknowledge(identifier, data["token"])
        elif not post and path == "/api/plan/project-gantt":
            result = {"name": root.name, "root": str(root), **ProjectGantt(root).view(identifier)}
        elif not post and path == "/api/plan/offplan-gantt":
            result = {
                "name": root.name,
                "root": str(root),
                **OffplanGantt(root).view(
                    direction=data.get("direction") or None,
                    include_standalone=data.get("includeStandalone") == "1",
                    include_completed=data.get("includeCompleted") == "1",
                ),
            }
        elif not post and path == "/api/plan/suggestions":
            limit = int(data.get("limit", 20))
            result = direction_analytics.work_suggestions(
                root,
                start=data.get("start") or None,
                end=data.get("end") or None,
                direction=data.get("direction") or None,
                plan_id=data.get("planId") or None,
                limit=limit,
            )
        elif post and path == "/api/plan/project-work":
            if (not {"title", "kind", "projectId", "requestId"} <= data.keys()
                    or data.keys() - {"title", "kind", "projectId", "requestId", "due"}
                    or not isinstance(data["projectId"], str) or not data["projectId"] or not data["requestId"]):
                raise ValueError("Укажите проект, тип работы, название и ключ запроса.")
            result = Planning(root).create_task(data["title"], kind=data["kind"], project=data["projectId"],
                                                due=data.get("due"), request_id=data["requestId"])
        elif not post and path in ("/api/plan/okrs", "/api/plan/okr"):
            return self._okr_page(root, identifier, catalog=path.endswith("/okrs"))
        elif not post and path == "/api/plan/okr-board":
            result = {"name": root.name, "root": str(root), **KeyResults(root).board(identifier)}
        elif not post and path == "/api/plan/okr-periods":
            return okr_web.periods(root)
        elif not post and path in ("/api/plan/okr-sources", "/api/plan/okr-source-lines"):
            result = okr_web.source_page(root, path.removeprefix("/api/plan/okr-"), data)
        elif not post and path == "/api/plan/okr/readiness":
            limit, offset = int(data.get("limit", 10)), int(data.get("offset", 0))
            if not 1 <= limit <= 100 or offset < 0:
                raise ValueError("Проверьте размер страницы и смещение.")
            result = Progress(root).readiness(identifier, limit=limit, offset=offset)
        elif post and path in {"/api/plan/okr/" + action for action in
                              ("criterion", "criterion-target", "criterion-weight", "criterion-resolve",
                               "measure", "observe", "weight", "readiness", "rename", "initiative")}:
            return okr_web.write(root, path.rsplit("/", 1)[1], data, gantt_view=gantt_view)
        elif post and path == "/api/plan/close-cascade":
            from . import cascade_close
            allowed = {
                "targetKind", "id", "resolution", "date", "reason", "source",
                "ownerConfirmed", "revision", "includeProject", "includeTasks",
                "includeCriteria", "forceProject", "taskIds", "dryRun",
            }
            if not {"targetKind", "id"} <= data.keys() or data.keys() - allowed:
                raise ValueError("Для каскадного закрытия укажите targetKind и id.")
            return cascade_close.close_with_cascade(
                root,
                target_kind=data["targetKind"],
                target_id=data["id"],
                resolution=data.get("resolution", "measured"),
                date=data.get("date"),
                reason=data.get("reason"),
                source=data.get("source"),
                actor="manual",
                owner_confirmed=data.get("ownerConfirmed", True),
                revision=data.get("revision"),
                include_project=data.get("includeProject", True),
                include_tasks=data.get("includeTasks", True),
                include_criteria=data.get("includeCriteria", True),
                force_project=data.get("forceProject", False),
                task_ids=data.get("taskIds"),
                dry_run=data.get("dryRun", False),
            )
        elif post and path == "/api/plan/resolution":
            from . import cascade_close
            allowed = {"kind", "id", "resolution", "date", "reason", "source", "ownerConfirmed", "revision"}
            if not {"kind", "id", "resolution"} <= data.keys() or data.keys() - allowed:
                raise ValueError("Укажите kind, id и resolution.")
            return cascade_close.resolve_item(
                root,
                kind=data["kind"],
                item_id=data["id"],
                resolution=data["resolution"],
                date=data.get("date"),
                reason=data.get("reason"),
                source=data.get("source"),
                actor="manual",
                owner_confirmed=data.get("ownerConfirmed", True),
                revision=data.get("revision"),
            )
        elif post and path == "/api/plan/scope":
            if data.keys() != {"id", "kind", "rowId", "reason", "revision"}:
                raise ValueError("Укажите план, вид и ID строки, причину или null и прочитанную версию плана.")
            result = set_scope(root, identifier, data["kind"], data["rowId"], data["reason"], data["revision"])
        elif post and path == "/api/plan/parent":
            if data.keys() != {"id", "taskId", "parentId", "revision"}:
                raise ValueError("Укажите план, работу, родителя и версию плана.")
            result = set_parent(Planning(root), identifier, data["taskId"], data["parentId"], data["revision"])
        elif not post and path == "/api/plan/okr-options":
            planning = Planning(root)
            with storage.vault_lock(root, write=False):
                records = {r["id"]: r for r in storage.record_headers(root, ("direction", "project"))}
                tasks = [{key: task[key] for key in ("id", "title", "direction", "project")} for task in planning.tasks()]
                for task in tasks:
                    for parent in ("direction", "project"):
                        task[parent + "Title"] = records.get(task[parent], {}).get("title")
                plans = [{k: p[k] for k in ("id", "title", "status")} for p in planning.plans()]
                active = {p["id"] for p in plans if p["status"] == "active"}
                result = {"directions": [{"id": r["id"], "title": r["title"]} for r in records.values()
                                         if r["type"] == "direction"], "tasks": tasks,
                          "projects": [{k: r.get(k) for k in ("id", "title", "direction")} for r in records.values()
                                       if r["type"] == "project"],
                          "plans": plans, "objectives": [{k: o[k] for k in ("id", "title", "direction", "planId")}
                                                         for o in KeyResults(root).objectives() if o["planId"] in active]}
        elif post and path in ("/api/plan/create", "/api/plan/objective/create",
                               "/api/plan/okr/create", "/api/plan/okr/link", "/api/plan/okr/unlink",
                               "/api/plan/okr/context", "/api/plan/okr/assign"):
            return self._write_plan_okr(root, path, data)
        elif not post and path == "/api/plan":
            result = Gantt(root).view(identifier)
            if result["status"] == "closed":
                try:
                    result["weeklyReviews"] = published_issues(root, identifier)
                except (OSError, ValueError):
                    result["weeklyReviewError"] = "Не удалось прочитать выпуски из Reports."
        elif not post and path == "/api/plan/task":
            result = Gantt(root).detail(identifier)
        elif not post and path == "/api/plan/row-source":
            source = Gantt(root).row_source(data.get("kind"), identifier, data.get("member"))
            result = {"path": source["path"], "start": source["start"]}
        elif not post and path in ("/api/plan/row", "/api/plan/row/events", "/api/plan/row/work-events"):
            limit, offset = int(data.get("limit", 12)), int(data.get("offset", 0))
            if not 1 <= limit <= 100 or offset < 0:
                raise ValueError("Укажите от 1 до 100 событий и неотрицательное смещение.")
            if path.endswith("/work-events"):
                result = work_events(root, data.get("planId"), data.get("kind"), identifier, limit=limit, offset=offset)
            else:
                result = GanttGroups(root).detail(data.get("planId"), data.get("kind"), identifier,
                                                  limit=limit, offset=offset)
        elif post and path == "/api/plan/row/edit":
            required = {"id", "planId", "kind", "revision", "field", "text"}
            if not required <= data.keys() or data.keys() - required - {"date", "sources", "entryId"}:
                raise ValueError("Укажите строку, версию и текст ручной правки.")
            edit = {key: value for key, value in data.items() if key not in ("kind", "planId")}
            result = GanttGroups(root).edit(data["planId"], data["kind"], identifier, {**edit, "actor": "manual"})
        elif not post and path == "/api/plan/task-location":
            planning = Planning(root)
            with storage.vault_lock(root, write=False):
                row = planning.task(identifier)
                result = {"id": row["id"], "path": row["path"], "plans": planning.plans_for_task(identifier)}
        elif post and path in {"/api/plan/close/preview", "/api/plan/close/apply"}:
            preview = path.endswith("/preview")
            if set(data) != ({"id"} if preview else {"id", "revision"}):
                raise ValueError("Для предпросмотра передайте ID плана. Для закрытия добавьте ревизию предпросмотра.")
            cycles = Cycles(root)
            result = cycles.preview(identifier) if preview else cycles.close(identifier, data["revision"])
        elif not post and path == "/api/plan/tasks":
            limit, offset = int(data.get("limit", 10)), int(data.get("offset", 0))
            if not 1 <= limit <= 100 or offset < 0:
                raise ValueError("Укажите от 1 до 100 работ и неотрицательное смещение.")
            query = text_utils.normalize(data.get("match", "").strip())
            rows = ({key: row[key] for key in ("id", "title", "path", "kind", "project", "direction")}
                    for row in Planning(root).tasks() if query in text_utils.normalize(row["title"]))
            result = brief.page(rows, limit, offset)
        elif not post and path == "/api/plan/dependencies":
            result = Dependencies(root).links(identifier)
        elif post and path == "/api/plan/dependency":
            if data.keys() - {"id", "predecessor", "action"} or data.get("action") not in ("add", "remove"):
                raise ValueError("Для зависимости укажите работу, предшественника и действие add или remove.")
            result = Dependencies(root).link(identifier, data.get("predecessor"), remove=data["action"] == "remove",
                                             actor="manual")
        elif post and path == "/api/plan/milestone":
            if data.keys() - {"title", "planId", "project", "direction", "due", "requestId"} or not data.get("requestId"):
                raise ValueError("Передайте план, название вехи и ключ запроса.")
            result = Planning(root).create_task_in_plan(
                data.get("planId"), data.get("title"), kind="milestone",
                project=data.get("project"), direction=data.get("direction"),
                due=data.get("due"), request_id=data["requestId"],
            )
        elif post and path in {"/api/plan/scenario/preview", "/api/plan/scenario/apply"}:
            if data.keys() - {"id", "forecast", "revision"} or not isinstance(data.get("forecast"), str):
                raise ValueError("Для сценария передайте работу и предполагаемую дату завершения.")
            service = Dependencies(root)
            if path.endswith("/preview"):
                result = service.preview(identifier, data["forecast"], actor="manual")
            else:
                result = service.apply(identifier, data["forecast"], data.get("revision"), actor="manual")
        elif not post and path == "/api/plan/events":
            offset = int(data.get("offset", 0))
            if offset < 0:
                raise ValueError("Укажите неотрицательное смещение.")
            card = Gantt(root).detail(identifier, all_entries=True)
            rows = (item for item in card["latest"] if not item.get("deleted"))
            result = {"revision": card["revision"], **brief.page(rows, 12, offset)}
        elif post and path == "/api/plan/task/edit":
            if "actor" in data:
                raise ValueError("Правку в интерфейсе сохраняет владелец.")
            result = Gantt(root).edit({**data, "actor": "manual"})
        elif post and path in {"/api/plan/schedule/preview", "/api/plan/schedule/apply"}:
            if "value" not in data:
                raise ValueError("Передайте дату или null для снятия даты.")
            if data.keys() - {"id", "field", "value", "reason", "sources", "revision"}:
                raise ValueError("Недопустимое поле при изменении даты задачи.")
            schedule = Schedule(root)
            field, value = data.get("field"), data["value"]
            evidence = {"actor": "manual", "reason": data.get("reason"), "sources": data.get("sources")}
            if path.endswith("/preview"):
                result = schedule.preview(identifier, field, value, **evidence)
            else:
                result = schedule.apply(identifier, field, value, data.get("revision"), **evidence)
        elif post and path in {"/api/plan/due/preview", "/api/plan/due/apply"}:
            if "due" not in data:
                raise ValueError("Укажите новый срок или передайте null, чтобы снять его.")
            deadlines = Deadlines(root)
            if path.endswith("/preview"):
                result = deadlines.preview(identifier, data["due"])
            else:
                result = deadlines.apply(identifier, data["due"], data.get("revision"))
        else:
            return None
        return result

    def _write_plan_okr(self, root, path, data):

        if path in ("/api/plan/okr/link", "/api/plan/okr/unlink"):
            if data.keys() != {"id", "taskId", "revision"}:
                raise ValueError("Для связи укажите результат, работу и версию карточки результата.")
            service = KeyResults(root)
            change = service.unlink if path.endswith("/unlink") else service.link
            return change(data["id"], data["taskId"], data["revision"])
        if path == "/api/plan/okr/context":
            if data.keys() != {"id", "projectId", "present", "revision"} or type(data["present"]) is not bool:
                raise ValueError("Выберите проект, действие и версию ключевого результата.")
            return KeyResults(root).context_project(data["id"], data["projectId"], present=data["present"],
                                                    revision=data["revision"])
        if path == "/api/plan/okr/assign":
            if data.keys() != {"id", "objectiveId", "revision"}:
                raise ValueError("Выберите цель и укажите версию карточки результата.")
            return KeyResults(root).assign_objective(data["id"], data["objectiveId"], data["revision"])
        required = {"title", "requestId"}
        optional = set()
        if path == "/api/plan/objective/create":
            required.update(("planId", "direction"))
        elif path == "/api/plan/okr/create":
            required.add("objectiveId")
            optional.update(("unit", "target", "taskIds"))
        if not required <= data.keys() or data.keys() - required - optional or not data["requestId"]:
            raise ValueError("Проверьте поля формы и ключ запроса на создание.")
        if path == "/api/plan/create":
            return Planning(root).create_plan(data["title"], request_id=data["requestId"])
        if path == "/api/plan/objective/create":
            return KeyResults(root).create_objective(data["title"], plan_id=data["planId"],
                                                     direction=data["direction"], request_id=data["requestId"])
        return KeyResults(root).create(data["title"], objective_id=data["objectiveId"], unit=data.get("unit"),
                                       target=data.get("target"), task_ids=data.get("taskIds", []),
                                       request_id=data["requestId"])

    def _okr_page(self, root, identifier, *, catalog):

        service = KeyResults(root)
        with storage.vault_lock(root, write=False):
            rows = service.list() if catalog else [service.show(identifier)]
            if rows:
                wanted = {row["direction"] for row in rows}
                directions = {r["id"]: r["title"] for r in storage.record_headers(root, ("direction",), wanted)}
                for row in rows:
                    row["directionTitle"] = directions.get(row["direction"])
            if catalog:
                for row in rows:
                    if row["measurement"]:
                        reading = row["measurement"]
                        row["measurement"] = {"value": reading["value"], "date": reading["date"],
                                              "sourceUnavailable": bool(reading["source"].get("unavailable"))}
                return {"name": root.name, "items": rows}

            card = rows[0]
            enrich_card(root, card)
            linked = {task["id"]: task for task in card["tasks"]}
            for task in linked.values():
                task["plans"] = []
            if linked:
                for plan, members in Planning(root).memberships(include_closed=True):
                    for task_id in linked.keys() & members:
                        linked[task_id]["plans"].append({"id": plan["id"], "title": plan["title"],
                                                        "status": plan.get("status", "active")})
            return {**card, "name": root.name, "root": str(root)}

    def _intake_page(self, path, params):
        people = self.server.people
        if path == "/api/inbox":
            root = self.server.vault.root
            self._send(200, {"items": Inbox(root).list_items(),
                             "triageOpen": sum(row["status"] in {"open", "damaged"} for row in Batch(root).triage())})
        elif path in ("/api/inbox/triage", "/api/inbox/rules"):
            limit, offset = int(params.get("limit", 10)), int(params.get("offset", 0))
            if not 1 <= limit <= 100 or offset < 0:
                raise ValueError("Укажите от 1 до 100 записей и неотрицательное смещение.")
            root = self.server.vault.root
            rows = Batch(root).triage() if path.endswith("/triage") else Routing(root).rules()
            self._send(200, brief.page(rows, limit, offset))
        elif path == "/api/inbox/preview":
            self._send(200, Inbox(self.server.vault.root).preview(params.get("path", ""),
                       int(params.get("start", 1)), int(params.get("limit", 30))))
        elif path == "/api/people":
            self._send(
                200,
                org_graph.list_people(
                    self.server.vault.root,
                    match=params.get("match", ""),
                    direction_id=params.get("direction"),
                    team_id=params.get("teamId") or None,
                    subtree=params.get("subtree") in ("1", "true"),
                    placement=params.get("placement") or None,
                    status=params.get("status") or "active",
                    leads_only=params.get("leadsOnly") in ("1", "true"),
                    limit=int(params.get("limit", 20)),
                    offset=int(params.get("offset", 0)),
                ),
            )
        elif path == "/api/person":
            card = people.detail(params.get("id", ""), personal=params.get("personal") == "1")
            if "direction" in params:
                card["facts"] = [f for f in card["facts"] if f["direction"] == params["direction"]]
            self._send(200, card)
        elif path.startswith("/evidence/"):
            parts = path.strip("/").split("/")
            if len(parts) != 3:
                raise FileNotFoundError()
            _, person_id, fact_id = parts
            personal = params.get("personal") == "1"
            source = Inbox(self.server.vault.root).fact_evidence(person_id, fact_id, personal)
            back = "/#person/" + quote(person_id, safe="") + ("?personal=1" if personal else "")
            content = (f'<p class="source-path">{escape(source["path"])}</p>'
                       f'<p>{self._text("Строка", "Line")} {source["start"]} · {self._text("подтверждённая цитата", "verified quotation")}</p>'
                       f'<div class="source-line highlight"><code>{escape(source["text"])}</code></div>')
            self._send(200, self._source_document(self._text("Источник факта", "Source of this fact"), content, back,
                                                  self._text("Карточка человека", "Person card")),
                       "text/html; charset=utf-8")
        elif path.startswith("/attachment/"):
            archived, raw = Inbox(self.server.vault.root).attachment(path[len("/attachment/"):])
            self._send(200, raw, "application/octet-stream", download=archived.name)
        elif path.startswith("/original/"):
            source_id = path[len("/original/"):]
            start = int(params.get("start", 1))
            original = Inbox(self.server.vault.root).original(source_id, start=start, limit=30)
            rows = "".join(f'<div class="source-line"><span class="line-number">{line["n"]}</span>'
                           f'<code class="line-text">{escape(line["text"])}</code></div>' for line in original["lines"])
            pages = []
            for number, label in ((max(1, start - 30), self._text("Предыдущие строки", "Previous lines")),
                                  (start + 30, self._text("Следующие строки", "Next lines"))):
                if number != start and number <= original["total"]:
                    pages.append(f'<a href="?start={number}">{label}</a>')
            origin = ""
            if "attachmentId" in original:
                origin = f'<p><a href="/attachment/{original["attachmentId"]}" download>{self._text("Скачать исходное вложение", "Download original attachment")}</a></p>'
            content = f'<p class="source-path">{escape(original["path"])}</p>{origin}{rows}<p>{" · ".join(pages)}</p>'
            self._send(200, self._source_document(self._text("Сохранённый оригинал", "Archived original"), content, "/#inbox",
                                                  self._text("Входящие", "Inbox")),
                       "text/html; charset=utf-8")
        else:
            return False
        return True

    def _show_document(self, record_id, params):
        back, label = "/#overview", self._text("Обзор хранилища", "Vault overview")
        try:
            number = params.get("line", [""])[0]
            number = int(number) if number.isdecimal() else None
            ref = params.get("ref", [None])[0]
            kind = params.get("kind", [None])[0]
            if kind in ("snapshot", "dependency"):
                source = Gantt(self.server.vault.root).row_source(kind, record_id, params.get("member", [None])[0])
                record = source
                visible = [(source["start"], source["text"])]
            elif kind == "task":
                root = self.server.vault.root
                path, raw, record, _ = Planning(root).find("task", record_id)
                if params.get("state", [None])[0] == "1":
                    state_raw = state_store.read_bytes(root, "task", record["id"])
                    if state_raw is None:
                        raise FileNotFoundError("Файл состояния работы не найден.")
                    path = state_store.state_path(root, "task", record["id"])
                    lines = state_raw.decode("utf-8").splitlines()
                else:
                    lines = raw.decode("utf-8").splitlines()
                if not number or not ref:
                    raise ValueError("Для источника работы нужны строка и её отпечаток.")
                if number > len(lines) or line_ref(lines[number-1]) != ref:
                    matches = [i for i, text in enumerate(lines, 1) if line_ref(text) == ref]
                    if len(matches) != 1:
                        raise storage.ConflictError("Строка работы изменилась. Обновите обзор.")
                    number = matches[0]
                source = {"start": number, "path": path.relative_to(root).as_posix()}
                visible = [(number, lines[number-1])]
            else:
                record, source = self.server.reader.open_citation({"id": record_id, "line": number, "ref": ref,
                                                                   "section": params.get("section", [None])[0],
                                                                   "archivePlan": params.get("archivePlan", [None])[0]})
                if source["start"] < record["body_start"]:
                    visible = ((item["n"], item["text"]) for item in source["lines"])
                else:
                    cited = {item["n"]: item["text"] for item in source["lines"]}
                    visible = ((n, cited.get(n, text)) for n, text in visible_body_lines(record))
        except (ValueError, OSError) as error:
            message = str(error) if isinstance(error, ValueError) else "Исходный файл больше не доступен."
            if self.language == "en":
                message = web_language.english_message(message)
            document = self._source_document(self._text("Не удалось открыть источник", "Could not open the source"),
                                             f"<p>{escape(message)}</p>", back, label)
            self._send(409 if isinstance(error, storage.ConflictError) else 404, document, "text/html; charset=utf-8")
            return
        rows = []
        for n, line in visible:
            attrs = 'class="source-line highlight" id="cited-line"' if n == source["start"] else 'class="source-line"'
            rows.append(f'<div {attrs}><span class="line-number">{n}</span><code class="line-text">{escape(line)}</code></div>')
        context = (f'<p class="source-path">{escape(source["path"])}</p>'
                   f'<p class="source-range">{self._text("Строка", "Line")} {source["start"]}</p><div class="source-lines">')
        content = context + "".join(rows) + "</div>"
        if source.get("section") and not params.get("section"):
            content = self._text("<p>В прежней ссылке исходный раздел не записан. Сверьте совпавшую строку с заголовком.</p>",
                                 "<p>This older link has no section. Check the matching line against its heading.</p>") + content
        if "evidenceHref" in source:
            if source["evidence"].get("available") is False:
                content += self._text('<p>Оригинал требует сверки. Сохранённая цитата — ',
                                      '<p>Check the original against this saved quotation: ') + escape(source["evidence"]["quote"]) + '</p>'
            content += f'<p><a href="{escape(source["evidenceHref"], quote=True)}">{self._text("Сверить с оригиналом", "Check the original")}</a></p>'
        document = self._source_document(record["title"], content, back, label)
        self._send(200, document, "text/html; charset=utf-8")

    def _handle(self, post):
        try:
            self._dispatch(post)
        except CaptureTooLarge as error:
            self._send(413, {"error": str(error)})
        except storage.ConflictError as error:
            self._send(409, {"error": str(error)})
        except FileNotFoundError:
            self._send(404, {"error": "Карточка или хранилище больше не доступны."})
        except (ValueError, UnicodeError) as error:
            self._send(400, {"error": str(error)})
        except (OSError, sqlite3.Error):
            self._send(409, {"error": "Файл изменился или недоступен. Обновите страницу и повторите."})

    def do_GET(self):
        self._handle(False)

    def do_POST(self):
        self._handle(True)


class WorkHandler(Handler):
    # Idle browser connections must release their workers during graceful shutdown.
    timeout = 10


def server(root, port=8765, *, mode="work", language=None):
    if language is not None and language not in web_language.LANGUAGES:
        raise ValueError("Choose English (en) or Russian (ru).")
    if not 0 <= port <= 65535:
        raise ValueError("Порт должен быть от 0 до 65535.")
    if mode != "work":
        raise ValueError("Неизвестный режим оболочки.")
    vault = Workspace(root)
    reader = WorkspaceQuery(root)
    people = People(root)
    httpd = VaultHTTPServer(("127.0.0.1", port), WorkHandler)
    httpd.daemon_threads = False  # server_close waits for accepted writes to finish.
    httpd.vault, httpd.reader = vault, reader
    httpd.people = people
    httpd.vault_binding = hashlib.sha256(str(vault.root).encode()).hexdigest()
    httpd.language = language or storage.vault_language(vault.root)
    httpd.work_mode = True
    httpd.work_control = None
    return httpd


def serve(root, port=8766, *, mode="work", language=None):
    with server(root, port, mode=mode, language=language) as httpd, work_control.enable(httpd):
        work_control.watch_parent(httpd)
        selection = f"?lang={language}" if language else ""
        print(f"http://127.0.0.1:{httpd.server_port}/{selection}", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


def start_background(root, port=0, *, mode="work", language=None):
    """Start the local vault HTTP server in a background daemon thread."""
    httpd = server(root, port, mode=mode, language=language)
    started = threading.Event()

    def _serve():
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


def stop_background(httpd, thread=None, *, timeout=5.0):
    """Stop a background vault HTTP server cleanly."""
    if httpd is None:
        return
    try:
        if thread is None or thread.is_alive():
            httpd.shutdown()
    finally:
        httpd.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
