"""HTTP adapters for P0 plan and OKR lifecycle endpoints."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from ...core import api as core
from ...okr.api import KeyResults
from ...planning.api import Planning
from ...vault.api import (
    archive_okr_card,
    delete_okr_card,
    okr_criterion_delete,
    okr_criterion_rename,
    okr_move,
    okr_order,
    okr_weights,
    plan_activate,
    plan_carryover,
    plan_rename,
)

LIFECYCLE_PATHS = frozenset({
    "/api/plan/activate",
    "/api/plan/rename",
    "/api/plan/delete",
    "/api/plan/carryover",
    "/api/plan/okr/delete",
    "/api/plan/okr/move",
    "/api/plan/okr/order",
    "/api/plan/okr/weights",
    "/api/plan/okr/criterion-rename",
    "/api/plan/okr/criterion-delete",
})


def _check_fields(data: Mapping[str, Any], required: Collection[str], optional: Collection[str] = ()) -> None:
    if not set(required) <= data.keys() or data.keys() - set(required) - set(optional):
        raise ValueError("Проверьте поля операции и версию карточки.")


def _bool_opt(data: Mapping[str, Any], key: str, default: bool = False) -> bool:
    if key not in data:
        return default
    value = data[key]
    if type(value) is not bool:
        raise ValueError("Проверьте поля операции и версию карточки.")
    return value


def _str_opt(data: Mapping[str, Any], key: str) -> str | None:
    if key not in data or data[key] is None:
        return None
    value = data[key]
    if not isinstance(value, str):
        raise ValueError("Проверьте поля операции и версию карточки.")
    return value


def _str_req(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    return value if isinstance(value, str) else ""


def okr_options(root: Path, data: Mapping[str, Any]) -> dict[str, Any]:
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
        plans = [{k: p.get(k) for k in ("id", "title", "status", "period")} for p in planning.plans()]
        open_plans = {p["id"] for p in plans if p["status"] in ("active", "draft")}
        return {
            "directions": [{"id": r["id"], "title": r["title"]} for r in records.values() if r["type"] == "direction"],
            "tasks": tasks,
            "projects": projects,
            "plans": plans,
            "objectives": [
                {k: o[k] for k in ("id", "title", "direction", "planId")}
                for o in KeyResults(root).objectives() if o["planId"] in open_plans
            ],
        }


def _handle_plan_lifecycle(root: Path, path: str, data: Mapping[str, Any]) -> dict[str, Any]:
    if path == "/api/plan/activate":
        _check_fields(data, ("id", "revision", "requestId"), ("asOf",))
        return plan_activate(
            root,
            _str_req(data, "id"),
            revision=_str_req(data, "revision"),
            request_id=_str_req(data, "requestId"),
            as_of=_str_opt(data, "asOf"),
            actor="manual",
            interface="web",
        )
    if path == "/api/plan/rename":
        _check_fields(data, ("id", "title"), ("period", "syncFilename", "preview", "token", "revision"))
        preview = _bool_opt(data, "preview", False)
        sync_fn = _bool_opt(data, "syncFilename", False)
        period_kw: dict[str, Any] = {"period": data["period"]} if "period" in data else {}
        return plan_rename(
            root,
            _str_req(data, "id"),
            title=_str_req(data, "title"),
            preview=preview,
            token=_str_opt(data, "token"),
            revision=_str_opt(data, "revision"),
            sync_filename=sync_fn,
            actor="manual",
            interface="web",
            **period_kw,
        )
    if path == "/api/plan/carryover":
        _check_fields(
            data, ("sourcePlanId", "period"),
            ("title", "targetPlanId", "selection", "excludeTaskStatuses", "preview", "token", "requestId"),
        )
        selection = data.get("selection")
        if selection is not None and (not isinstance(selection, list) or not all(isinstance(x, Mapping) for x in selection)):
            raise ValueError("Проверьте поля операции и версию карточки.")
        exclude_statuses = data.get("excludeTaskStatuses")
        if exclude_statuses is not None and (not isinstance(exclude_statuses, list) or not all(isinstance(x, str) for x in exclude_statuses)):
            raise ValueError("Проверьте поля операции и версию карточки.")
        return plan_carryover(
            root,
            _str_req(data, "sourcePlanId"),
            period=_str_req(data, "period"),
            title=_str_opt(data, "title"),
            target_plan_id=_str_opt(data, "targetPlanId"),
            selection=selection,
            exclude_task_statuses=exclude_statuses,
            preview=_bool_opt(data, "preview", False),
            token=_str_opt(data, "token"),
            request_id=_str_opt(data, "requestId"),
            actor="manual",
            interface="web",
        )
    _check_fields(data, ("id", "revision"), ("archive", "preview", "token", "force"))
    op = archive_okr_card if _bool_opt(data, "archive", False) else delete_okr_card
    return op(
        root,
        _str_req(data, "id"),
        _str_req(data, "revision"),
        preview=_bool_opt(data, "preview", False),
        token=_str_opt(data, "token"),
        force=_bool_opt(data, "force", False),
        actor="manual",
        interface="web",
    )


def handle(root: Path, path: str, data: Mapping[str, Any]) -> dict[str, Any]:
    if path in ("/api/plan/activate", "/api/plan/rename", "/api/plan/delete", "/api/plan/carryover"):
        return _handle_plan_lifecycle(root, path, data)
    if path == "/api/plan/okr/delete":
        _check_fields(data, ("id", "revision"), ("cascadeResults", "reassignTo", "archive", "preview", "token", "force"))
        op = archive_okr_card if _bool_opt(data, "archive", False) else delete_okr_card
        return op(
            root,
            _str_req(data, "id"),
            _str_req(data, "revision"),
            cascade_results=_bool_opt(data, "cascadeResults", False),
            reassign_to=_str_opt(data, "reassignTo"),
            preview=_bool_opt(data, "preview", False),
            token=_str_opt(data, "token"),
            force=_bool_opt(data, "force", False),
            actor="manual",
            interface="web",
        )
    if path == "/api/plan/okr/move":
        allowed = {"id", "resultId", "planId", "targetObjectiveId", "revision", "allowDirectionChange", "index", "preview", "token"}
        if not {"targetObjectiveId", "revision"} <= data.keys() or data.keys() - allowed:
            raise ValueError("Проверьте поля операции и версию карточки.")
        if "id" not in data and "resultId" not in data:
            raise ValueError("Проверьте поля операции и версию карточки.")
        if "id" in data and "resultId" in data and data["id"] != data["resultId"]:
            raise ValueError("Проверьте поля операции и версию карточки.")
        kr_id = _str_req(data, "id" if "id" in data else "resultId")
        return okr_move(
            root,
            kr_id,
            _str_req(data, "targetObjectiveId"),
            plan_id=_str_opt(data, "planId"),
            revision=_str_req(data, "revision"),
            allow_direction_change=_bool_opt(data, "allowDirectionChange", False),
            index=data.get("index"),
            preview=_bool_opt(data, "preview", False),
            token=_str_opt(data, "token"),
            actor="manual",
            interface="web",
        )
    if path == "/api/plan/okr/order":
        allowed = {"id", "planId", "objectiveOrder", "objectiveId", "resultOrder", "revision"}
        if data.keys() - allowed or ("id" not in data and "planId" not in data):
            raise ValueError("Проверьте поля операции и версию карточки.")
        if "id" in data and "planId" in data and data["id"] != data["planId"]:
            raise ValueError("Проверьте поля операции и версию карточки.")
        plan_id = _str_req(data, "planId" if "planId" in data else "id")
        return okr_order(
            root,
            plan_id,
            objective_order=data.get("objectiveOrder"),
            objective_id=_str_opt(data, "objectiveId"),
            result_order=data.get("resultOrder"),
            revision=_str_opt(data, "revision"),
            actor="manual",
            interface="web",
        )
    if path == "/api/plan/okr/weights":
        _check_fields(data, ("scope", "ownerId", "items"), ("allowPartial", "preview", "token", "revision"))
        return okr_weights(
            root,
            _str_req(data, "scope"),
            _str_req(data, "ownerId"),
            data["items"],
            allow_partial=_bool_opt(data, "allowPartial", False),
            revision=_str_opt(data, "revision"),
            preview=_bool_opt(data, "preview", False),
            token=_str_opt(data, "token"),
            actor="manual",
            interface="web",
        )
    if path == "/api/plan/okr/criterion-rename":
        _check_fields(data, ("id", "criterionId", "title", "revision"), ("shortLabel",))
        kw: dict[str, Any] = {"short_label": data["shortLabel"]} if "shortLabel" in data else {}
        return okr_criterion_rename(
            root,
            _str_req(data, "id"),
            _str_req(data, "criterionId"),
            title=_str_req(data, "title"),
            revision=_str_req(data, "revision"),
            actor="manual",
            interface="web",
            **kw,
        )
    if path == "/api/plan/okr/criterion-delete":
        _check_fields(data, ("id", "criterionId", "revision"), ("preview", "token"))
        return okr_criterion_delete(
            root,
            _str_req(data, "id"),
            _str_req(data, "criterionId"),
            revision=_str_req(data, "revision"),
            preview=_bool_opt(data, "preview", False),
            token=_str_opt(data, "token"),
            actor="manual",
            interface="web",
        )
    raise ValueError("Неизвестный маршрут жизненного цикла OKR.")
