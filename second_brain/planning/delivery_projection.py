"""One placement per KR, independent of work dates and the measurement window."""

from __future__ import annotations

from typing import Any, Mapping, Sequence, cast

from ..okr.api import effective_kr_kind
from ..work.api import snapshot_digest
from .delivery_types import (
    DeliveryComposition,
    DeliveryGoal,
    DeliveryMetric,
    DeliveryReportContent,
    DeliveryResult,
    PlacementInfo,
    WorkSummary,
)
from .gantt_metrics import metric_window
from .gantt_outcomes import outcome_at
from .report_metrics import (
    build_month_series,
    build_quarter_metrics,
    goal_objective_metrics,
    kr_layout_band,
    plan_bounds,
    plan_day as plan_day,
    sort_delivery_objectives,
)


def placement(outcome: Mapping[str, Any] | None) -> PlacementInfo:
    decision = outcome or {}
    agreed = (decision.get("due") or "")[:7] or decision.get("dueMonth")
    month = agreed or decision.get("proposedMonth")
    status = "agreed" if agreed else "proposed" if month else "unknown"
    return {"deliveryMonth": month, "deliveryStatus": status}


def work_summary(row: Mapping[str, Any], tasks: Mapping[str, Mapping[str, Any]], today: str) -> WorkSummary:
    work = row.get("workProgress") or {}
    value: str | None = work.get("value")
    estimated = bool(work.get("hasEstimates"))
    if value is not None:
        return {"workReadiness": value, "workEstimated": estimated, "planned": False}
    children = [tasks.get(key, {}) for key in row.get("taskIds", ())]
    outcome = row.get("outcome") or {}
    start = outcome.get("start")
    planned = bool(start and start > today or children and all(
        t.get("start") and t["start"] > today and not t.get("completed") and not t.get("readiness") for t in children))
    return {"workReadiness": value, "workEstimated": estimated,
            "planned": planned and not (outcome.get("completed") or outcome.get("confirmedOnTime"))}


