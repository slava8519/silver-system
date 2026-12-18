"""One placement per KR, independent of work dates and the measurement window."""

from __future__ import annotations

import re
from typing import Any

from .cycle_snapshots import snapshot_digest
from .gantt_metrics import metric_window
from .gantt_outcomes import outcome_at

Row = dict[str, Any]


def placement(outcome: Row | None) -> Row:
    decision = outcome or {}
    agreed = (decision.get("due") or "")[:7] or decision.get("dueMonth")
    month = agreed or decision.get("proposedMonth")
    status = "agreed" if agreed else "proposed" if month else "unknown"
    return {"deliveryMonth": month, "deliveryStatus": status}


def work_summary(row: Row, tasks: dict[str, Row], today: str) -> Row:
    work = row.get("workProgress") or {}
    result = {"workReadiness": work.get("value"), "workEstimated": bool(work.get("hasEstimates"))}
    if result["workReadiness"] is not None:
        return {**result, "planned": False}
    children = [tasks.get(key, {}) for key in row.get("taskIds", ())]
    outcome = row.get("outcome") or {}
    start = outcome.get("start")
    planned = bool(start and start > today or children and all(
        t.get("start") and t["start"] > today and not t.get("completed") and not t.get("readiness") for t in children))
    return {**result, "planned": planned and not (outcome.get("completed") or outcome.get("confirmedOnTime"))}


def plan_day(title: str, today: str) -> str:
    """An explicit quarter takes precedence over activity inferred from unrelated dates."""
    match = re.fullmatch(r"(?i)(?:OKR\s+)?(?:Q([1-4])|(IV|III|II|I|[1-4])(?:-?й)?\s+кв(?:артал)?\.?)\s+(\d{4})",
                         title.strip())
    if not match or match[3] == "0000":
        return today
    token = (match[1] or match[2]).upper()
    number = int(token) if token.isdigit() else ("I", "II", "III", "IV").index(token) + 1
    start = f"{match[3]}-{number * 3 - 2:02d}-01"
    end = f"{match[3]}-{number * 3:02d}-{31 if number in (1, 4) else 30}"
    return min(max(today, start), end)


def decisions_for(goals: list[Row], transfers: list[Row], plan_id: str, day: str, tasks: dict[str, Row]) -> list[Row]:
    """Retain the decision independently from current membership and operator identity."""
    rows = []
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


def _metrics(rows: list[Row], cutoff: str, month: str) -> dict[str, list[Row]]:
    grouped: dict[str, list[Row]] = {}
    seen: set[tuple[str, str]] = set()
    for metric in metric_window(rows, cutoff, month, keep_proof=True):
        key = (metric["resultId"], "primary" if metric.get("primary") else metric["id"])
        if key in seen:
            continue
        seen.add(key)
        resolution: Row = metric.get("resolution") or {}
        if resolution.get("status") == "cancelled":
            continue
        record = {k: v for k, v in metric.items() if not k.endswith("History") and k not in (
            "history", "points", "resolution", "excluded")}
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
        grouped.setdefault(key[0], []).append(record)
    return grouped


def _summary(row: Row, node: Row, day: str) -> Row:
    outcome = outcome_at(row.get("outcome"), day)
    fields = ("readiness", "readinessBasis", "hasEstimates", "awaitingAcceptance")
    result = {k: row[k] for k in ("id", "title", "workReadiness", "workEstimated", "planned") if k in row}
    result.update({k: node.get(k) for k in fields})
    if outcome:
        result["outcome"] = {k: v for k, v in outcome.items() if k != "history"}
    return result


def delivery_report(view: Row, day: str, months: list[str], readiness_day: str, month: str | None) -> Row:
    cutoff = min(day, readiness_day)
    selected = month if month is not None else day[:7]
    metrics = _metrics(view["metrics"], cutoff, selected)
    # A display filter is not a change to the facts behind a briefing.
    facts = metrics if selected == day[:7] else _metrics(view["metrics"], cutoff, day[:7])
    tasks = {t["id"]: [t.get(k) for k in ("id", "title", "start", "due", "forecast", "completed",
                                          "status", "readiness")] for t in view["items"]}
    nodes = {row["key"]: row for row in view["tree"] if row["kind"] in ("objective", "result")}
    goals = []
    for goal in view["objectives"]:
        if goal.get("exclusion") and goal["exclusion"].get("kind") != "children":
            continue
        results = []
        for kr in goal["results"]:
            if kr.get("exclusion"):
                continue
            row = _summary(kr, nodes.get("result/" + kr["id"], {}), cutoff)
            row.update(placement(row.get("outcome")))
            row["metrics"] = metrics.get(kr["id"], [])
            row["briefBasis"] = snapshot_digest([facts.get(kr["id"], []),
                                                 [tasks.get(t) for t in kr.get("taskIds", [])]])
            results.append(row)
        summary = _summary(goal, nodes.get("objective/" + goal["id"], {}), cutoff)
        goals.append({**summary, "results": results, "metrics": [], "composition": goal["composition"]})
    return {"formatVersion": 2, "id": view["id"], "title": view["title"], "asOf": day, "months": months,
            "objectives": goals, "metricMonth": selected, "transfers": [],
            "decisions": [r for r in view["decisions"] if r["changedOn"] <= cutoff],
            "readinessAsOf": readiness_day, "readOnly": view["status"] == "closed",
            "snapshotId": None, "planRevision": view["revision"]}
