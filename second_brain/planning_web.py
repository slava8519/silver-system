"""HTTP adapters for planning, Gantt, cycles, dependencies, and OKR endpoints."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from . import brief, cascade_close, direction_analytics, okr_web, storage, text_utils
from .cycles import Cycles
from .dependencies import Dependencies
from .gantt import Gantt
from .gantt_feedback import GanttFeedback
from .gantt_group_cards import work_events
from .gantt_groups import GanttGroups
from .offplan_gantt import OffplanGantt
from .okr import KeyResults
from .okr_progress import Progress, enrich_card
from .plan_dates import Deadlines
from .plan_scope import set_scope
from .plan_tree_core import set_parent
from .planning import Planning
from .project_activity import ProjectActivity
from .project_feedback import ProjectFeedback
from .project_gantt import ProjectGantt
from .project_membership import ProjectMembership
from .schedule import Schedule
from .weekly_report import published_issues

_ROW_ACTIONS = frozenset({
    "/api/plan/task/edit",
    "/api/plan/dependency",
    "/api/plan/okr/readiness",
    "/api/plan/due/preview",
    "/api/plan/due/apply",
    "/api/plan/schedule/preview",
    "/api/plan/schedule/apply",
    "/api/plan/scenario/preview",
    "/api/plan/scenario/apply",
})

_OKR_WRITE_ACTIONS = frozenset({
    "/api/plan/okr/" + action
    for action in (
        "criterion",
        "criterion-target",
        "criterion-weight",
        "criterion-resolve",
        "measure",
        "observe",
        "weight",
        "readiness",
        "rename",
        "initiative",
    )
})

_PLAN_OKR_WRITE_PATHS = frozenset({
    "/api/plan/create",
    "/api/plan/objective/create",
    "/api/plan/okr/create",
    "/api/plan/okr/link",
    "/api/plan/okr/unlink",
    "/api/plan/okr/context",
    "/api/plan/okr/assign",
})


def okr_page(root: Path, identifier: str | None, *, catalog: bool) -> dict[str, Any]:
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
                    row["measurement"] = {
                        "value": reading["value"],
                        "date": reading["date"],
                        "sourceUnavailable": bool(reading["source"].get("unavailable")),
                    }
            return {"name": root.name, "items": rows}

        card: dict[str, Any] = dict(rows[0])
        enrich_card(root, card)
        linked = {task["id"]: task for task in card["tasks"]}
        for task in linked.values():
            task["plans"] = []
        if linked:
            for plan, members in Planning(root).memberships(include_closed=True):
                for task_id in linked.keys() & members:
                    linked[task_id]["plans"].append({
                        "id": plan["id"],
                        "title": plan["title"],
                        "status": plan.get("status", "active"),
                    })
        return {**card, "name": root.name, "root": str(root)}


def write_plan_okr(root: Path, path: str, data: Mapping[str, Any]) -> dict[str, Any]:
    if path in ("/api/plan/okr/link", "/api/plan/okr/unlink"):
        if data.keys() != {"id", "taskId", "revision"}:
            raise ValueError("Для связи укажите результат, работу и версию карточки результата.")
        service = KeyResults(root)
        change = service.unlink if path.endswith("/unlink") else service.link
        return cast("dict[str, Any]", change(data["id"], data["taskId"], data["revision"]))
    if path == "/api/plan/okr/context":
        if data.keys() != {"id", "projectId", "present", "revision"} or type(data["present"]) is not bool:
            raise ValueError("Выберите проект, действие и версию ключевого результата.")
        return cast(
            "dict[str, Any]",
            KeyResults(root).context_project(data["id"], data["projectId"], present=data["present"], revision=data["revision"]),
        )
    if path == "/api/plan/okr/assign":
        if data.keys() != {"id", "objectiveId", "revision"}:
            raise ValueError("Выберите цель и укажите версию карточки результата.")
        return cast("dict[str, Any]", KeyResults(root).assign_objective(data["id"], data["objectiveId"], data["revision"]))
    required = {"title", "requestId"}
    optional: set[str] = set()
    if path == "/api/plan/objective/create":
        required.update(("planId", "direction"))
    elif path == "/api/plan/okr/create":
        required.add("objectiveId")
        optional.update(("unit", "target", "taskIds"))
    if not required <= data.keys() or data.keys() - required - optional or not data["requestId"]:
        raise ValueError("Проверьте поля формы и ключ запроса на создание.")
    if path == "/api/plan/create":
        return cast("dict[str, Any]", Planning(root).create_plan(data["title"], request_id=data["requestId"]))
    if path == "/api/plan/objective/create":
        return cast(
            "dict[str, Any]",
            KeyResults(root).create_objective(
                data["title"], plan_id=data["planId"], direction=data["direction"], request_id=data["requestId"]
            ),
        )
    return cast(
        "dict[str, Any]",
        KeyResults(root).create(
            data["title"],
            objective_id=data["objectiveId"],
            unit=data.get("unit"),
            target=data.get("target"),
            task_ids=data.get("taskIds", []),
            request_id=data["requestId"],
        ),
    )


def plan_overview_read(
    root: Path,
    path: str,
    data: Mapping[str, Any],
    *,
    vault_binding: str,
    work_control: str | None,
) -> dict[str, Any] | None:
    identifier = data.get("id")
    if path == "/api/planning-vault":
        result: dict[str, Any] = {"root": str(root), "name": root.name, "binding": vault_binding}
        if work_control:
            result["workControl"] = work_control
        return result
    if path == "/api/plans":
        return {"items": Planning(root).plans(), "name": root.name, "root": str(root)}
    if path == "/api/plan/activity":
        return cast("dict[str, Any]", ProjectActivity(root).catalog())
    if path in ("/api/plan/feedback", "/api/plan/project-history"):
        limit, offset = int(data.get("limit", brief.DEFAULT_LIMIT)), int(data.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Укажите от 1 до 100 записей и неотрицательное смещение.")
        if path.endswith("/feedback"):
            return brief.page(GanttFeedback(root).pending(data.get("planId")), limit, offset)
        if data.get("pending", "0") not in ("0", "1"):
            raise ValueError("Для несверенной истории укажите pending=1.")
        return cast("dict[str, Any]", ProjectFeedback(root).history(identifier, pending=data.get("pending") == "1", limit=limit, offset=offset))
    if path == "/api/plan/project-gantt":
        return {"name": root.name, "root": str(root), **ProjectGantt(root).view(identifier)}
    if path == "/api/plan/offplan-gantt":
        return {
            "name": root.name,
            "root": str(root),
            **OffplanGantt(root).view(
                direction=data.get("direction") or None,
                include_standalone=data.get("includeStandalone") == "1",
                include_completed=data.get("includeCompleted") == "1",
            ),
        }
    if path == "/api/plan/suggestions":
        return direction_analytics.work_suggestions(
            root,
            start=data.get("start") or None,
            end=data.get("end") or None,
            direction=data.get("direction") or None,
            plan_id=data.get("planId") or None,
            limit=int(data.get("limit", 20)),
        )
    if path in ("/api/plan/okrs", "/api/plan/okr"):
        return okr_page(root, identifier, catalog=path.endswith("/okrs"))
    if path == "/api/plan/okr-board":
        return {"name": root.name, "root": str(root), **KeyResults(root).board(identifier)}
    if path == "/api/plan/okr-periods":
        return cast("dict[str, Any]", okr_web.periods(root))
    if path in ("/api/plan/okr-sources", "/api/plan/okr-source-lines"):
        return cast("dict[str, Any]", okr_web.source_page(root, path.removeprefix("/api/plan/okr-"), data))
    if path == "/api/plan/okr/readiness":
        limit, offset = int(data.get("limit", 10)), int(data.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Проверьте размер страницы и смещение.")
        return cast("dict[str, Any]", Progress(root).readiness(identifier, limit=limit, offset=offset))
    if path == "/api/plan/okr-options":
        planning = Planning(root)
        with storage.vault_lock(root, write=False):
            records: dict[str, dict[str, Any]] = {
                r["id"]: dict(r) for r in storage.record_headers(root, ("direction", "project"))
            }
            empty: dict[str, Any] = {}
            tasks = [{key: task[key] for key in ("id", "title", "direction", "project")} for task in planning.tasks()]
            for task in tasks:
                for parent in ("direction", "project"):
                    task[parent + "Title"] = records.get(task[parent], empty).get("title")
            plans = [{k: p[k] for k in ("id", "title", "status")} for p in planning.plans()]
            active = {p["id"] for p in plans if p["status"] == "active"}
            return {
                "directions": [{"id": r["id"], "title": r["title"]} for r in records.values() if r["type"] == "direction"],
                "tasks": tasks,
                "projects": [{k: r.get(k) for k in ("id", "title", "direction")} for r in records.values() if r["type"] == "project"],
                "plans": plans,
                "objectives": [
                    {k: o[k] for k in ("id", "title", "direction", "planId")}
                    for o in KeyResults(root).objectives() if o["planId"] in active
                ],
            }
    return None


def plan_detail_read(root: Path, path: str, data: Mapping[str, Any]) -> dict[str, Any] | None:
    identifier = data.get("id")
    if path == "/api/plan":
        result: dict[str, Any] = dict(Gantt(root).view(identifier))
        if result["status"] == "closed":
            try:
                result["weeklyReviews"] = published_issues(root, identifier)
            except (OSError, ValueError):
                result["weeklyReviewError"] = "Не удалось прочитать выпуски из Reports."
        return result
    if path == "/api/plan/task":
        return cast("dict[str, Any]", Gantt(root).detail(identifier))
    if path == "/api/plan/row-source":
        source = Gantt(root).row_source(data.get("kind"), identifier, data.get("member"))
        return {"path": source["path"], "start": source["start"]}
    if path in ("/api/plan/row", "/api/plan/row/events", "/api/plan/row/work-events"):
        limit, offset = int(data.get("limit", 12)), int(data.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Укажите от 1 до 100 событий и неотрицательное смещение.")
        if path.endswith("/work-events"):
            return cast("dict[str, Any]", work_events(root, data.get("planId"), data.get("kind"), identifier, limit=limit, offset=offset))
        return cast("dict[str, Any]", GanttGroups(root).detail(data.get("planId"), data.get("kind"), identifier, limit=limit, offset=offset))
    if path == "/api/plan/task-location":
        planning = Planning(root)
        with storage.vault_lock(root, write=False):
            row = planning.task(identifier)
            return {"id": row["id"], "path": row["path"], "plans": planning.plans_for_task(identifier)}
    if path == "/api/plan/tasks":
        limit, offset = int(data.get("limit", 10)), int(data.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Укажите от 1 до 100 работ и неотрицательное смещение.")
        query = text_utils.normalize(data.get("match", "").strip())
        rows = (
            {key: row[key] for key in ("id", "title", "path", "kind", "project", "direction")}
            for row in Planning(root).tasks() if query in text_utils.normalize(row["title"])
        )
        return brief.page(rows, limit, offset)
    if path == "/api/plan/dependencies":
        return cast("dict[str, Any]", Dependencies(root).links(identifier))
    if path == "/api/plan/events":
        offset = int(data.get("offset", 0))
        if offset < 0:
            raise ValueError("Укажите неотрицательное смещение.")
        card = Gantt(root).detail(identifier, all_entries=True)
        rows = (item for item in card["latest"] if not item.get("deleted"))
        return {"revision": card["revision"], **brief.page(rows, 12, offset)}
    return None


def plan_structure_write(root: Path, path: str, data: Mapping[str, Any], *, gantt_view: bool) -> dict[str, Any] | None:
    identifier = data.get("id")
    if path == "/api/plan/project-membership":
        if data.keys() != {"id", "projectId", "present", "revision"} or type(data["present"]) is not bool:
            raise ValueError("Укажите план, проект, действие и прочитанную версию плана.")
        return cast(
            "dict[str, Any]",
            ProjectMembership(root).set(identifier, data["projectId"], present=data["present"], revision=data["revision"], actor="manual"),
        )
    if path == "/api/plan/project-task":
        if data.keys() != {"id", "projectId", "taskId", "revision"}:
            raise ValueError("Укажите план, проект, выбранную работу и прочитанную версию плана.")
        return cast(
            "dict[str, Any]",
            ProjectMembership(root).add_task(identifier, data["projectId"], data["taskId"], revision=data["revision"], actor="manual"),
        )
    if path == "/api/plan/reviewed":
        if data.keys() != {"id", "token"}:
            raise ValueError("Укажите ID и отпечаток прочитанных ручных правок.")
        return cast("dict[str, Any]", GanttFeedback(root).acknowledge(identifier, data["token"]))
    if path == "/api/plan/project-work":
        if (
            not {"title", "kind", "projectId", "requestId"} <= data.keys()
            or data.keys() - {"title", "kind", "projectId", "requestId", "due"}
            or not isinstance(data["projectId"], str) or not data["projectId"] or not data["requestId"]
        ):
            raise ValueError("Укажите проект, тип работы, название и ключ запроса.")
        return cast(
            "dict[str, Any]",
            Planning(root).create_task(
                data["title"], kind=data["kind"], project=data["projectId"], due=data.get("due"), request_id=data["requestId"]
            ),
        )
    if path in _OKR_WRITE_ACTIONS:
        return cast("dict[str, Any]", okr_web.write(root, path.rsplit("/", 1)[1], data, gantt_view=gantt_view))
    if path == "/api/plan/close-cascade":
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
    if path == "/api/plan/resolution":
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
    if path == "/api/plan/scope":
        if data.keys() != {"id", "kind", "rowId", "reason", "revision"}:
            raise ValueError("Укажите план, вид и ID строки, причину или null и прочитанную версию плана.")
        return cast("dict[str, Any]", set_scope(root, identifier, data["kind"], data["rowId"], data["reason"], data["revision"]))
    if path == "/api/plan/parent":
        if data.keys() != {"id", "taskId", "parentId", "revision"}:
            raise ValueError("Укажите план, работу, родителя и версию плана.")
        return cast("dict[str, Any]", set_parent(Planning(root), identifier, data["taskId"], data["parentId"], data["revision"]))
    if path in _PLAN_OKR_WRITE_PATHS:
        return write_plan_okr(root, path, data)
    return None


def plan_task_write(root: Path, path: str, data: Mapping[str, Any]) -> dict[str, Any] | None:
    identifier = data.get("id")
    if path == "/api/plan/row/edit":
        required = {"id", "planId", "kind", "revision", "field", "text"}
        if not required <= data.keys() or data.keys() - required - {"date", "sources", "entryId"}:
            raise ValueError("Укажите строку, версию и текст ручной правки.")
        edit = {key: value for key, value in data.items() if key not in ("kind", "planId")}
        return cast("dict[str, Any]", GanttGroups(root).edit(data["planId"], data["kind"], identifier, {**edit, "actor": "manual"}))
    if path in {"/api/plan/close/preview", "/api/plan/close/apply"}:
        preview = path.endswith("/preview")
        if set(data) != ({"id"} if preview else {"id", "revision"}):
            raise ValueError("Для предпросмотра передайте ID плана. Для закрытия добавьте ревизию предпросмотра.")
        cycles = Cycles(root)
        return cast("dict[str, Any]", cycles.preview(identifier) if preview else cycles.close(identifier, data["revision"]))
    if path == "/api/plan/dependency":
        if data.keys() - {"id", "predecessor", "action"} or data.get("action") not in ("add", "remove"):
            raise ValueError("Для зависимости укажите работу, предшественника и действие add или remove.")
        return cast("dict[str, Any]", Dependencies(root).link(identifier, data.get("predecessor"), remove=data["action"] == "remove", actor="manual"))
    if path == "/api/plan/milestone":
        if data.keys() - {"title", "planId", "project", "direction", "due", "requestId"} or not data.get("requestId"):
            raise ValueError("Передайте план, название вехи и ключ запроса.")
        return cast(
            "dict[str, Any]",
            Planning(root).create_task_in_plan(
                data.get("planId"),
                data.get("title"),
                kind="milestone",
                project=data.get("project"),
                direction=data.get("direction"),
                due=data.get("due"),
                request_id=data["requestId"],
            ),
        )
    if path in {"/api/plan/scenario/preview", "/api/plan/scenario/apply"}:
        if data.keys() - {"id", "forecast", "revision"} or not isinstance(data.get("forecast"), str):
            raise ValueError("Для сценария передайте работу и предполагаемую дату завершения.")
        service = Dependencies(root)
        if path.endswith("/preview"):
            return cast("dict[str, Any]", service.preview(identifier, data["forecast"], actor="manual"))
        return cast("dict[str, Any]", service.apply(identifier, data["forecast"], data.get("revision"), actor="manual"))
    if path == "/api/plan/task/edit":
        if "actor" in data:
            raise ValueError("Правку в интерфейсе сохраняет владелец.")
        return cast("dict[str, Any]", Gantt(root).edit({**data, "actor": "manual"}))
    if path in {"/api/plan/schedule/preview", "/api/plan/schedule/apply"}:
        if "value" not in data:
            raise ValueError("Передайте дату или null для снятия даты.")
        if data.keys() - {"id", "field", "value", "reason", "sources", "revision"}:
            raise ValueError("Недопустимое поле при изменении даты задачи.")
        schedule = Schedule(root)
        field, value = data.get("field"), data["value"]
        evidence = {"actor": "manual", "reason": data.get("reason"), "sources": data.get("sources")}
        if path.endswith("/preview"):
            return cast("dict[str, Any]", schedule.preview(identifier, field, value, **evidence))
        return cast("dict[str, Any]", schedule.apply(identifier, field, value, data.get("revision"), **evidence))
    if path in {"/api/plan/due/preview", "/api/plan/due/apply"}:
        if "due" not in data:
            raise ValueError("Укажите новый срок или передайте null, чтобы снять его.")
        deadlines = Deadlines(root)
        if path.endswith("/preview"):
            return cast("dict[str, Any]", deadlines.preview(identifier, data["due"]))
        return cast("dict[str, Any]", deadlines.apply(identifier, data["due"], data.get("revision")))
    return None


def plan_data(
    root: Path,
    path: str,
    data: Mapping[str, Any],
    *,
    post: bool,
    gantt_view: bool = False,
    vault_binding: str = "",
    work_control: str | None = None,
) -> dict[str, Any] | None:
    if not post:
        result = plan_overview_read(root, path, data, vault_binding=vault_binding, work_control=work_control)
        return result if result is not None else plan_detail_read(root, path, data)
    result = plan_structure_write(root, path, data, gantt_view=gantt_view)
    return result if result is not None else plan_task_write(root, path, data)


def planning_request(
    root: Path,
    path: str,
    data: Mapping[str, Any],
    *,
    post: bool,
    vault_binding: str = "",
    work_control: str | None = None,
) -> dict[str, Any] | None:
    if not path.startswith("/api/plan"):
        return None
    context_keys = data.keys() & {"planId", "projectId"}
    if post and context_keys and path in _ROW_ACTIONS:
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
            return plan_data(
                root,
                path,
                {k: v for k, v in data.items() if k not in context_keys},
                post=True,
                gantt_view=True,
                vault_binding=vault_binding,
                work_control=work_control,
            )
    return plan_data(
        root,
        path,
        data,
        post=post,
        vault_binding=vault_binding,
        work_control=work_control,
    )