def decisions_for(
    goals: Sequence[Mapping[str, Any]],
    transfers: Sequence[Mapping[str, Any]],
    plan_id: str,
    day: str,
    tasks: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Retain the decision independently from current membership and operator identity."""
    rows: list[dict[str, Any]] = []
    for transfer in transfers:
        if transfer["changedOn"] > day:
            continue
        target = transfer["targetPlanId"] == plan_id
        owner = transfer["targetObjectiveId"] if target else transfer["objectiveId"]
        rows.append({**transfer, "objectiveId": owner})
    seen = {(r["resultId"], r["changedOn"], r["from"], r["to"]) for r in rows}
    for goal in goals:
        linked: dict[str, list[str]] = {}
        for result in goal["results"]:
            for task_id in result.get("taskIds", []):
                linked.setdefault(task_id, []).append(result["id"])
            outcome = result.get("outcome") or {}
            for entry in outcome.get("history") or [outcome]:
                decision = entry.get("customerDecision")
                if not isinstance(decision, dict) or decision.get("changedOn", "") > day:
                    continue
                key = (result["id"], decision.get("changedOn"), decision.get("from"), decision.get("to"))
                if key in seen or any(ref.get("unavailable") for ref in decision.get("sources", ())):
                    continue
                rows.append({**decision, "objectiveId": goal["id"], "resultId": result["id"],
                             "title": result["title"], "customerDecision": True})
                seen.add(key)
        for task_id, identifiers in linked.items():
            task = tasks.get(task_id, {})
            for change in task.get("dueChanges", ()):
                if (change.get("customerDecision") is not True or not change.get("changedOn")
                        or change["changedOn"] > day or not change.get("sources")
                        or any(ref.get("unavailable") for ref in change["sources"])):
                    continue
                rows.append({"taskId": task_id, "resultIds": identifiers, "objectiveId": goal["id"],
                             "title": task["title"], "customerDecision": True, "from": change["before"],
                             "to": change["after"], "changedOn": change["changedOn"],
                             "reason": change["reason"], "sources": change["sources"]})
    return rows


def _metrics(rows: Sequence[Mapping[str, Any]], cutoff: str, month: str) -> dict[str, list[DeliveryMetric]]:
    grouped: dict[str, list[DeliveryMetric]] = {}
    seen: set[tuple[str, str]] = set()
    for metric in metric_window([dict(r) for r in rows], cutoff, month, keep_proof=True):
        key = (metric["resultId"], "primary" if metric.get("primary") else metric["id"])
        if key in seen:
            continue
        seen.add(key)
        resolution: dict[str, Any] = metric.get("resolution") or {}
        if resolution.get("status") == "cancelled":
            continue
        record: dict[str, Any] = {k: v for k, v in metric.items() if not k.endswith("History") and k not in (
            "history", "points", "resolution", "excluded", "criterionWeight")}
        end_month = min(month, cutoff[:7])
        if metric["period"] == "quarter":
            end_month = f"{month[:4]}-{(int(month[5:]) + 2) // 3 * 3:02}"
        record["history"] = [h for h in metric.get("history", ()) if h["date"] <= cutoff
                             and h["date"][:7] <= end_month and not (h.get("source") or {}).get("unavailable")]
        if resolution:
            record["resolution"] = resolution
            source = resolution.get("source") or {}
            if resolution.get("status") == "accepted_by_stakeholder" and source and not source.get("unavailable"):
                record["acceptedOn"] = resolution["date"]
        if record.get("measurement") and record["measurement"].get("source"):
            record["measurement"] = {**record["measurement"], "sources": [record["measurement"]["source"]]}
        grouped.setdefault(key[0], []).append(cast(DeliveryMetric, record))
    return grouped


def _summary(row: Mapping[str, Any], node: Mapping[str, Any], day: str) -> dict[str, Any]:
    outcome = outcome_at(row.get("outcome"), day)
    fields = ("readiness", "readinessBasis", "hasEstimates", "awaitingAcceptance")
    result: dict[str, Any] = {k: row[k] for k in ("id", "title", "workReadiness", "workEstimated", "planned") if k in row}
    result.update({k: node.get(k) for k in fields})
    if outcome:
        result["outcome"] = {k: v for k, v in outcome.items() if k != "history"}
    return result


def delivery_report(
    view: Mapping[str, Any],
    day: str,
    months: list[str],
    readiness_day: str,
    month: str | None,
) -> DeliveryReportContent:
    cutoff = min(day, readiness_day)
    selected = month if month is not None else day[:7]
    metrics = _metrics(view["metrics"], cutoff, selected)
    # A display filter is not a change to the facts behind a briefing.
    facts = metrics if selected == day[:7] else _metrics(view["metrics"], cutoff, day[:7])
    tasks = {t["id"]: [t.get(k) for k in ("id", "title", "start", "due", "forecast", "completed",
                                          "status", "readiness")] for t in view["items"]}
    nodes = {row["key"]: row for row in view["tree"] if row["kind"] in ("objective", "result")}
    raw_by_result: dict[str, list[Mapping[str, Any]]] = {}
    for raw_metric in view["metrics"]:
        raw_by_result.setdefault(str(raw_metric["resultId"]), []).append(raw_metric)
    goals: list[DeliveryGoal] = []
    for goal in view["objectives"]:
        if goal.get("exclusion") and goal["exclusion"].get("kind") != "children":
            continue
        results: list[DeliveryResult] = []
        goal_kr_metrics: list[list[DeliveryMetric]] = []
        for kr in goal["results"]:
            if kr.get("exclusion"):
                continue
            row = _summary(kr, nodes.get("result/" + kr["id"], {}), cutoff)
            row.update(placement(row.get("outcome")))
            kr_raw = raw_by_result.get(kr["id"], [])
            row_outcome = row.get("outcome")
            if row_outcome is not None or kr.get("outcome") is not None:
                kr_kind = effective_kr_kind(row_outcome, kr_raw, kr)
            elif kr.get("krKind") in ("monthly_metric", "quarterly_metric", "deadline"):
                kr_kind = str(kr["krKind"])
            else:
                kr_kind = effective_kr_kind(row_outcome, kr_raw, kr)
            row["krKind"] = kr_kind
            row["layoutBand"] = kr_layout_band(kr_kind, row.get("deliveryMonth"))
            row["weight"] = kr.get("weight")
            kr_metrics = metrics.get(kr["id"], [])
            row["metrics"] = kr_metrics
            goal_kr_metrics.append(kr_metrics)
            if kr_kind == "monthly_metric":
                kr_with_outcome = {**kr, "outcome": row_outcome} if row_outcome is not None else kr
                closed_months, month_series = build_month_series(kr_with_outcome, kr_raw, months, cutoff)
                row["closedMonths"] = closed_months
                row["monthSeries"] = month_series
                row["briefBasis"] = snapshot_digest([month_series,
                                                     [tasks.get(t) for t in kr.get("taskIds", [])]])
            else:
                if kr_kind == "quarterly_metric":
                    row["quarterMetrics"] = build_quarter_metrics(kr_metrics, kr_raw, months, cutoff)
                row["briefBasis"] = snapshot_digest([facts.get(kr["id"], []),
                                                     [tasks.get(t) for t in kr.get("taskIds", [])]])
            results.append(cast(DeliveryResult, row))
        summary = _summary(goal, nodes.get("objective/" + goal["id"], {}), cutoff)
        if "status" in goal:
            summary["status"] = goal["status"]
        comp: DeliveryComposition = goal["composition"]
        obj_metrics = goal_objective_metrics(goal["id"], goal_kr_metrics)
        goals.append(cast(DeliveryGoal, {**summary, "results": results, "metrics": obj_metrics, "composition": comp}))
    ordered_goals = sort_delivery_objectives(goals, view.get("planOrder"))
    period, start, end = plan_bounds(view)
    content: DeliveryReportContent = {
        "formatVersion": 2,
        "id": view["id"],
        "title": view["title"],
        "asOf": day,
        "months": months,
        "objectives": ordered_goals,
        "metricMonth": selected,
        "transfers": [],
        "decisions": [r for r in view["decisions"] if r["changedOn"] <= cutoff],
        "readinessAsOf": readiness_day,
        "readOnly": view["status"] == "closed",
        "snapshotId": None,
        "planRevision": view["revision"],
    }
    if "status" in view:
        content["status"] = view["status"]
    if period is not None:
        content["period"] = period
    if start is not None:
        content["start"] = start
    if end is not None:
        content["end"] = end
    return content
