"""Revision-bound, optional briefing text. Reading a plan never writes a narrative."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any

from ..core import evidence, storage
from ..okr.api import observation_reference, visible_snapshot
from ..people.visibility_api import require_shared_sources
from .cycle_snapshots import snapshot_digest

Row = dict[str, Any]
_FIELDS = ("summary", "escalation")
_PROOF = ("confirmed", "unresolved", "external")
_ISSUE = {"resultId", "blocked", "action", *_PROOF}
_PLACEHOLDER = re.compile(
    r"^(?:риски?|гипотеза|нет замера|проблем нет|эскалация не зафиксирована|что нужно для замера|"
    r"risks?|hypothesis|no measurement|no problems|no escalation)\b", re.I)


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
    if _PLACEHOLDER.match(blocked) or _PLACEHOLDER.match(action):
        raise ValueError("Укажите фактическую блокировку и нужное внешнее решение.")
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
            if actor == "ai" and _PLACEHOLDER.match(text):
                raise ValueError("Укажите итог цели без служебной подсказки.")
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
            for row in goal["results"]:
                outcome = row.get("outcome") or {}
                if any(ref.get("unavailable") for ref in outcome.get("proposalSources", ())):
                    outcome.update(proposalReason="", proposalUnavailable=True)
                    if row["deliveryStatus"] == "proposed":
                        row.update(deliveryMonth=None, deliveryStatus="unknown")
                for metric in row["metrics"]:
                    def restricted(reading: Row) -> bool:
                        return bool((reading.get("source") or {}).get("unavailable"))
                    if restricted(metric.get("baseline") or {}):
                        metric["baseline"] = None
                    if restricted(metric.get("resolution") or {}):
                        metric.pop("acceptedOn", None)
                    metric["history"] = [h for h in metric.get("history", []) if not restricted(h)]
                    if any(restricted(h) for h in metric.get("confirmation", [])):
                        metric.update(confirmation=[], confirmedMet=None, confirmedWindow=None)
                    for window in (metric, metric.get("previous") or {}):
                        reading = window.get("measurement") or {}
                        if (reading.get("source") or {}).get("unavailable"):
                            window.update(measurement=None, status="unavailable", met=None, confirmedMet=None)
    return safe
