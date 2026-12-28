"""Revision-bound, optional briefing text. Reading a plan never writes a narrative."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import re
from typing import Any, Mapping

from ..core import evidence, storage
from ..okr.api import observation_reference, protect_evidence_text, visible_snapshot
from ..people.visibility_api import require_shared_sources
from ..work.api import snapshot_digest

Row = dict[str, Any]
_FIELDS = ("summary", "escalation")
_PROOF = ("confirmed", "unresolved", "external")
_ISSUE = {"resultId", "blocked", "action", *_PROOF}


def _line(value: object, size: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > size or any(ord(c) < 32 for c in value):
        raise ValueError(f"Нужна одна короткая строка до {size} символов.")
    return value.strip()


def validate_fragments(entries: object) -> None:
    if not isinstance(entries, list):
        raise ValueError("Повреждена история доклада.")
    for row in entries:
        if (not isinstance(row, dict) or not storage.iso_date(row["asOf"]) or row["field"] not in _FIELDS
                or row["actor"] not in ("manual", "ai") or not isinstance(row["objectiveId"], str)
                or row["status"] not in ("hidden", "empty", "current")
                or not re.fullmatch("[0-9a-f]{64}", row["basis"]) or not isinstance(row["sources"], list)
                or row["actor"] == "ai" and not row["sources"]
                or row["status"] == "current" and row["field"] == "escalation"
                and (not row["sources"] or not row.get("resultId") or not all(row.get(k) is True for k in _PROOF))):
            raise ValueError("Проверьте записи доклада по цели.")
        if row["status"] == "current":
            _line(row["text"], 240)
        for ref in row["sources"]:
            evidence.linked_source(ref, allow_originals=True)


def _basis(goal: Row, field: str, result_id: str | None) -> str:
    # Ignore revision changes caused by editing the briefing itself. A shifted deadline,
    # even with the same KR and proof, requires reassessment of the problem.
    results = [r for r in goal["results"] if not result_id or r["id"] == result_id]
    facts = []
    for r in results:
        outcome = r.get("outcome") or {}
        terms = {k: outcome.get(k) for k in ("due", "dueMonth", "dueQuarter", "completed",
                                             "confirmedOnTime", "dueChangedOn")}
        facts.append((r["id"], r["title"], terms, r.get("workReadiness"),
                      (r["briefBasis"], r["deliveryMonth"]) if field == "summary" else None))
    return snapshot_digest([goal["id"], goal["title"], goal.get("composition"), facts])


def _eligible(entries: list[Row], data: Row, goal: Row, field: str) -> list[Row]:
    return [e for e in entries if e["objectiveId"] == goal["id"] and e["field"] == field
            and e["asOf"][:7] in data["months"]]


def _visible(root: Path, entry: Row, goal: Row, cache: dict[Path, Any], frozen: bool) -> Row:
    refs = entry["sources"] if frozen else [
        dict(observation_reference(root, ref, records=cache)) for ref in entry["sources"]]
    stale = (entry["status"] != "hidden" and entry["basis"] != _basis(
        goal, entry["field"], entry.get("resultId")))
    unavailable = any(ref.get("unavailable") for ref in refs)
    if unavailable:
        refs = [{k: ref[k] for k in ("id", "line", "path", "ref", "unavailable") if k in ref} for ref in refs]
    return {"text": None if stale or unavailable else entry["text"], "manual": entry["actor"] == "manual",
            "status": "stale" if unavailable or stale else entry["status"], "sources": refs,
            **({k: entry[k] for k in ("blocked", "action") if k in entry} if not stale and not unavailable else {}),
            **{k: entry[k] for k in ("asOf", "changedAt", "resultId", "actor") if k in entry}}


def apply_fragments(root: Path, data: Row, entries: list[Row], *, frozen: bool) -> None:
    cache: dict[Path, Any] = {}
    for goal in data["objectives"]:
        for field in _FIELDS:
            active = [e for e in _eligible(entries, data, goal, field) if e["asOf"] <= data["asOf"]]
            active.sort(key=lambda e: e["asOf"])
            if not active:
                goal[field] = {"text": None, "status": "unchecked", "manual": False, "sources": []}
                continue
            current = _visible(root, active[-1], goal, cache, frozen)
            current["historyTotal"] = len(active)
            goal[field] = current


def _problem(change: Row, goal: Row, refs: list[Row]) -> tuple[str, str]:
    result = next((r for r in goal["results"] if r["id"] == change.get("resultId")), None)
    if not result or not refs or not all(change.get(k) is True for k in _PROOF):
        raise ValueError("Подтвердите нерешённую внешнюю проблему, укажите КР и источники.")
    outcome = result.get("outcome") or {}
    due = outcome.get("due") or outcome.get("dueMonth") or outcome.get("dueQuarter")
    if not due or outcome.get("completed") or outcome.get("confirmedOnTime") or outcome.get("evidenceUnavailable"):
        raise ValueError("Нужен действующий срок ещё не сданного КР.")
    blocked, action = _line(change.get("blocked"), 105), _line(change.get("action"), 105)
    return f"{blocked} / {due} / {action}", result["id"]


def prepare_fragments(root: Path, data: Row, entries: list[Row], changes: list[Row], actor: str) -> list[Row]:
    if (actor not in ("ai", "manual") or not isinstance(changes, list) or not changes
            or data.get("formatVersion") != 2):
        raise ValueError("Передайте изменения текста по целям текущего отчёта.")
    goals = {goal["id"]: goal for goal in data["objectives"]}
    seen = set()
    changed = []
    for change in changes:
        if not isinstance(change, dict) or not isinstance(change.get("objectiveId"), str):
            raise ValueError("Укажите цель доклада.")
        field = change.get("field")
        goal = goals.get(change["objectiveId"])
        if not goal or field not in _FIELDS or (goal["id"], field) in seen:
            raise ValueError("Укажите каждый фрагмент существующей цели один раз.")
        seen.add((goal["id"], field))
        earlier = _eligible(entries, data, goal, field)
        if actor == "ai" and any(item["actor"] == "manual" for item in earlier):
            raise storage.ConflictError("Сохраните решение владельца по этому фрагменту.")
        issue = field == "escalation" and "blocked" in change
        allowed = {"objectiveId", "field", "sources"} | (_ISSUE if issue else {"text"})
        if change.keys() - allowed or not issue and "text" not in change:
            raise ValueError("Проверьте поля фрагмента.")
        refs = [dict(ref) for ref in evidence.verify_sources(root, change.get("sources", []), allow_originals=True)]
        if actor == "ai" and not refs:
            raise ValueError("Укажите проверяемые основания доклада.")
        if actor == "manual" and "sources" not in change and change.get("text") and field == "summary":
            refs = [dict(r) for r in goal[field]["sources"] if not r.get("unavailable")]
        require_shared_sources(root, refs)
        status, result_id = "current", None
        if issue:
            text, result_id = _problem(change, goal, refs)
        elif change["text"] is None and actor == "manual":
            status, text = "hidden", None
        elif field == "escalation":
            if change["text"] != "" or not refs:
                raise ValueError("Укажите условия проблемы или пустую проверенную выборку с основаниями.")
            status, text = "empty", None
        else:
            text = _line(change["text"], 200)
        row = {"objectiveId": goal["id"], "field": field, "text": text, "status": status, "sources": refs,
               "asOf": data["asOf"], "actor": actor, "basis": _basis(goal, field, result_id)}
        if result_id:
            row.update(resultId=result_id, confirmed=True, unresolved=True, external=True,
                       blocked=change["blocked"].strip(), action=change["action"].strip())
        if earlier and all(earlier[-1].get(k) == v for k, v in row.items()):
            continue
        changed.append({**row, "changedAt": datetime.now(timezone.utc).isoformat()})
    return changed


def freeze_fragments(root: Path, entries: list[Row]) -> list[Row]:
    cache: dict[Path, Any] = {}
    return [{**e, "sources": [observation_reference(root, ref, records=cache) for ref in e["sources"]]}
            for e in entries]


def _is_restricted(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    src = entry.get("source")
    if isinstance(src, Mapping) and src.get("unavailable"):
        return True
    sources = entry.get("sources")
    if isinstance(sources, list) and any(isinstance(s, Mapping) and s.get("unavailable") for s in sources):
        return True
    return bool(entry.get("unavailable"))


def _redact_metric(metric: Row) -> None:
    if _is_restricted(metric.get("baseline")):
        metric["baseline"] = None
    if _is_restricted(metric.get("resolution")):
        metric.pop("acceptedOn", None)
    metric["history"] = [h for h in metric.get("history", []) if not _is_restricted(h)]
    if any(_is_restricted(h) for h in metric.get("confirmation", [])):
        metric.update(confirmation=[], confirmedMet=None, confirmedWindow=None)
    for window in (metric, metric.get("previous") or {}):
        reading = window.get("measurement") or {}
        if _is_restricted(reading):
            protect_evidence_text(reading)
            window.update(measurement=None, status="unavailable", met=None, confirmedMet=None)
    for point in metric.get("trend") or ():
        if isinstance(point, dict) and _is_restricted(point):
            protect_evidence_text(point)
            point["unavailable"] = True
            point["value"] = None
            point["met"] = None
            if "displayNote" in point and point["displayNote"] is not None:
                point["displayNote"] = ""


def _redact_month_series(row: Row) -> None:
    for month_entry in row.get("monthSeries") or ():
        if not isinstance(month_entry, dict):
            continue
        month = str(month_entry.get("month") or "")
        unavail = False
        for crit in month_entry.get("criteria") or ():
            if not isinstance(crit, dict):
                continue
            weight = crit.get("weight")
            pos_weight = weight is None or Decimal(str(weight)) > 0
            res = crit.get("resolution")
            if (
                isinstance(res, Mapping)
                and (res.get("status") != "accepted_by_stakeholder" or str(res.get("date") or "")[:7] == month)
                and _is_restricted(res)
            ):
                crit["acceptedOn"] = None
                crit.update(state="unavailable", met=None, score=None)
                if pos_weight:
                    unavail = True
            reading = crit.get("measurement") or {}
            if _is_restricted(reading):
                if isinstance(reading, dict):
                    protect_evidence_text(reading)
                crit.update(measurement=None, state="unavailable", met=None, score=None)
                if pos_weight:
                    unavail = True
        if unavail:
            month_entry.update(state="unavailable", monthScore=None, needsReview=True)


def visible_edition(root: Path, data: Row) -> Row:
    """Preserve sealed bytes. Only filter what may be shown under current permissions."""
    safe: Row = visible_snapshot(root, data)
    if safe.get("formatVersion") == 2:
        for goal in safe["objectives"]:
            for key in _FIELDS:
                part = goal[key]
                if any(ref.get("unavailable") for ref in part["sources"]):
                    part.update(text=None, status="stale")
                    part.pop("blocked", None)
                    part.pop("action", None)
            for metric in goal.get("metrics") or ():
                _redact_metric(metric)
            for row in goal["results"]:
                raw_outcome = row.get("outcome")
                outcome = dict(raw_outcome) if isinstance(raw_outcome, Mapping) else {}
                if any(ref.get("unavailable") for ref in outcome.get("proposalSources", ())):
                    outcome.update(proposalReason="", proposalUnavailable=True)
                    if row["deliveryStatus"] == "proposed":
                        if row.get("deliveryMonth") in safe.get("months", ()):
                            outcome["proposalInQuarter"] = True
                        row.update(deliveryMonth=None, deliveryStatus="unknown")
                    row["outcome"] = outcome
                for metric in row["metrics"]:
                    _redact_metric(metric)
                for metric in row.get("quarterMetrics") or ():
                    _redact_metric(metric)
                _redact_month_series(row)
    return safe
