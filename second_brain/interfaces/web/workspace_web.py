"""HTTP adapters for workspace, records, search, inbox writes, and reports JSON routes."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from . import ops_web, report_web, teams_web
from ...core import api as brief
from ...core.citations import line_ref
from ...gateway import api as gateway
from ...inbox import api as extract_text
from ...inbox.api import Batch, Capture, Inbox, Routing, inbox_activity
from ...people.api import People
from ...planning.api import Planning
from ...projects.api import close_desk, direction_overview, read_updates, write_update
from ...search.api import RelationMap, WorkspaceQuery, unified_search_page
from ...vault.api import Workspace, check_vault, history_operation, overview_attention, promote_to_project, rotate


def _plan_target(root: Path, entry: dict[str, Any]) -> None:
    """Resolve plan-specific routes only if the indexed card still owns this path."""
    try:
        path = brief.inside_vault(root, entry["path"])
        if not path.is_file():
            return
        record, _ = brief.parse_record(
            path, path.read_bytes(), kinds=(entry["type"],), optional_scalars=("plan_id", "group_key"),
        )
    except (ValueError, OSError):
        return
    if record["id"] != entry["id"] or not record.get("plan_id"):
        return
    entry["planId"] = record["plan_id"]
    if entry["type"] == "gantt_group" and record.get("group_key"):
        entry["groupKey"] = record["group_key"]


def unified_search_payload(root: Path, params: Mapping[str, str]) -> dict[str, Any]:
    query = (params.get("q") or "").strip()
    try:
        limit = int(params.get("limit", "12"))
    except ValueError as error:
        raise ValueError("Укажите целое число результатов.") from error
    limit = max(1, min(limit, 30))
    scope_raw = (params.get("scope") or "").strip()
    scopes = [part.strip() for part in scope_raw.split(",") if part.strip()] if scope_raw else None
    separate = params.get("cards") == "1"
    result: dict[str, Any] = {"query": query, "items": [], "vaultName": root.name, "root": str(root)}
    if separate:
        result["cards"] = []
    if not query:
        return result
    page = unified_search_page(root, query, limit=limit, scopes=scopes, separate_cards=separate)
    items = page["items"]
    if separate:
        result["cards"] = page["cards"]
    task_ids = {item["id"] for item in items if item.get("type") == "task" and item.get("id")}
    task_plans: dict[str, dict[str, Any]] = {}
    task_projects: dict[str, str] = {}
    task_refs: dict[str, str] = {}
    if task_ids:
        try:
            planning_svc = Planning(root)
            for summary, members in planning_svc.active_memberships():
                for member_id in members:
                    if member_id in task_ids and member_id not in task_plans:
                        task_plans[member_id] = summary
            unplanned = task_ids - task_plans.keys()
            if unplanned:
                by_path = {item["path"]: item for item in items if item.get("type") == "task"}
                for path, raw, rec, _ in planning_svc.entries("task", unplanned):
                    if rec.get("project"):
                        task_projects[rec["id"]] = rec["project"]
                        continue
                    hit = by_path.get(path.relative_to(planning_svc.root).as_posix())
                    if hit and hit["id"] == rec["id"]:
                        # The search index hides comments. Source links use the raw Markdown line.
                        lines = raw.decode("utf-8").splitlines()
                        if 1 <= hit["start"] <= len(lines):
                            task_refs[hit["path"]] = line_ref(lines[hit["start"] - 1])
        except (OSError, ValueError, KeyError):
            pass
    enriched: list[dict[str, Any]] = []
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
            elif entry["path"] in task_refs:
                entry["ref"] = task_refs[entry["path"]]
        elif entry.get("type") in ("objective", "gantt_group") and entry.get("id"):
            _plan_target(root, entry)
        enriched.append(entry)
    return {**result, "items": enriched}


def _post_stream_or_promote(root: Path, path: str, data: Mapping[str, Any]) -> tuple[int, dict[str, Any]] | None:
    if path == "/api/stream/desk":
        action = data.get("action")
        if action == "add":
            if not {"action", "id", "text", "revision"} <= data.keys() or data.keys() - {"action", "id", "text", "revision", "date"}:
                raise ValueError("Для добавления пункта «На столе» укажите id, text и revision.")
            result = write_update(
                root, data["id"], field="desk", text=data["text"],
                revision=data["revision"], date=data.get("date"), actor="manual",
            )
            return 200, result
        if action == "close":
            allowed = {"action", "id", "revision", "entryId", "text", "resolution", "date", "recordEvent"}
            if not {"action", "id", "revision"} <= data.keys() or data.keys() - allowed:
                raise ValueError("Для закрытия пункта «На столе» укажите id, revision и entryId или text.")
            result = close_desk(
                root, data["id"], revision=data["revision"],
                entry_id=data.get("entryId"), text=data.get("text"), actor="manual",
                resolution=data.get("resolution"), date=data.get("date"),
                record_event=data.get("recordEvent", True),
            )
            return 200, result
        raise ValueError("Для /api/stream/desk укажите action: add или close.")
    if path == "/api/lifecycle/promote-to-project":
        allowed = {
            "id", "revision", "title", "entryIds", "deskTexts", "summary",
            "status", "due", "projectStart", "nextStep", "closeDeskItems", "dryRun", "requestId",
        }
        if not {"id", "revision", "title"} <= data.keys() or data.keys() - allowed:
            raise ValueError("Для выделения проекта укажите id направления, revision и title.")
        result = promote_to_project(
            root,
            data["id"],
            data["revision"],
            data["title"],
            entry_ids=data.get("entryIds"),
            desk_texts=data.get("deskTexts"),
            summary=data.get("summary"),
            summary_author="manual",
            status=data.get("status"),
            due=data.get("due"),
            project_start=data.get("projectStart"),
            next_step=data.get("nextStep"),
            close_desk_items=data.get("closeDeskItems", True),
            dry_run=data.get("dryRun", False),
            request_id=data.get("requestId"),
        )
        return (200 if data.get("dryRun") else 201), result
    return None


def post_record_or_report_route(
    vault: Workspace,
    reader: WorkspaceQuery,
    path: str,
    data: Mapping[str, Any],
    *,
    language: str,
) -> tuple[int, dict[str, Any]] | None:
    root = vault.root
    if path == "/api/project-history/archive":
        if (
            not {"id", "revision"} <= data.keys()
            or data.keys() - {"id", "revision", "asOf"}
            or not isinstance(data["revision"], str)
            or not data["revision"]
        ):
            raise ValueError("Для архивации подтвердите предпросмотр этого проекта.")
        return 200, cast("dict[str, Any]", rotate(root, data["id"], as_of=data.get("asOf"), apply=data["revision"]))
    if path.startswith("/api/reports/"):
        return 200, report_web.write(root, path.removeprefix("/api/reports/"), data, language=language)
    if path == "/api/inbox/text":
        if data.keys() - {"text", "title"}:
            raise ValueError("Для заметки передайте текст и при желании название.")
        return 201, Capture(root).save_text(data.get("text", ""), data.get("title"))
    if path == "/api/citation":
        _, source = reader.open_citation(data)
        return 200, cast("dict[str, Any]", source)
    if path == "/api/records/create":
        return 201, cast("dict[str, Any]", vault.create_record(data))
    if path == "/api/records/edit":
        return 200, cast("dict[str, Any]", vault.edit_record(data))
    if path == "/api/project-brief":
        if data.keys() != {"id", "text", "revision"}:
            raise ValueError("Укажите карточку, текст сводки и прочитанную версию.")
        result = write_update(root, data["id"], field="brief", text=data["text"], revision=data["revision"], actor="manual")
        return 200, result
    return _post_stream_or_promote(root, path, data)


def post_inbox_or_person_route(
    root: Path,
    people: People,
    path: str,
    data: Mapping[str, Any],
    *,
    language: str,
) -> tuple[int, dict[str, Any]] | None:
    if path == "/api/inbox/history":
        if data.get("action") not in ("history_preview", "history_apply", "history_undo"):
            raise ValueError("Для поправки укажите предпросмотр, применение или отмену.")
        return 200, history_operation(root, dict(data))
    if path == "/api/inbox/process":
        return 200, Inbox(root).process(data)
    if path == "/api/inbox/ocr":
        if data.keys() - {"path", "force", "maxPages"}:
            raise ValueError("Для распознавания укажите путь к изображению или PDF во входящих.")
        force = data.get("force", False)
        if type(force) is not bool:
            raise ValueError("Параметр force должен быть логическим.")
        max_pages = data.get("maxPages", extract_text.DEFAULT_MAX_PAGES)
        return 200, extract_text.extract_inbox_text(
            root, cast("str", data.get("path")), force=force, max_pages=max_pages, language=language,
        )
    if path == "/api/inbox/resolve":
        if isinstance(data.get("id"), str) and data["id"].startswith("card-"):
            return 200, extract_text.CardQuestions(root).owner(dict(data))
        return 200, Batch(root).resolve(data.get("id", ""), data.get("clarification", ""), revision=data.get("revision"))
    if path == "/api/inbox/rule":
        return 200, Routing(root).save_rule(data)
    if path == "/api/person/correct":
        return 200, people.correct(data)
    return None


def post_workspace_route(
    vault: Workspace,
    reader: WorkspaceQuery,
    people: People,
    path: str,
    data: Mapping[str, Any],
    *,
    language: str,
    session_scope: str = "",
) -> tuple[int, dict[str, Any]] | None:
    team = teams_web.team_request(vault.root, path, data, post=True)
    if team is not None:
        return team
    ops_res = ops_web.ops_post(vault.root, path, data, session_scope=session_scope)
    if ops_res is not None:
        return ops_res
    if path == "/api/gateway":
        if (data.keys() == {"operation", "revision"}
                or (data.keys() == {"operation", "revision", "confirmation"} and type(data["confirmation"]) is str)):
            return 200, gateway.review(
                gateway.default_home(), vault.root, data["revision"], data["operation"],
                confirmation=data.get("confirmation"),
            )
        if data.keys() != {"source", "paused", "revision"}:
            raise ValueError("Проверьте источник, состояние и версию подключений.")
        return 200, gateway.pause(gateway.default_home(), vault.root, data["source"], data["paused"], data["revision"])
    res = post_record_or_report_route(vault, reader, path, data, language=language)
    if res is not None:
        return res
    return post_inbox_or_person_route(vault.root, people, path, data, language=language)


def _get_record_route(vault: Workspace, params: Mapping[str, str]) -> tuple[int, dict[str, Any]]:
    current = params.get("view") == "current"
    if "path" in params:
        target = params["path"]
        try:
            record = vault.record_view(path=target, short=params.get("short") == "1", current=current)
        except FileNotFoundError:
            if vault.root.is_dir():
                message = f"Документ «{target}» не найден. Проверьте имя или путь в исходной записи."
            else:
                message = "Хранилище недоступно. Проверьте, на месте ли его папка."
            return 404, {"error": message}
    elif params.get("id"):
        record = vault.record_view(
            params["id"],
            current=current,
            revision=params.get("revision"),
            line=int(params["line"]) if "line" in params else None,
        )
    else:
        raise ValueError("Укажите ID карточки.")
    return 200, {**record, "vaultName": vault.root.name, "root": str(vault.root)}


def get_workspace_route(
    vault: Workspace,
    path: str,
    params: Mapping[str, str],
    *,
    language: str,
    session_scope: str = "",
) -> tuple[int, dict[str, Any]] | None:
    root = vault.root
    team = teams_web.team_request(vault.root, path, params, post=False)
    if team is not None:
        return team
    ops_res = ops_web.ops_get(root, path, params, session_scope=session_scope)
    if ops_res is not None:
        return ops_res
    if path == "/api/gateway":
        if params.get("inspect") == "1":
            return 200, gateway.project_checks(gateway.default_home(), root)
        return 200, gateway.status(gateway.default_home(), root, include_binding=True)
    if path == "/api/workspace/context":
        return 200, cast("dict[str, Any]", vault.context(directions=params.get("directions") == "1"))
    if path == "/api/workspace":
        return 200, {**vault.overview(), "root": str(root)}
    if path == "/api/search":
        return 200, unified_search_payload(root, params)
    if path == "/api/overview/attention":
        return 200, overview_attention(root)
    if path == "/api/check":
        limit = int(params.get("limit", brief.DEFAULT_LIMIT))
        offset = int(params.get("offset", 0))
        return 200, check_vault(root, limit=limit, offset=offset, snapshot=params.get("snapshot"))
    if path == "/api/direction-states":
        return 200, direction_overview(
            root,
            limit=int(params.get("limit", 5)),
            offset=int(params.get("offset", 0)),
            direction=params.get("direction"),
        )
    if path == "/api/inbox/history":
        action = params.get("action", "history_sources")
        if action not in ("history_sources", "history_receipt"):
            raise ValueError("Доступно чтение списка источников или квитанции поправки.")
        key = "source_id" if action == "history_sources" else "request_id"
        if params.keys() - {"action", key, "offset", "limit", "lang"}:
            raise ValueError("Проверьте параметры просмотра истории.")
        query = {"action": action, "offset": int(params.get("offset", "0")), "limit": int(params.get("limit", "10"))}
        if key in params:
            query[key] = params[key]
        return 200, history_operation(root, query)
    if path == "/api/inbox/arrivals":
        allowed = {"direction", "project_id", "direction_title", "project_title",
                   "kind", "day", "materials", "as_of", "limit", "offset", "lang",
                   "received_from", "received_to", "meeting_from", "meeting_to", "resume", "arrival_view"}
        if params.keys() - allowed:
            raise ValueError("Unsupported arrivals parameter. Use direction/project_id or one exact title with arrival_view.")
        if params.get("materials", "0") not in {"0", "1", "true", "false"}:
            raise ValueError("Параметр materials должен быть логическим.")
        if params.get("resume", "0") not in {"0", "1", "true", "false"}:
            raise ValueError("Параметр resume должен быть логическим.")
        return 200, inbox_activity(
            root,
            direction=params.get("direction"),
            project_id=params.get("project_id"),
            direction_title=params.get("direction_title"),
            project_title=params.get("project_title"),
            kind=params.get("kind"),
            day=params.get("day"),
            materials=params.get("materials") in {"1", "true"},
            arrival_view=params.get("arrival_view"),
            as_of=params.get("as_of"),
            received_from=params.get("received_from"),
            received_to=params.get("received_to"),
            meeting_from=params.get("meeting_from"),
            meeting_to=params.get("meeting_to"),
            resume=params.get("resume") in {"1", "true"},
            limit=int(params["limit"]) if "limit" in params else None,
            offset=int(params.get("offset", 0)),
        )
    if path in ("/api/map", "/api/map/source"):
        service = RelationMap(root)
        if path == "/api/map/source":
            result = service.read_source(params.get("id"), int(params.get("line", 0)), params.get("revision"))
        else:
            action = params.get("action", "home")
            result = service.query(
                action,
                id=params.get("id"),
                group=params.get("group"),
                query=params.get("query", ""),
                offset=int(params.get("offset", 0)),
                limit=int(params.get("limit", 5)),
            )
            if action == "focus":
                result = {**result, "root": str(root)}
        return 200, result
    if path.startswith("/api/reports/"):
        return 200, report_web.read(root, path.removeprefix("/api/reports/"), params, language=language)
    if path == "/api/project-history/archive":
        return 200, cast("dict[str, Any]", rotate(root, params.get("id"), as_of=params.get("asOf")))
    if path == "/api/project-updates":
        return 200, read_updates(
            root,
            params.get("id", ""),
            start=params.get("start"),
            end=params.get("end"),
            include_archived=params.get("includeArchived") != "0",
            limit=int(params.get("limit", 5)),
            offset=int(params.get("offset", 0)),
        )
    if path == "/api/record":
        return _get_record_route(vault, params)
    return None
