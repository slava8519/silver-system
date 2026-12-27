"""HTTP adapters for planning, Gantt, cycles, dependencies, and OKR endpoints."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import gantt_report_web, okr_web
from ...core import api as core
from ...okr.api import KeyResults, Progress, enrich_card
from ...planning.api import (
    Cycles,
    Deadlines,
    Dependencies,
    Gantt,
    GanttFeedback,
    GanttGroups,
    OffplanGantt,
    Planning,
    Schedule,
    change_membership,
    plan_edit,
    set_metric,
    set_outcome,
    transfer_result,
    set_parent,
    set_scope,
    work_events,
)
from ...projects import api as projects_api
from ...projects.api import ProjectActivity, ProjectFeedback, ProjectGantt, ProjectMembership
from ...reports.api import published_issues
from ...vault.api import close_with_cascade

_EDIT_FIELDS = {
    "/api/plan/okr/link": {"taskId"}, "/api/plan/okr/unlink": {"taskId"},
    "/api/plan/okr/weight": {"weight"}, "/api/plan/scope": {"rowId", "kind", "reason"},
    "/api/plan/parent": {"taskId", "parentId"},
}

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


def _pick_alias(data: Mapping[str, Any], camel: str, snake: str) -> Any:
    if camel in data and snake in data and data[camel] != data[snake]:
        raise ValueError("Недопустимое поле при изменении даты задачи.")
    return data[camel] if camel in data else data.get(snake)


def _normalize_edit_payload(data: Mapping[str, Any], *, drop: tuple[str, ...] = ()) -> dict[str, Any]:
    aliases = {"dateBasis": "date_basis", "reportedOn": "reported_on", "reportedBasis": "reported_basis"}
    edit = {k: v for k, v in data.items() if k not in drop and k not in aliases}
    for camel, snake in aliases.items():
        if camel in data or snake in data:
            edit[snake] = _pick_alias(data, camel, snake)
    return edit


def _text_field(data: Mapping[str, Any], key: str) -> str:
    """Let domain validators handle a missing or malformed required text field."""
    value = data.get(key)
    return value if isinstance(value, str) else ""


def _change_revision(data: Mapping[str, Any]) -> str | None:
    if "revision" not in data:
        return None
    revision = _text_field(data, "revision")
    if not revision.strip():
        raise ValueError("Укажите прочитанную ревизию записи.")
    return revision


def okr_page(root: Path, identifier: str, *, catalog: bool) -> dict[str, Any]:
    service = KeyResults(root)
    with core.vault_lock(root, write=False):
        rows = service.list() if catalog else [service.show(identifier)]
        if rows:
            wanted = {row["direction"] for row in rows}
            directions = {r["id"]: r["title"] for r in core.record_headers(root, ("direction",), wanted)}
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
        return change(data["id"], data["taskId"], data["revision"])
    if path == "/api/plan/okr/context":
        if data.keys() != {"id", "projectId", "present", "revision"} or type(data["present"]) is not bool:
            raise ValueError("Выберите проект, действие и версию ключевого результата.")
        return KeyResults(root).context_project(
            data["id"], data["projectId"], present=data["present"], revision=data["revision"],
        )
    if path == "/api/plan/okr/assign":
        if data.keys() != {"id", "objectiveId", "revision"}:
            raise ValueError("Выберите цель и укажите версию карточки результата.")
        return KeyResults(root).assign_objective(data["id"], data["objectiveId"], data["revision"])
    required = {"title", "requestId"}
    optional: set[str] = set()
    if path == "/api/plan/create":
        optional.add("period")
    elif path == "/api/plan/objective/create":
        required.update(("planId", "direction"))
    elif path == "/api/plan/okr/create":
        required.add("objectiveId")
        optional.update(("unit", "target", "taskIds"))
    if not required <= data.keys() or data.keys() - required - optional or not data["requestId"]:
        raise ValueError("Проверьте поля формы и ключ запроса на создание.")
    if path == "/api/plan/create":
        return Planning(root).create_plan(data["title"], period=data.get("period"), request_id=data["requestId"])
    if path == "/api/plan/objective/create":
        return dict(KeyResults(root).create_objective(
            data["title"], plan_id=data["planId"], direction=data["direction"], request_id=data["requestId"]
        ))
    return KeyResults(root).create(
        data["title"],
        objective_id=data["objectiveId"],
        unit=data.get("unit"),
        target=data.get("target"),
        task_ids=data.get("taskIds", []),
        request_id=data["requestId"],
    )


def plan_overview_read(
    root: Path,
    path: str,
    data: Mapping[str, Any],
    *,
    vault_binding: str,
    work_control: str | None,
) -> dict[str, Any] | None:
    identifier = _text_field(data, "id")
    if path == "/api/planning-vault":
        result: dict[str, Any] = {"root": str(root), "name": root.name, "binding": vault_binding}
        if work_control:
            result["workControl"] = work_control
        return result
    if path == "/api/plans":
        return {"items": Planning(root).plans(), "name": root.name, "root": str(root)}
    if path == "/api/plan/activity":
        return ProjectActivity(root).catalog()
    if path in ("/api/plan/feedback", "/api/plan/project-history"):
        limit, offset = int(data.get("limit", core.DEFAULT_LIMIT)), int(data.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Укажите от 1 до 100 записей и неотрицательное смещение.")
        if path.endswith("/feedback"):
            return core.page(GanttFeedback(root).pending(data.get("planId")), limit, offset)
        if data.get("pending", "0") not in ("0", "1"):
            raise ValueError("Для несверенной истории укажите pending=1.")
        return ProjectFeedback(root).history(identifier, pending=data.get("pending") == "1", limit=limit, offset=offset)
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
        return projects_api.work_suggestions(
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
        return okr_web.periods(root)
    if path in ("/api/plan/okr-sources", "/api/plan/okr-source-lines"):
        return okr_web.source_page(root, path.removeprefix("/api/plan/okr-"), data)
    if path == "/api/plan/okr/readiness":
        limit, offset = int(data.get("limit", 10)), int(data.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Проверьте размер страницы и смещение.")
        return Progress(root).readiness(identifier, limit=limit, offset=offset)
    if path == "/api/plan/okr-options":
        planning = Planning(root)
        with core.vault_lock(root, write=False):
            records: dict[str, dict[str, Any]] = {
                r["id"]: dict(r) for r in core.record_headers(root, ("direction", "project"))
            }
            projects = [{k: r.get(k) for k in ("id", "title", "direction")} for r in records.values() if r["type"] == "project"]
            if data.get("projectsOnly") == "1":
                return {"projects": projects}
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
                "projects": projects,
                "plans": plans,
                "objectives": [
                    {k: o[k] for k in ("id", "title", "direction", "planId")}
                    for o in KeyResults(root).objectives() if o["planId"] in active
                ],
            }
    return None


def plan_detail_read(root: Path, path: str, data: Mapping[str, Any]) -> dict[str, Any] | None:
    identifier = _text_field(data, "id")
    if path == "/api/plan":
        result: dict[str, Any] = dict(Gantt(root).view(
            identifier, as_of=data.get("asOf"), metric_month=data.get("metricMonth")))
        if result["status"] == "closed":
            try:
                result["weeklyReviews"] = published_issues(root, identifier)
            except (OSError, ValueError):
                result["weeklyReviewError"] = "Не удалось прочитать выпуски из Reports."
        return result
    if path == "/api/plan/task":
        return Gantt(root).detail(identifier)
    if path == "/api/plan/row-source":
        source = Gantt(root).row_source(_text_field(data, "kind"), identifier, _text_field(data, "member"))
        return {"path": source["path"], "start": source["start"]}
    if path in ("/api/plan/row", "/api/plan/row/events", "/api/plan/row/work-events"):
        limit, offset = int(data.get("limit", 12)), int(data.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Укажите от 1 до 100 событий и неотрицательное смещение.")
        plan_id = _text_field(data, "planId") if "planId" in data else None
        kind = _text_field(data, "kind")
        if path.endswith("/work-events"):
            return work_events(root, plan_id, kind, identifier, limit=limit, offset=offset)
        return GanttGroups(root).detail(plan_id, kind, identifier, limit=limit, offset=offset)
    if path == "/api/plan/task-location":
        planning = Planning(root)
        with core.vault_lock(root, write=False):
            row = planning.task(identifier)
            return {"id": row["id"], "path": row["path"], "plans": planning.plans_for_task(identifier)}
    if path == "/api/plan/tasks":
        limit, offset = int(data.get("limit", 10)), int(data.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Укажите от 1 до 100 работ и неотрицательное смещение.")
        query = core.normalize(data.get("match", "").strip())
        rows = (
            {key: row[key] for key in ("id", "title", "path", "kind", "project", "direction")}
            for row in Planning(root).tasks() if query in core.normalize(row["title"])
        )
        return core.page(rows, limit, offset)
    if path == "/api/plan/dependencies":
        return Dependencies(root).links(identifier)
    if path == "/api/plan/events":
        offset = int(data.get("offset", 0))
        if offset < 0:
            raise ValueError("Укажите неотрицательное смещение.")
        card = Gantt(root).detail(identifier, all_entries=True)
        rows = (item for item in card["latest"] if not item.get("deleted"))
        return {"revision": card["revision"], **core.page(rows, 12, offset)}
    return None


def _delivery(root: Path, identifier: str, path: str, data: Mapping[str, Any]) -> dict[str, Any]:
    if path == "/api/plan/result-transfer":
        required = {"id", "revision", "targetPlanId", "targetRevision", "targetObjectiveId", "resultId", "reason", "sources"}
        if not required <= data.keys() <= required | {"due", "dueQuarter", "dueMonth", "customerDecision", "token"}:
            raise ValueError("Укажите основание, КР, оба плана, их ревизии и целевую цель.")
        return transfer_result(
            root, identifier, data["resultId"], target_plan_id=data["targetPlanId"],
            target_objective_id=data["targetObjectiveId"], revision=data["revision"],
            target_revision=data["targetRevision"], reason=data["reason"], sources=data["sources"],
            customer_decision=data.get("customerDecision", False), due=data.get("due"),
            due_month=data.get("dueMonth"), due_quarter=data.get("dueQuarter"), actor="manual", token=data.get("token"),
        )
    if path == "/api/plan/outcome":
        required = {"id", "ownerKey", "mode", "revision"}
        allowed = {"start", "due", "completed", "confirmedOnTime", "dueQuarter", "reason", "dueMonth", "proposedMonth",
                   "customerDecision", "sources", "clearProposal", "clearDeadline"}
        if not required <= data.keys() <= required | allowed:
            raise ValueError("Укажите план, цель или КР, режим и прочитанную версию плана.")
        return set_outcome(root, identifier, data["ownerKey"], revision=data["revision"], mode=data["mode"],
                           due=data.get("due"), due_quarter=data.get("dueQuarter"),
                           **({"completed": data["completed"]} if "completed" in data else {}),
                           due_month=data.get("dueMonth"), proposed_month=data.get("proposedMonth"),
                           clear_proposal=data.get("clearProposal", False), clear_deadline=data.get("clearDeadline", False),
                           sources=data.get("sources"), customer_decision=data.get("customerDecision", False),
                           confirmed_on_time=data.get("confirmedOnTime", False), reason=data.get("reason", ""), actor="manual",
                           **({"start": data["start"]} if "start" in data else {}))
    raise ValueError("Укажите действие со сроком сдачи.")


def plan_structure_write(root: Path, path: str, data: Mapping[str, Any], *, gantt_view: bool) -> dict[str, Any] | None:
    identifier = _text_field(data, "id")
    if path == "/api/plan/membership":
        required = {"id", "taskId", "revision", "present"}
        if not required <= data.keys() <= required | {"targetPlanId", "targetRevision", "token"}:
            raise ValueError("Укажите план, работу, действие и ревизию плана.")
        return change_membership(
            root, identifier, _text_field(data, "taskId"), present=data["present"],
            revision=_text_field(data, "revision"), actor="manual",
            target_plan_id=_text_field(data, "targetPlanId") if "targetPlanId" in data else None,
            target_revision=_text_field(data, "targetRevision") if "targetRevision" in data else None,
            token=_text_field(data, "token") if "token" in data else None,
        )
    if ("preview" in data or "token" in data) and path in _EDIT_FIELDS:
        fields = _EDIT_FIELDS[path]
        required = {"id", "revision"} | fields
        if not required <= data.keys() <= required | {"preview", "token", "taskId"}:
            raise ValueError("Проверьте поля изменения плана.")
        if data.get("preview") is not True and not _text_field(data, "token"):
            raise ValueError("Нужен токен предпросмотра.")
        action = path.rsplit("/", 1)[1]
        return plan_edit(
            root, "set_" + action if action in ("parent", "scope") else action,
            identifier, _text_field(data, "revision"), task_id=data.get("taskId"),
            kind=data.get("kind"), row_id=data.get("rowId"), reason=data.get("reason"),
            parent_id=data.get("parentId"), weight=data.get("weight"), actor="manual",
            preview=data.get("preview", False), token=data.get("token"),
        )
    if path == "/api/plan/initiative-work":
        required = {"id", "parentId", "revision"}
        parent_id, revision = _text_field(data, "parentId"), _text_field(data, "revision")
        if not parent_id or not revision:
            raise ValueError("Укажите инициативу и прочитанную версию плана.")
        planning = Planning(root)
        if data.keys() == required | {"taskId"}:
            task_id = _text_field(data, "taskId")
            plan = planning.add_task(identifier, task_id, parent_id=parent_id, expected_revision=revision)
            return {"id": task_id, "parentId": parent_id, "revision": plan["revision"]}
        if (required | {"title", "requestId"}) <= data.keys() <= required | {"title", "requestId", "due"}:
            if not _text_field(data, "requestId"):
                raise ValueError("Укажите ключ запроса.")
            return planning.create_task_in_plan(
                identifier, _text_field(data, "title"), parent_id=parent_id, due=data.get("due"),
                request_id=data["requestId"], expected_revision=revision,
            )
        raise ValueError("Выберите существующую задачу или укажите название новой работы.")
    if path == "/api/plan/project-membership":
        required = {"id", "projectId", "present", "revision"}
        if data.keys() not in (required, required | {"krId", "krRevision"}) or type(data["present"]) is not bool:
            raise ValueError("Укажите план, проект, действие и прочитанную версию плана.")
        if "krId" in data and not (isinstance(data["krId"], str) and isinstance(data["krRevision"], str)):
            raise ValueError("Для включения проекта в план и КР укажите ID и версию КР.")
        return ProjectMembership(root).set(
            data["id"], data["projectId"], present=data["present"], revision=data["revision"], actor="manual",
            kr_id=data.get("krId"), kr_revision=data.get("krRevision"),
        )
    if path == "/api/plan/project-task":
        if data.keys() != {"id", "projectId", "taskId", "revision"}:
            raise ValueError("Укажите план, проект, выбранную работу и прочитанную версию плана.")
        return ProjectMembership(root).add_task(identifier, data["projectId"], data["taskId"], revision=data["revision"], actor="manual")
    if path == "/api/plan/reviewed":
        if data.keys() != {"id", "token"}:
            raise ValueError("Укажите ID и отпечаток прочитанных ручных правок.")
        return GanttFeedback(root).acknowledge(identifier, data["token"])
    if path == "/api/plan/project-work":
        if (
            not {"title", "kind", "projectId", "requestId"} <= data.keys()
            or data.keys() - {"title", "kind", "projectId", "requestId", "due"}
            or not isinstance(data["projectId"], str) or not data["projectId"] or not data["requestId"]
        ):
            raise ValueError("Укажите проект, тип работы, название и ключ запроса.")
        return Planning(root).create_task(
            data["title"], kind=data["kind"], project=data["projectId"], due=data.get("due"), request_id=data["requestId"]
        )
    if path in _OKR_WRITE_ACTIONS:
        return okr_web.write(root, path.rsplit("/", 1)[1], data, gantt_view=gantt_view)
    if path == "/api/plan/close-cascade":
        allowed = {
            "targetKind", "id", "resolution", "date", "reason", "source",
            "ownerConfirmed", "revision", "includeProject", "includeTasks",
            "includeCriteria", "forceProject", "taskIds", "dryRun",
            "cascadeRevision", "requestId",
        }
        if not {"targetKind", "id"} <= data.keys() or data.keys() - allowed:
            raise ValueError("Для каскадного закрытия укажите targetKind и id.")
        return close_with_cascade(
            root,
            target_kind=data["targetKind"],
            target_id=data["id"],
            resolution=data.get("resolution", "measured"),
            date=data.get("date"),
            reason=data.get("reason"),
            source=data.get("source"),
            actor="manual",
            owner_confirmed=data.get("ownerConfirmed", True),
            revision=_change_revision(data),
            include_project=data.get("includeProject", True),
            include_tasks=data.get("includeTasks", True),
            include_criteria=data.get("includeCriteria", True),
            force_project=data.get("forceProject", False),
            task_ids=data.get("taskIds"),
            dry_run=data.get("dryRun", False),
            preview_revision=data.get("cascadeRevision"),
            request_id=data.get("requestId"),
            interface="web",
        )
    if path == "/api/plan/resolution":
        allowed = {"kind", "id", "resolution", "date", "reason", "source", "ownerConfirmed", "revision"}
        if not {"kind", "id", "resolution"} <= data.keys() or data.keys() - allowed:
            raise ValueError("Укажите kind, id и resolution.")
        return projects_api.resolve_item(
            root,
            kind=data["kind"],
            item_id=data["id"],
            resolution=data["resolution"],
            date=data.get("date"),
            reason=data.get("reason"),
            source=data.get("source"),
            actor="manual",
            owner_confirmed=data.get("ownerConfirmed", True),
            revision=_change_revision(data),
        )
    if path == "/api/plan/scope":
        if data.keys() != {"id", "kind", "rowId", "reason", "revision"}:
            raise ValueError("Укажите план, вид и ID строки, причину или null и прочитанную версию плана.")
        return set_scope(root, identifier, data["kind"], data["rowId"], data["reason"], data["revision"])
    if path == "/api/plan/metric":
        if data.keys() - {"shortLabel"} != {"id", "resultId", "criterionId", "owner", "points", "revision"}:
            raise ValueError("Укажите план, КР, критерий, размещение, контрольные точки и версию плана.")
        return set_metric(root, identifier, data["resultId"], data["criterionId"], owner=data["owner"],
                          points=data["points"], revision=data["revision"], short_label=data.get("shortLabel"))
    if path in {"/api/plan/result-transfer", "/api/plan/outcome"}:
        return _delivery(root, identifier, path, data)
    if path == "/api/plan/parent":
        if data.keys() != {"id", "taskId", "parentId", "revision"}:
            raise ValueError("Укажите план, работу, родителя и версию плана.")
        return set_parent(Planning(root), identifier, data["taskId"], data["parentId"], data["revision"])
    if path in _PLAN_OKR_WRITE_PATHS:
        return write_plan_okr(root, path, data)
    return None


def plan_task_write(root: Path, path: str, data: Mapping[str, Any]) -> dict[str, Any] | None:
    identifier = _text_field(data, "id")
    if path == "/api/plan/row/edit":
        required = {"id", "planId", "kind", "revision", "field", "text"}
        allowed = {"date", "sources", "entryId", "entryKind", "dateBasis", "date_basis",
                   "reportedOn", "reported_on", "reportedBasis", "reported_basis"}
        if not required <= data.keys() or data.keys() - required - allowed:
            raise ValueError("Укажите строку, версию и текст ручной правки.")
        edit = _normalize_edit_payload(data, drop=("kind", "planId"))
        return GanttGroups(root).edit(data["planId"], data["kind"], identifier, {**edit, "actor": "manual"})
    if path in {"/api/plan/close/preview", "/api/plan/close/apply"}:
        preview = path.endswith("/preview")
        if set(data) != ({"id"} if preview else {"id", "revision"}):
            raise ValueError("Для предпросмотра передайте ID плана. Для закрытия добавьте ревизию предпросмотра.")
        cycles = Cycles(root)
        return cycles.preview(identifier) if preview else cycles.close(identifier, data["revision"])
    if path == "/api/plan/dependency":
        if data.keys() - {"id", "predecessor", "action", "revision"} or data.get("action") not in ("add", "remove"):
            raise ValueError("Для зависимости укажите работу, предшественника и действие add или remove.")
        return Dependencies(root).link(
            identifier, _text_field(data, "predecessor"), remove=data["action"] == "remove", actor="manual",
            revision=_change_revision(data),
        )
    if path == "/api/plan/milestone":
        if data.keys() - {"title", "planId", "project", "direction", "due", "requestId"} or not data.get("requestId"):
            raise ValueError("Передайте план, название вехи и ключ запроса.")
        return Planning(root).create_task_in_plan(
            _text_field(data, "planId"),
            _text_field(data, "title"),
            kind="milestone",
            project=data.get("project"),
            direction=data.get("direction"),
            due=data.get("due"),
            request_id=data["requestId"],
        )
    if path in {"/api/plan/scenario/preview", "/api/plan/scenario/apply"}:
        if data.keys() - {"id", "forecast", "revision"} or not isinstance(data.get("forecast"), str):
            raise ValueError("Для сценария передайте работу и предполагаемую дату завершения.")
        service = Dependencies(root)
        if path.endswith("/preview"):
            return service.preview(identifier, data["forecast"], actor="manual")
        return service.apply(identifier, data["forecast"], _text_field(data, "revision"), actor="manual")
    if path == "/api/plan/task/edit":
        if "actor" in data:
            raise ValueError("Правку в интерфейсе сохраняет владелец.")
        return Gantt(root).edit({**_normalize_edit_payload(data), "actor": "manual"})
    if path in {"/api/plan/schedule/preview", "/api/plan/schedule/apply"}:
        if "value" not in data:
            raise ValueError("Передайте дату или null для снятия даты.")
        if data.keys() - {"id", "field", "value", "reason", "sources", "revision", "dateBasis", "date_basis"}:
            raise ValueError("Недопустимое поле при изменении даты задачи.")
        schedule = Schedule(root)
        field, value = _text_field(data, "field"), data["value"]
        reason, sources = data.get("reason"), data.get("sources")
        date_basis = _pick_alias(data, "dateBasis", "date_basis")
        if path.endswith("/preview"):
            return schedule.preview(identifier, field, value, actor="manual", reason=reason, sources=sources, date_basis=date_basis)
        return schedule.apply(identifier, field, value, _text_field(data, "revision"),
                              actor="manual", reason=reason, sources=sources, date_basis=date_basis)
    if path in {"/api/plan/due/preview", "/api/plan/due/apply"}:
        if "due" not in data:
            raise ValueError("Укажите новый срок или передайте null, чтобы снять его.")
        if data.keys() - {"id", "due", "reason", "correction", "revision", "customerDecision", "sources"}:
            raise ValueError("Недопустимое поле при изменении даты задачи.")
        deadlines = Deadlines(root)
        options: dict[str, Any] = {"reason": data.get("reason"), "correction": data.get("correction", False),
                                   "customer_decision": data.get("customerDecision", False), "sources": data.get("sources")}
        if path.endswith("/preview"):
            return deadlines.preview(identifier, data["due"], **options)
        return deadlines.apply(identifier, data["due"], _text_field(data, "revision"), **options)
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
    if path == "/api/plan/report" or path.startswith("/api/plan/report/"):
        return gantt_report_web.report_request(root, path, data, post)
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
        with (core.vault_lock(root, write=False) if path.endswith("/preview") else core.write_lock(root)):
            planning = Planning(root)
            if "projectId" in context_keys:
                project_id = data["projectId"]
                if not isinstance(project_id, str) or not project_id:
                    raise ValueError("Укажите проект.")
                try:
                    project = core.read_record(core.find_record(root, project_id))
                except FileNotFoundError as error:
                    raise core.ConflictError("Карточка проекта больше недоступна. Обновите Гант.") from error
                if project["type"] != "project":
                    raise core.ConflictError("Карточка проекта изменилась. Обновите Гант.")
                if planning.task(_text_field(data, "id"))["project"] != project_id:
                    raise core.ConflictError("Работа больше не входит в этот проект. Обновите Гант.")
            else:
                plan = planning.view(data["planId"])
                if plan["status"] == "closed":
                    raise core.ConflictError("План уже закрыт. Для изменения работы откройте текущую карточку.")
                if not any(row["id"] == data.get("id") for row in plan["items"]):
                    raise core.ConflictError("Состав плана изменился. Откройте план заново.")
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
