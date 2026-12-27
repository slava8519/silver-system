"""HTTP adapters for the same sourced OKR operations used by brain-plan."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from pathlib import Path
from typing import Any

from ...core import api as core
from ...core import archive_reader, citations
from ...okr.api import KeyResults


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
    from ...okr.api import Progress
    common = {"id", "revision"}
    kr = KeyResults(root)
    if action == "rename":
        from ...okr.api import rename
        _fields(data, common | {"title", "kind"}, ("resultId",))
        return rename(
            kr, data["id"], kind=data["kind"], title=data["title"], revision=data["revision"],
            result_id=data.get("resultId"), actor="manual",
        )
    if action == "initiative":
        from ...okr.api import create_initiative
        _fields(data, common | {"title", "requestId"}, ("projectId",))
        return create_initiative(
            kr, data["id"], title=data["title"], revision=data["revision"],
            request_id=data["requestId"], project=data.get("projectId"),
        )
    if action == "criterion":
        optional = ("unit", "operator", "target", "primary", "baseline", "weight", "period", "mode", "ratio", "source", "reason")
        _fields(data, common | {"title", "kind", "requestId"}, optional)
        return kr.add_criterion(
            data["id"], title=data["title"], kind=data["kind"], revision=data["revision"],
            request_id=data["requestId"], actor="manual", **{k: data[k] for k in optional if k in data},
        )
    if action == "criterion-target":
        change_fields = ("unit", "period", "mode", "ratio", "source", "reason")
        _fields(data, common | {"criterionId", "target", "operator"}, change_fields)
        return kr.set_criterion_target(
            data["id"], data["criterionId"], operator=data["operator"], target=data["target"], revision=data["revision"],
            actor="manual", **{k: data[k] for k in change_fields if k in data},
        )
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
            _fields(data, required | {"criterionId"}, ("baseline", "literalSpan", "literal_span"))
            return kr.observe_criterion(
                data["id"], data["criterionId"], baseline=data.get("baseline", False),
                literal_span=span, **{k: data[k] for k in fields},
            )
        _fields(data, required, ("literalSpan", "literal_span"))
        return kr.measure(data["id"], literal_span=span, **{k: data[k] for k in fields})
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
        return Progress(root).set_readiness(
            data["id"], value=data["value"], date=data["date"], kind=data["kind"],
            revision=data["revision"], actor="manual", reason=data.get("reason"),
            source=data.get("source"), sources=data.get("sources"), work_event_id=work_event_id,
            owner_confirmed=data.get("ownerConfirmed", False),
            count=data.get("count"), from_gantt=gantt_view,
        )
