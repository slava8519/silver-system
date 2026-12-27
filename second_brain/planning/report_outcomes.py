"""Presentation of dated goal and task decisions in the quarterly report."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from ..core import storage
from ..core.types import project_status_group, task_is_inactive
from .gantt_outcomes import outcome_at

Row = dict[str, Any]
_FIELDS = ("mode", "due", "dueQuarter", "previousDue", "previousQuarter", "completed",
           "confirmedOnTime", "changedOn", "reason", "dueChangedOn", "dueReason")


def report_outcomes(view: Row, as_of: str, plan_day: str) -> dict[str, Row]:
    """Project the decision effective on the report day, leaving the audit trail in Gantt."""
    outcomes = {}
    progress = {node["key"]: node.get("readiness") for node in view["tree"] if node["kind"] in ("objective", "result")}
    for goal in view["objectives"]:
        members = [("objective/", goal), *(("result/", result) for result in goal["results"])]
        for prefix, row in members:
            if row.get("outcome"):
                selected = outcome_at(row["outcome"], as_of)
                if selected:
                    owner = prefix + row["id"]
                    value = progress.get(owner)
                    timed = selected["mode"] == "deadline" or selected.get("due") or selected.get("dueQuarter")
                    active = (bool(timed) and not row.get("exclusion") and not selected.get("completed")
                              and not selected.get("confirmedOnTime") and as_of == plan_day
                              and value is not None and 0 < Decimal(value) < 100)
                    if row.get("exclusion"):
                        selected = _transfer_for_quarter(selected, _quarter(as_of))
                    outcomes[owner] = {**{key: selected.get(key) for key in _FIELDS}, "inProgress": active}
                    if "start" in selected:
                        outcomes[owner]["start"] = selected["start"]
    return outcomes


def _quarter(day: str) -> str:
    parsed = date.fromisoformat(day)
    return f"{parsed.year:04d}-Q{1 + (parsed.month - 1) // 3}"


def _moved_from(outcome: Row, quarter: str) -> bool:
    before = outcome.get("previousDue") or outcome.get("previousQuarter")
    after = outcome.get("due") or outcome.get("dueQuarter")
    if not before or not after or before == after:
        return False
    return (_quarter(before) if storage.iso_date(before) else before) == quarter


def _transfer_for_quarter(outcome: Row, quarter: str) -> Row:
    """Keep the original dated decision when a later quarter reschedules it again."""
    for event in reversed(outcome.get("history", ())):
        if not (event.get("due") or event.get("dueQuarter")):
            break
        if _moved_from(event, quarter):
            return dict(event)
    return outcome


def report_transfers(goals: list[Row], outcomes: dict[str, Row], as_of: str) -> list[Row]:
    """An excluded row is only shown as a transfer from its original quarter."""
    quarter = _quarter(as_of)
    rows = []
    for goal in goals:
        key = "objective/" + goal["id"]
        if goal.get("exclusion") and _moved_from(outcomes.get(key, {}), quarter):
            rows.append({"ownerKey": key, "title": goal["title"], "outcome": outcomes[key]})
            continue
        for result in goal["results"]:
            key = "result/" + result["id"]
            if result.get("exclusion") and _moved_from(outcomes.get(key, {}), quarter):
                rows.append({"ownerKey": key, "objectiveId": goal["id"], "title": result["title"],
                             "outcome": outcomes[key]})
    return rows


def _day_text(day: str, en: bool) -> str:
    return day if en else date.fromisoformat(day).strftime("%d.%m.%Y")


def _deadline(day: str | None, quarter: str | None, en: bool) -> str:
    if day:
        return _day_text(day, en)
    if not quarter:
        return ""
    year, number = quarter.split("-Q")
    return f"Q{number} {year}" if en else f"{number} квартал {year}"


def outcome_text(outcome: Row, en: bool) -> str:
    """A missing completion date is never filled with the deadline or decision date."""
    previous = _deadline(outcome.get("previousDue"), outcome.get("previousQuarter"), en)
    due = _deadline(outcome.get("due"), outcome.get("dueQuarter"), en)
    parts = []
    moved = bool(previous and due and previous != due)
    if moved:
        parts.append(("Rescheduled " if en else "Перенос ") + previous + " → " + due)
    elif due:
        parts.append(("Due " if en else "Срок ") + due)
    if outcome.get("confirmedOnTime"):
        parts.append("Completed on time" if en else "Выполнено в срок")
    elif outcome.get("completed"):
        actual = outcome["completed"]
        label = "Completed" if en else "Выполнено"
        if due:
            late = actual > outcome["due"] if outcome.get("due") else _quarter(actual) > outcome["dueQuarter"]
            if late:
                label = "Completed after the deadline" if en else "Выполнено позже срока"
            else:
                label = "Completed on time" if en else "Выполнено в срок"
        parts.append(label + " · " + _day_text(actual, en))
    elif outcome.get("inProgress"):
        parts.insert(0, "In progress" if en else "В работе")
    if moved and outcome.get("dueReason"):
        parts.append(outcome["dueReason"])
    return " · ".join(parts)


def _in_progress(task: Row, as_of: str, plan_day: str) -> bool:
    # A planned start or a passed deadline on its own does not indicate activity.
    completed = task.get("completed")
    if task.get("kind") != "task" or (completed and completed <= as_of) or (not completed and task_is_inactive(task)):
        return False
    raw_status = (task.get("status") or "").strip() if isinstance(task.get("status"), str) else ""
    status_group = task.get("statusGroup") or (project_status_group(raw_status) if raw_status else None)
    if as_of == plan_day and bool(raw_status) and status_group == "active":
        return True
    reading = task.get("readiness") or {}
    return bool(reading.get("date") and reading["date"] <= as_of
                and not (reading.get("source") or {}).get("unavailable")
                and reading.get("value") is not None and 0 < Decimal(reading["value"]) < 100)


def _approved_move(task: Row, as_of: str) -> bool:
    return bool(task.get("kind") == "task" and not task.get("dueCorrection")
                and task.get("dueChangedOn") and task["dueChangedOn"] <= as_of
                and task.get("previousDue") and task.get("due") and task["previousDue"] != task["due"])


def _earlier_transfer(task: Row, changes: list[Row], as_of: str) -> Row | None:
    """A subsequent move must not erase the approved transfer from a previous quarter."""
    quarter = _quarter(as_of)
    if _quarter(task["previousDue"]) == quarter:
        return None
    expected = task["due"]
    for change in reversed(changes):
        day = change.get("changedOn")
        if not day:
            break
        if day > as_of:
            continue
        if change["after"] != expected or not change["before"] or change.get("correction"):
            break
        expected = change["before"]
        if expected != change["after"] and _quarter(expected) == quarter:
            return {"taskId": task["id"], "title": task["title"], "previousDue": expected,
                    "due": change["after"], "changedOn": day, "reason": change.get("reason")}
    return None


def task_schedule(task: Row, as_of: str, plan_day: str, en: bool, *, changes: list[Row] | None = None) -> Row:
    """Only agreed dates can form a transition. A forecast stays a separate field."""
    due = task["due"]
    moved = _approved_move(task, as_of)
    today = min(plan_day, as_of)
    active = _in_progress(task, today, plan_day)
    base = {"taskId": task["id"], "title": task["title"], "due": due}
    schedule: Row = {}
    if moved:
        schedule["move"] = _earlier_transfer(task, changes or [], as_of) or {
            **base, "previousDue": task["previousDue"], "changedOn": task["dueChangedOn"],
            "reason": task.get("dueReason"), **({"inProgress": True} if active else {}),
        }
    if active and due < today:
        forecast = task.get("forecast")
        if _quarter(today) != _quarter(as_of):
            # The current month's in-progress entry is outside the projected
            # quarter. Label the forecast explicitly in its own month.
            if isinstance(forecast, str) and storage.iso_date(forecast) and _quarter(forecast) == _quarter(as_of):
                schedule["planText"] = ongoing_text({**base, "forecast": forecast}, en)
        elif not moved or task["previousDue"][:7] != today[:7]:
            schedule["ongoing"] = {**base, "forecast": forecast if forecast and forecast >= today else None}
        return schedule
    if moved and task["previousDue"][:7] == due[:7]:
        return schedule  # The same month's moves already name the work and both dates.
    bits = [task["title"]]
    if active:
        bits.append("In progress" if en else "В работе")
    if moved or active:
        bits.append(("Due " if en else "Срок ") + _day_text(due, en))
    return {**schedule, "planText": " · ".join(bits)}


def attach_task_dates(cells: list[Row], tasks: list[Row], as_of: str) -> None:
    """Keep schedule changes separate from owner-edited text and completed work."""
    by_month = {cell["month"]: cell for cell in cells}
    for task in tasks:
        move = task.get("move")
        if move and move["previousDue"][:7] in by_month:
            by_month[move["previousDue"][:7]].setdefault("moves", []).append(move)
        if task.get("ongoing") and as_of[:7] in by_month:
            by_month[as_of[:7]].setdefault("ongoing", []).append(task["ongoing"])


def move_text(move: Row, en: bool) -> str:
    dates = _day_text(move["previousDue"], en) + " → " + _day_text(move["due"], en)
    active = ("In progress" if en else "В работе") if move.get("inProgress") else None
    return " · ".join(filter(None, (move["title"], active, dates, move.get("reason"))))


def ongoing_text(work: Row, en: bool) -> str:
    bits = [work["title"], ("Due " if en else "Срок ") + _day_text(work["due"], en)]
    if work.get("forecast"):
        bits.append(("Forecast " if en else "Прогноз ") + _day_text(work["forecast"], en))
    return " · ".join(bits)
