"""HTTP adapters for workspace, records, search, inbox writes, and reports JSON routes."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from . import attention, brief, extract_text, lifecycle, report_web
from .batch import Batch
from .capture import Capture
from .direction_overview import direction_overview
from .history_archive import rotate
from .inbox import Inbox
from .inbox_activity import inbox_activity
from .people.api import People
from .planning import Planning
from .project_updates import close_desk, read_updates, write_update
from .query import WorkspaceQuery
from .relation_map import RelationMap
from .routing import Routing
from .search import unified_search
from .vault_check import check_vault
from .workspace import Workspace


def unified_search_payload(root: Path, params: Mapping[str, str]) -> dict[str, Any]:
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
    task_plans: dict[str, dict[str, Any]] = {}
    task_projects: dict[str, str] = {}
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
        enriched.append(entry)
    return {"query": query, "items": enriched, "vaultName": root.name, "root": str(root)}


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
            return 200, cast("dict[str, Any]", result)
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
            return 200, cast("dict[str, Any]", result)
        raise ValueError("Для /api/stream/desk укажите action: add или close.")
    if path == "/api/lifecycle/promote-to-project":
        allowed = {
            "id", "revision", "title", "entryIds", "deskTexts", "summary",
            "status", "due", "projectStart", "nextStep", "closeDeskItems", "dryRun", "requestId",
        }
        if not {"id", "revision", "title"} <= data.keys() or data.keys() - allowed:
            raise ValueError("Для выделения проекта укажите id направления, revision и title.")
        result = lifecycle.promote_to_project(
            root,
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
        return 200, cast("dict[str, Any]", report_web.write(root, path.removeprefix("/api/reports/"), data, language=language))
    if path == "/api/inbox/text":
        if data.keys() - {"text", "title"}:
            raise ValueError("Для заметки передайте текст и при желании название.")
        return 201, cast("dict[str, Any]", Capture(root).save_text(data.get("text"), data.get("title")))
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
        return 200, cast("dict[str, Any]", result)
    return _post_stream_or_promote(root, path, data)


def post_inbox_or_person_route(
    root: Path,
    people: People,
    path: str,
    data: Mapping[str, Any],
    *,
    language: str,
) -> tuple[int, dict[str, Any]] | None:
    if path == "/api/inbox/process":
        return 200, cast("dict[str, Any]", Inbox(root).process(data))
    if path == "/api/inbox/ocr":
        if data.keys() - {"path", "force", "maxPages"}:
            raise ValueError("Для распознавания укажите путь к изображению или PDF во входящих.")
        force = data.get("force", False)
        if type(force) is not bool:
            raise ValueError("Параметр force должен быть логическим.")
        max_pages = data.get("maxPages", extract_text.DEFAULT_MAX_PAGES)
        return 200, cast(
            "dict[str, Any]",
            extract_text.extract_inbox_text(root, cast("str", data.get("path")), force=force, max_pages=max_pages, language=language),
        )
    if path == "/api/inbox/resolve":
        return 200, cast("dict[str, Any]", Batch(root).resolve(data.get("id"), data.get("clarification"), revision=data.get("revision")))
    if path == "/api/inbox/rule":
        return 200, cast("dict[str, Any]", Routing(root).save_rule(data))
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
) -> tuple[int, dict[str, Any]] | None:
    res = post_record_or_report_route(vault, reader, path, data, language=language)
    if res is not None:
        return res
    return post_inbox_or_person_route(vault.root, people, path, data, language=language)


def _get_record_route(vault: Workspace, params: Mapping[str, str]) -> tuple[int, dict[str, Any]]:
    current = params.get("view") == "current"
    if "path" in params:
        target = params["path"]
        try:
            record = vault.linked_record(target, short=params.get("short") == "1", current=current)
        except FileNotFoundError:
            if vault.root.is_dir():
                message = f"Документ «{target}» не найден. Проверьте имя или путь в исходной записи."
            else:
                message = "Хранилище недоступно. Проверьте, на месте ли его папка."
            return 404, {"error": message}
    elif params.get("id"):
        record = vault.get_record(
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
) -> tuple[int, dict[str, Any]] | None:
    root = vault.root
    if path == "/api/workspace/context":
        return 200, cast("dict[str, Any]", vault.context(directions=params.get("directions") == "1"))
    if path == "/api/workspace":
        return 200, {**vault.overview(), "root": str(root)}
    if path == "/api/search":
        return 200, unified_search_payload(root, params)
    if path == "/api/overview/attention":
        return 200, attention.overview_attention(root)
    if path == "/api/check":
        limit = int(params.get("limit", brief.DEFAULT_LIMIT))
        offset = int(params.get("offset", 0))
        return 200, cast("dict[str, Any]", check_vault(root, limit=limit, offset=offset, snapshot=params.get("snapshot")))
    if path == "/api/direction-states":
        return 200, cast(
            "dict[str, Any]",
            direction_overview(
                root,
                limit=int(params.get("limit", 5)),
                offset=int(params.get("offset", 0)),
                direction=params.get("direction"),
            ),
        )
    if path == "/api/inbox/arrivals":
        return 200, cast(
            "dict[str, Any]",
            inbox_activity(
                root,
                kind=params.get("kind"),
                day=params.get("day"),
                limit=int(params.get("limit", 3)),
                offset=int(params.get("offset", 0)),
            ),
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
        return 200, cast("dict[str, Any]", result)
    if path.startswith("/api/reports/"):
        return 200, cast("dict[str, Any]", report_web.read(root, path.removeprefix("/api/reports/"), params, language=language))
    if path == "/api/project-history/archive":
        return 200, cast("dict[str, Any]", rotate(root, params.get("id"), as_of=params.get("asOf")))
    if path == "/api/project-updates":
        return 200, cast(
            "dict[str, Any]",
            read_updates(
                root,
                params.get("id"),
                start=params.get("start"),
                end=params.get("end"),
                include_archived=params.get("includeArchived") != "0",
                limit=int(params.get("limit", 5)),
                offset=int(params.get("offset", 0)),
            ),
        )
    if path == "/api/record":
        return _get_record_route(vault, params)
    return None
