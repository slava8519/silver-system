"""HTTP adapters for the same sourced OKR operations used by brain-plan."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

from ...core import api as core
from ...core import archive_reader, citations
from ...okr.api import KeyResults, Progress, parse_number
from ...vault import api as vault_api


def periods(root: Path) -> dict[str, Any]:
    """Older HTTP clients use the same plan counts under the original field names."""
    from ...projects.api import ProjectActivity
    catalog = ProjectActivity(root).catalog()
    fields = ("id", "type", "title", "path", "revision", "status", "closedAt", "archiveDates", "hierarchyRecorded")
    rows = [{**{k: plan[k] for k in fields if k in plan}, "objectives": plan["objectiveCount"], "results": plan["resultCount"]}
            for plan in catalog["plans"]]
    return {"name": catalog["name"], "items": rows}


def _fields(data: Mapping[str, Any], required: Collection[str], optional: Collection[str] = ()) -> None:
    if not set(required) <= data.keys() or data.keys() - set(required) - set(optional):
        raise ValueError("Проверьте поля операции и версию карточки.")


def source_page(root: Path, action: str, data: Mapping[str, Any]) -> dict[str, Any]:
    limit, offset = int(data.get("limit", 10)), int(data.get("offset", 0))
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Выберите от 1 до 100 строк и неотрицательное смещение.")
    match = str(data.get("match", "")).strip().casefold()
    if action == "sources":
        rows = ({"id": r["id"], "title": r["title"], "path": r["path"]}
                for r in core.record_headers(root, ("note", "project"), skip_invalid=True)
                if match in (r["title"] + " " + r["path"]).casefold())
        return core.page(rows, limit, offset)
    path = core.find_record(root, str(data.get("id") or ""))
    record = core.read_record(path, include_raw=True)
    if record["type"] not in ("project", "note"):
        raise ValueError("Выберите заметку или проект с подтверждением.")
    plan = archive_reader.latest_plan(record, root=root) if record["type"] == "project" else None

    def candidates() -> Iterator[tuple[int, str, str]]:
        for _, fragment in citations.state_sources(root, path, record):
            yield fragment["start"], fragment["lines"][0]["text"], fragment["ref"]
        for number, line in enumerate(record["body"].splitlines(), record["body_start"]):
            yield number, line, citations.line_ref(line)

    def excerpts() -> Iterator[dict[str, Any]]:
        for number, line, ref in candidates():
            content = line.strip()
            pos = content.casefold().find(match)
            if content and pos >= 0 and not content.startswith("<!--"):
                start = max(0, pos - 100) if len(content) > 600 else 0
                excerpt: dict[str, Any] = {"line": number, "quote": content[start:start + 600], "ref": ref}
                if plan and number >= record["body_start"]:
                    excerpt["archivePlan"] = plan
                yield excerpt
    return core.page(excerpts(), limit, offset)


def write(root: Path, action: str, data: Mapping[str, Any], *, gantt_view: bool = False) -> dict[str, Any]:
    common = {"id", "revision"}
    kr = KeyResults(root)
    if action == "rename":
        _fields(data, common | {"title", "kind"}, ("resultId", "syncFilename"))
        sync_fn = data.get("syncFilename", False)
        if type(sync_fn) is not bool:
            raise ValueError("Проверьте поля операции и версию карточки.")
        return vault_api.okr_rename(
            root, data["id"], kind=data["kind"], title=data["title"], revision=data["revision"],
            result_id=data.get("resultId"), actor="manual", sync_filename=sync_fn, interface="web",
        )
    if action == "initiative":
        from ...okr.api import create_initiative
        _fields(data, common | {"title", "requestId"}, ("projectId",))
        return create_initiative(
            kr, data["id"], title=data["title"], revision=data["revision"],
            request_id=data["requestId"], project=data.get("projectId"),
        )
    if action == "criterion":
        direct = ("unit", "operator", "target", "primary", "baseline", "weight", "period", "mode", "ratio", "proportional", "source", "reason")
        optional = (*direct, "monthlyTargets", "shortLabel")
        _fields(data, common | {"title", "kind", "requestId"}, optional)
        kwargs: dict[str, Any] = {k: data[k] for k in direct if k in data}
        if "monthlyTargets" in data:
            kwargs["monthly_targets"] = data["monthlyTargets"]
        if "shortLabel" in data:
            kwargs["short_label"] = data["shortLabel"]
        return kr.add_criterion(
            data["id"], title=data["title"], kind=data["kind"], revision=data["revision"],
            request_id=data["requestId"], actor="manual", **kwargs,
        )
    if action == "criterion-target":
        direct_t = ("unit", "period", "mode", "ratio", "proportional", "source", "reason")
        optional_t = (*direct_t, "monthlyTargets", "clearMonthTargets", "shortLabel", "weight")
        _fields(data, common | {"criterionId", "target", "operator"}, optional_t)
        if "weight" in data and data["weight"] is not None:
            if type(data["weight"]) is bool:
                raise ValueError("Вес критерия должен быть от 0 до 1.")
            w_dec = Decimal(parse_number(data["weight"]))
            if not 0 <= w_dec <= 1:
                raise ValueError("Вес критерия должен быть от 0 до 1.")
        t_kwargs: dict[str, Any] = {k: data[k] for k in direct_t if k in data}
        if "monthlyTargets" in data:
            t_kwargs["monthly_targets"] = data["monthlyTargets"]
        if "clearMonthTargets" in data:
            t_kwargs["clear_month_targets"] = data["clearMonthTargets"]
        if "shortLabel" in data:
            t_kwargs["short_label"] = data["shortLabel"]
        updated = kr.set_criterion_target(
            data["id"], data["criterionId"], operator=data["operator"], target=data["target"], revision=data["revision"],
            actor="manual", **t_kwargs,
        )
        if "weight" in data:
            return kr.set_criterion_weight(
                data["id"], data["criterionId"], weight=data["weight"], revision=updated["revision"],
            )
        return updated
    if action == "criterion-weight":
        _fields(data, common | {"criterionId", "weight"})
        return kr.set_criterion_weight(
            data["id"], data["criterionId"], weight=data["weight"], revision=data["revision"],
        )
    if action == "criterion-resolve":
        _fields(data, common | {"criterionId", "resolution", "date"}, ("source", "reason", "ownerConfirmed"))
        return kr.resolve_criterion(
            data["id"], data["criterionId"],
            resolution=data["resolution"], date=data["date"],
            source=data.get("source"), reason=data.get("reason"),
            actor="manual", owner_confirmed=data.get("ownerConfirmed", True),
            revision=data["revision"],
        )
    if action in ("measure", "observe"):
        fields = {"date", "source", "revision"} | ({"value"} if "value" in data else {"numerator", "denominator"})
        required = fields | {"id"}
        if "literalSpan" in data and "literal_span" in data and data["literalSpan"] != data["literal_span"]:
            raise ValueError("Проверьте поля операции и версию карточки.")
        span = data["literalSpan"] if "literalSpan" in data else data.get("literal_span")
        if action == "observe":
            _fields(data, required | {"criterionId"}, ("baseline", "literalSpan", "literal_span", "displayNote"))
            return kr.observe_criterion(
                data["id"], data["criterionId"], baseline=data.get("baseline", False),
                literal_span=span, display_note=data.get("displayNote"), **{k: data[k] for k in fields},
            )
        _fields(data, required, ("literalSpan", "literal_span", "displayNote"))
        return kr.measure(data["id"], literal_span=span, display_note=data.get("displayNote"), **{k: data[k] for k in fields})
    if action == "weight":
        _fields(data, common | {"weight"}, ("taskId",))
        return Progress(root).set_weight(
            data["id"], weight=data["weight"], revision=data["revision"], task_id=data.get("taskId"),
        )
    required = common | {"value", "date", "kind"}
    if not gantt_view:
        if not {"resultId", "expectedPlanId"} <= data.keys():
            raise core.ConflictError("Форма устарела. Перечитайте текущую карточку перед изменением готовности.")
        required |= {"resultId", "expectedPlanId"}
    if "workEventId" in data and "work_event_id" in data and data["workEventId"] != data["work_event_id"]:
        raise ValueError("Проверьте поля операции и версию карточки.")
    work_event_id = data["workEventId"] if "workEventId" in data else data.get("work_event_id")
    _fields(data, required, ("reason", "source", "sources", "workEventId", "work_event_id", "ownerConfirmed", "count"))
    with core.write_lock(root):
        if not gantt_view:
            from ...planning.api import membership
            try:
                result = kr.find(data["resultId"])[2]
                objective = result.get("objective_id")
                plan_id = kr.objective(objective)["planId"] if objective else None
                if plan_id is not None:
                    kr.active_plan(plan_id, closed_message="План закрыт. Для изменения готовности откройте текущую карточку работы.")
            except FileNotFoundError as error:
                raise core.ConflictError("Карточка КР или её план больше недоступны. Обновите карточку.") from error
            if plan_id != data["expectedPlanId"] or data["id"] not in membership(result["body"], root=root, record=result)[0]:
                raise core.ConflictError("План или состав инициатив КР изменился. Обновите карточку.")
        return vault_api.task_readiness(
            root, data["id"], value=data["value"], date=data["date"], kind=data["kind"],
            revision=data["revision"], actor="manual", reason=data.get("reason"),
            source=data.get("source"), sources=data.get("sources"), work_event_id=work_event_id,
            owner_confirmed=data.get("ownerConfirmed", False),
            count=data.get("count"), from_gantt=gantt_view, interface="web",
        )
