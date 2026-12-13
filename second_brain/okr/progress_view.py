"""One board read for the traditional progress drilldown and auditable pairs."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal, localcontext
from typing import Any

from ..core import brief
from .okr import KeyResults
from .okr_readiness import plain_decimal

Row = dict[str, Any]


def validate_progress_scope(objective_id: str | None, result_id: str | None) -> None:
    if objective_id is not None and result_id is not None:
        raise ValueError("For progress, choose either objective_id or result_id, never both.")
    if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in (objective_id, result_id)):
        raise ValueError("Provide a non-empty objective_id or result_id.")


def _select(board: Row, objective_id: str | None, result_id: str | None) -> tuple[Row, list[Row], list[Row]]:
    goals = board["objectives"]
    if objective_id is not None:
        goals = [g for g in goals if g["id"] == objective_id]
        if not goals:
            raise FileNotFoundError("Цель отсутствует в этом плане.")
    if result_id is not None:
        for goal in goals:
            for result in goal["results"]:
                if result["id"] == result_id:
                    return result, [goal], [result]
        raise FileNotFoundError("КР отсутствует в этом плане.")
    selected = goals[0] if objective_id is not None else board["plan"]
    return selected, goals, [r for g in goals for r in g["results"]]


def _progress(progress: Row | None) -> Row | None:
    if not progress:
        return None
    summary = {k: v for k, v in progress.items()
               if k not in ("missingWeights", "missingValues", "contributions", "effectiveWeights")}
    summary.update(missingWeightCount=len(progress["missingWeights"]), missingValueCount=len(progress["missingValues"]))
    return summary


def _evidence(observation: Row | None, *, legacy: bool = False) -> Row | None:
    if observation is None:
        return None
    result = dict(observation)
    if "reason" in result:
        brief.clip_fields(result, ("reason",))
    if result.get("source"):
        source = result["source"]
        result["source"] = {k: source[k] for k in ("path", "line", "unavailable") if k in source}
        if not legacy and source.get("id") is not None:
            # verify_citations reserves id for card references without a path.
            result["source"]["sourceId"] = source["id"]
    if not legacy and result.get("line") == 0:
        result.pop("line")  # State entries have no Markdown row at line zero.
    return result


def _level_page(
    board: Row, selected: Row, goals: list[Row], results: list[Row], level: str, limit: int, offset: int,
) -> Row:
    """Preserve the original one-level CLI and MCP response."""
    members = goals
    weights = {}
    if level == "objective":
        members = results
        weights = {r["id"]: r.get("weight") for r in members}
    elif level == "result":
        tasks = {task["id"]: task for task in board["items"]}
        members = [tasks.get(key, {"id": key, "missing": True}) for key in selected["taskIds"]]
        weights = selected.get("taskWeights", {})
    progress = (board if level == "plan" else selected).get("progress")
    output = {k: selected[k] for k in ("id", "title", "path", "exclusion") if k in selected}
    brief.clip_fields(output, ("title",))
    output.update(historical=board["historical"], progress=_progress(progress))
    rows = brief.page(members, limit, offset)
    items = []
    for member in rows["items"]:
        item = {k: member.get(k) for k in ("id", "title", "path")}
        item["effectiveWeight"] = (progress or {}).get("effectiveWeights", {}).get(member["id"])
        exclusion = member.get("exclusion") or selected.get("exclusion")
        if exclusion:
            item["exclusion"] = exclusion
        if level != "plan":
            item["weight"] = weights.get(member["id"])
            item["contribution"] = (progress or {}).get("contributions", {}).get(member["id"])
        if level == "result":
            item["readiness"] = _evidence(member.get("readiness"), legacy=True)
        else:
            p = member.get("progress")
            item.update(value=p["value"] if p else None, hasEstimates=p["hasEstimates"] if p else None)
        brief.clip_fields(item, ("title",))
        items.append(item)
    return {**output, **rows, "items": items, "limit": limit, "offset": offset}


def _work(result: Row, tasks: dict[str, Row]) -> Iterator[Row]:
    progress = result.get("progress") or {}
    for key in result["taskIds"]:
        task = tasks.get(key, {})
        row = {
            "taskId": key, "title": task.get("title"),
            "weight": result.get("taskWeights", {}).get(key),
            "effectiveWeight": progress.get("effectiveWeights", {}).get(key),
            "contribution": progress.get("contributions", {}).get(key),
            "readiness": _evidence(task.get("readiness")),
        }
        if task.get("missing") or not task:
            row["unresolved"] = True
        if task.get("exclusion"):
            row["exclusion"] = task["exclusion"]
        if task.get("resolution"):
            row["resolution"] = _evidence(task["resolution"])
        if task.get("excludedFromCalculation"):
            row["excludedFromCalculation"] = True
        if task.get("snapshotLine"):
            row["snapshotLine"] = task["snapshotLine"]
        yield row


def _criteria(result: Row) -> Iterator[Row]:
    for criterion in result.get("criteria", ()):
        row = {k: criterion.get(k) for k in (
            "title", "kind", "primary", "unit", "operator", "target", "weight", "effectiveWeight",
            "met", "factualProgress", "effectiveProgress", "excludedFromCalculation",
        )}
        row.update(criterionId=criterion["id"], criteriaMet=result.get("criteriaMet"), contribution=None)
        for key in ("baseline", "measurement", "resolution"):
            row[key] = _evidence(criterion.get(key))
        # A local weighted share of the criterion score. It never sets criteriaMet or task readiness.
        if row["effectiveWeight"] is not None and row["effectiveProgress"] is not None:
            with localcontext() as ctx:
                ctx.prec = 600
                row["contribution"] = plain_decimal(Decimal(row["effectiveWeight"]) * Decimal(row["effectiveProgress"]))
        yield row


def _pairs(goals: list[Row], results: list[Row], tasks: dict[str, Row], details: str) -> Iterator[Row]:
    parents = {goal["id"]: goal.get("progress") or {} for goal in goals}
    for result in results:
        parent = parents[result["objectiveId"]]
        progress = result.get("progress") or {}
        rows = _work(result, tasks) if details == "work" else _criteria(result)
        for row in rows:
            row.update(objectiveId=result["objectiveId"], resultId=result["id"],
                       resultTitle=result["title"], resultReadiness=progress.get("value"))
            if details == "work":
                row.update(resultWeight=result.get("weight"),
                           resultEffectiveWeight=parent.get("effectiveWeights", {}).get(result["id"]),
                           resultContribution=parent.get("contributions", {}).get(result["id"]))
            if result.get("exclusion"):
                row["resultExclusion"] = result["exclusion"]
            if progress.get("retained"):
                row["retained"] = True
            if progress.get("hasEstimates"):
                row["hasEstimates"] = True
            row["excluded"] = bool(row.get("exclusion") or row.get("resultExclusion") or row.get("excludedFromCalculation"))
            yield row


def _detail_page(
    board: Row, selected: Row, goals: list[Row], results: list[Row], level: str, details: str, limit: int, offset: int,
) -> Row:
    plan = board["plan"]
    tasks = {t["id"]: t for t in board["items"]}
    recorded = board["hierarchyRecorded"]
    summary: Row = {
        "objectives": len(goals), "results": len(results),
        "emptyObjectives": sum(not g["results"] for g in goals),
        "planTasks": len(tasks), "unlinkedTasks": len(set(board["gaps"]["unlinkedTaskIds"])),
        "uniqueTasks": len({key for r in results for key in r["taskIds"]}),
        "links": 0, "zeroWeights": 0, "missingWeights": 0, "missingValues": 0,
        "excluded": 0, "unresolved": 0, "unavailableSources": 0,
    }
    child_key = "taskIds" if details == "work" else "criteria"
    summary["emptyResults"] = sum(child_key in r and not r[child_key] for r in results)
    missing = sum(child_key not in r for r in results)
    if missing:
        summary["unrecordedResults"] = missing
    value_key = "readiness" if details == "work" else "measurement"
    items = []
    for row in _pairs(goals, results, tasks, details):
        if offset <= summary["links"] < offset + limit:
            brief.clip_fields(row, ("resultTitle", "title"))
            items.append(row)
        summary["links"] += 1
        summary["zeroWeights"] += row["weight"] == "0"
        summary["missingWeights"] += row["weight"] is None
        summary["missingValues"] += row[value_key] is None
        summary["excluded"] += row["excluded"]
        summary["unresolved"] += bool(row.get("unresolved"))
        for key in (value_key, "baseline", "resolution"):
            summary["unavailableSources"] += bool(((row.get(key) or {}).get("source") or {}).get("unavailable"))
    end = offset + len(items)
    more = end < summary["links"]
    return {
        "planId": plan["id"], "planPath": plan["path"], "scope": level, "id": selected["id"], "details": details,
        "historical": board["historical"], "hierarchyRecorded": recorded,
        **({"closedAt": plan["closedAt"]} if board["historical"] else {}),
        "progress": _progress((board if level == "plan" else selected).get("progress")),
        "summary": summary if recorded else None, "items": items,
        "offset": offset, "pageSize": len(items), "total": summary["links"], "totalMatching": summary["links"],
        "truncated": more, **({"nextOffset": end} if more else {}),
    }


def progress_page(
    service: KeyResults, plan_id: str, *, objective_id: str | None = None, result_id: str | None = None,
    details: str | None = None, limit: int = brief.DEFAULT_LIMIT, offset: int = 0,
) -> Row:
    """Read one live or frozen board. Count the entire chosen scope before paging its links."""
    validate_progress_scope(objective_id, result_id)
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise ValueError("Provide a non-empty plan_id.")
    if details not in (None, "work", "criteria"):
        raise ValueError("For progress, details must be 'work' or 'criteria'.")
    if type(limit) is not int or type(offset) is not int or not 1 <= limit <= brief.MAX_LIMIT or offset < 0:
        raise ValueError("Укажите от 1 до 100 строк и неотрицательное смещение.")
    board = service.board(plan_id)
    level = "objective" if objective_id else "result" if result_id else "plan"
    selected, goals, results = _select(board, objective_id, result_id)
    if details is None:
        return _level_page(board, selected, goals, results, level, limit, offset)
    return _detail_page(board, selected, goals, results, level, details, limit, offset)
