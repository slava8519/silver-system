"""The explicit reporting choice for a goal or KR belongs to its plan.

Events are full replacements. Displaying a deadline does not edit or remove
the underlying criteria, their history, or any of their calendar links.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping

from ..core import evidence, state_store, storage
from ..core.entry_dates import validate_due
from ..people.visibility_api import require_shared_sources
from .okr_core import observation_reference, protect_evidence_text

Row = dict[str, Any]
_FIELDS = {"mode", "due", "dueQuarter", "completed", "confirmedOnTime", "reason", "changedOn", "actor", "sources"}


def _quarter(day: str) -> str:
    return day[:4] + "-Q" + str((int(day[5:7]) - 1) // 3 + 1)


_PROPOSAL = {"proposedMonth", "proposalActor", "proposalReason", "proposalSources"}
_MONTH = re.compile(r"(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])")


def commitment(event: Mapping[str, Any]) -> str | None:
    """Return a stored precision, without filling an unknown day or month."""
    return event.get("due") or event.get("dueMonth") or event.get("dueQuarter")


def _validate_extensions(event: Row) -> None:
    month = event.get("dueMonth")
    for value in (month, event.get("proposedMonth")):
        if value is not None:
            if not isinstance(value, str) or not _MONTH.fullmatch(value):
                raise ValueError("Укажите месяц в формате ГГГГ-ММ.")
            if event.get("start") and event["start"][:7] > value:
                raise ValueError("Плановое начало КР позже месяца сдачи.")
    if month and (event["due"] or event["dueQuarter"]):
        raise ValueError("Укажите один срок с точностью до дня, месяца или квартала.")
    if event.get("proposedMonth") and event["dueQuarter"] and _quarter(event["proposedMonth"]) != event["dueQuarter"]:
        raise ValueError("Предложите месяц внутри согласованного квартала или сначала подтвердите перенос.")
    if event.keys() & _PROPOSAL:
        if (not _PROPOSAL <= event.keys() or event["proposalActor"] not in ("manual", "ai")
                or not isinstance(event["proposalReason"], str) or not event["proposalReason"].strip()
                or len(event["proposalReason"]) > 600 or any(ord(c) < 32 for c in event["proposalReason"])
                or not isinstance(event["proposalSources"], list) or not 1 <= len(event["proposalSources"]) <= 8
                or not event["proposedMonth"]):
            raise ValueError("Для предложения месяца укажите обоснование и источники.")
    if "proposalOnly" in event and (event["proposalOnly"] is not True or commitment(event) or event.get("start")
                                     or event.get("completed") or event.get("confirmedOnTime")):
        raise ValueError("Проверьте состояние предложения месяца.")
    if "customerApproved" in event and (event["customerApproved"] is not True or not event["sources"]
                                          or not event["reason"].strip()):
        raise ValueError("Для решения заказчика требуется основание и источник.")
    if "customerDecision" in event and (
        type(event["customerDecision"]) is not bool
        or (event["customerDecision"] and (not event["sources"] or not event["reason"].strip()))
    ):
        raise ValueError("Для решения заказчика требуется основание и источник.")
    if "ownerConfirmed" in event and type(event["ownerConfirmed"]) is not bool:
        raise ValueError("Укажите явное подтверждение владельца.")


def _validate(event: Row, before: Row, *, is_result: bool = True) -> None:
    allowed_modes = ("deadline", "monthly_metric", "quarterly_metric", "metric") if is_result else ("deadline", "metric")
    if event["mode"] not in allowed_modes or event["actor"] not in ("manual", "ai"):
        raise ValueError("Укажите вид результата и автора (manual или ai).")
    day = validate_due(event["changedOn"])
    if not day or day < before.get("changedOn", ""):
        raise ValueError("Проверьте последовательность дат решений по результату.")
    due = validate_due(event["due"])
    quarter = event["dueQuarter"]
    if quarter is not None:
        if due or not isinstance(quarter, str) or not re.fullmatch(r"(?!0000)[0-9]{4}-Q[1-4]", quarter):
            raise ValueError("Укажите либо дату срока, либо квартал в формате 2027-Q1.")
    start = validate_due(event.get("start"))
    if start and ((due and start > due) or (quarter and _quarter(start) > quarter)):
        raise ValueError("Плановое начало КР позже согласованного срока.")
    completed = validate_due(event["completed"])
    if completed and completed > day:
        raise ValueError("Факт завершения нельзя датировать будущим днём.")
    confirmed = event["confirmedOnTime"]
    if type(confirmed) is not bool or (confirmed and completed):
        raise ValueError("Укажите дату завершения или отметку о выполнении в срок без точной даты.")
    if event["mode"] in ("monthly_metric", "quarterly_metric", "metric") and (completed or confirmed):
        raise ValueError("Для метрики укажите замер в критериях КР.")
    if event["mode"] in ("monthly_metric", "quarterly_metric") and (
        due or event.get("dueMonth") or event.get("proposedMonth")
    ):
        raise ValueError("Для ежемесячной или квартальной метрики срок сдачи (due, dueMonth, proposedMonth) запрещён.")
    reason = event["reason"]
    if not isinstance(reason, str) or len(reason) > 600 or any(ord(c) < 32 for c in reason) or len(reason.splitlines()) > 1:
        raise ValueError("Опишите основание одной строкой до 600 символов.")
    _validate_extensions(event)
    previous = commitment(before)
    if (before.get("mode", "deadline") == "deadline"
            and event["mode"] in ("monthly_metric", "quarterly_metric")
            and (previous or before.get("proposedMonth"))
            and (commitment(event) or not reason.strip())):
        raise ValueError("Для перехода с проектного срока на метрику явно снимите срок и укажите причину.")
    if previous and previous != commitment(event) and not reason.strip():
        raise ValueError("Укажите причину изменения согласованного срока.")
    sources = event["sources"]
    if not isinstance(sources, list) or len(sources) > 8:
        raise ValueError("Укажите до восьми ссылок на строки источников.")
    if "recordedBy" in event:
        # A proposal records its own editor, including a withdrawal, without
        # changing the author or effective value of an existing commitment.
        if event["recordedBy"] not in ("manual", "ai"):
            raise ValueError("Проверьте автора и вид результата.")
        if event["recordedBy"] == "ai" and (before.get("proposalActor") == "manual" or
                before.get("recordedBy") == "manual" and not before.get("proposedMonth")):
            raise storage.ConflictError("Ручное предложение может изменить только владелец.")
        if not event.get("proposalOnly") and (not before or any(
                event.get(k) != before.get(k) for k in _FIELDS - {"changedOn"} | {"dueMonth", "start"})):
            raise ValueError("Предложение не меняет согласованные даты.")
        return
    if event.get("ownerConfirmed") and not reason.strip():
        raise ValueError("Укажите причину решения с подтверждением владельца.")
    if event["actor"] == "ai":
        if (before.get("actor") == "manual" or
                before.get("proposalActor") == "manual" and before.get("proposedMonth") != event.get("proposedMonth")):
            raise storage.ConflictError("Решение владельца можно изменить только вручную.")
        if before.get("ownerConfirmed") is True and not event.get("ownerConfirmed"):
            raise storage.ConflictError("Решение с подтверждением владельца можно изменить только с подтверждением владельца.")
        if not event.get("ownerConfirmed"):
            if not sources and (start or before.get("start") or commitment(event) or completed or confirmed or previous
                                or before.get("completed") or before.get("confirmedOnTime")):
                raise ValueError("Для изменения дат результата укажите подтверждающие источники.")
            if not (sources or reason.strip()):
                raise ValueError("Укажите основание выбора вида результата.")


def decision_sources(
    root: Path, sources: list[Row], *, customer: bool, actor: str, transfer: bool = False,
    target: str | None = None,
) -> list[Row]:
    """Validate citation links and shared visibility for a plan outcome or transfer decision."""
    del customer, transfer
    if not isinstance(sources, list) or not 1 <= len(sources) <= 8 or not all(isinstance(s, dict) for s in sources):
        raise ValueError("Укажите от одного до восьми источников.")
    if actor not in ("ai", "manual") or (target is not None and not isinstance(target, str)):
        raise ValueError("Проверьте автора и новый срок.")
    checked = evidence.verify_sources(root, sources, allow_originals=True)
    require_shared_sources(root, checked)
    return [{key: value for key, value in ref.items() if key != "href"} for ref in checked]


def propose_month(
    root: Path, before: Row, *, month: str | None, reason: str, actor: str, mode: str,
    sources: list[Row], day: str,
) -> Row:
    """A proposal can coexist with a manual commitment without taking ownership of it."""
    if actor not in ("ai", "manual") or mode not in ("metric", "deadline"):
        raise ValueError("Проверьте автора и вид результата.")
    if before and before["mode"] != mode:
        raise ValueError("Предложение не меняет тип результата.")
    event = {key: value for key, value in before.items() if key not in _PROPOSAL | {"customerApproved", "customerDecision"}}
    if not before:
        event = {"start": None, "mode": mode, "due": None, "dueQuarter": None, "completed": None,
                 "confirmedOnTime": False, "reason": reason, "actor": actor, "sources": [], "proposalOnly": True}
    event.update(changedOn=day, recordedBy=actor)
    if month is not None:
        refs = decision_sources(root, sources, customer=False, actor=actor)
        event.update(proposedMonth=month, proposalReason=reason, proposalActor=actor, proposalSources=refs)
        if event.get("proposalOnly"):
            event.update(actor=actor, sources=refs, reason=reason)
    _validate(event, before)
    return event


def prepare_outcome(
    root: Path, event: Row, before: Row, *, date_basis: Mapping[str, Any] | None = None,
) -> Row:
    """Check all submitted references, keeping only persistent citation data."""
    _validate(event, before, is_result=("start" in event))
    checked = evidence.verify_sources(root, event["sources"], allow_originals=True)
    require_shared_sources(root, checked)
    refs = [{key: value for key, value in ref.items() if key != "href"} for ref in checked]
    basis = date_basis if date_basis is not None else event.get("date_basis")
    if basis is not None:
        if not isinstance(basis, Mapping):
            raise ValueError("Проверьте состав основания даты события.")
        day = event.get("due") or event.get("completed") or event.get("start")
        if not day:
            raise ValueError("Укажите подтверждённую дату вместе с основанием.")
        evidence.require_event_date(day, refs, dict(basis), root=root)
    if event.get("customerApproved") or event.get("customerDecision"):
        decision_sources(root, event["sources"], customer=True, actor=event["actor"], target=commitment(event))
    out = {key: value for key, value in event.items() if key != "date_basis"}
    out["sources"] = refs
    if basis is not None:
        out["dateEvidence"] = dict(basis)
    return out


def transfer_events(root: Path, plan_id: str) -> list[Row]:
    present, values = state_store.get_domain(root, "plan", plan_id, "resultTransfers")
    if not present:
        return []
    fields = {"sourcePlanId", "targetPlanId", "objectiveId", "targetObjectiveId", "resultId", "reason",
              "sources", "title", "from", "to", "changedOn", "customerDecision", "token", "request"}
    if (not isinstance(values, list) or not all(isinstance(e, dict) and fields <= e.keys()
            and plan_id in (e["sourcePlanId"], e["targetPlanId"]) and isinstance(e["sources"], list)
            and all(isinstance(r, dict) for r in e["sources"]) for e in values)):
        raise storage.ConflictError("Проверьте историю переносов КР.")
    return values


def outcome_events(root: Path, plan_id: str) -> dict[str, list[Row]]:
    """Validate all stored streams before returning or extending any one of them."""
    present, raw = state_store.get_domain(root, "plan", plan_id, "outcomeHistory")
    if not present:
        return {}
    try:
        if not isinstance(raw, dict):
            raise ValueError
        for key, entries in raw.items():
            kind, _, identifier = key.partition("/")
            if kind not in ("objective", "result") or not identifier.strip() or not isinstance(entries, list) or not entries:
                raise ValueError
            # Legacy records have no start. No other keys are optional.
            shapes = (_FIELDS, _FIELDS | {"start"}) if kind == "result" else (_FIELDS,)
            before: Row = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    raise ValueError
                extras = (
                    _PROPOSAL
                    | {"dueMonth", "proposalOnly", "customerApproved", "customerDecision", "ownerConfirmed", "dateEvidence", "recordedBy"}
                    if kind == "result"
                    else {"customerDecision", "ownerConfirmed", "dateEvidence"}
                )
                if set(entry) - extras not in shapes:
                    raise ValueError
                _validate(entry, before, is_result=(kind == "result"))
                for source in entry["sources"] + entry.get("proposalSources", []):
                    if not isinstance(source, dict):
                        raise ValueError
                    evidence.linked_source(source, allow_originals=True)
                before = entry
    except (ValueError, KeyError, TypeError, storage.ConflictError) as exc:
        raise storage.ConflictError("Проверьте историю результатов в состоянии плана.") from exc
    return raw


def _refinement(previous: Row, event: Row) -> bool:
    # Setting an exact day inside the promised quarter clarifies the same
    # delivery window. Preserve any earlier transfer into that quarter.
    day = event["due"] or event.get("dueMonth")
    if previous.get("dueMonth") and event["due"]:
        return bool(previous["dueMonth"] == event["due"][:7])
    if not previous.get("dueQuarter") or not day:
        return False
    return bool(previous["dueQuarter"] == _quarter(day))


def effective_outcome(event: Mapping[str, Any]) -> Row:
    """Keep recorded decisions in history, withholding unverified AI claims from live totals."""
    if any(s.get("unavailable") for s in event.get("proposalSources", [])):
        event = {**event, "proposedMonth": None, "proposalReason": "", "proposalUnavailable": True}
    if event.get("actor") == "ai" and any(s.get("unavailable") for s in event.get("sources", ())):
        return {**event, **({"start": None} if "start" in event else {}),
                "due": None, "dueQuarter": None, "dueMonth": None, "completed": None, "confirmedOnTime": False,
                "previousDue": None, "previousQuarter": None, "dueChangedOn": None, "dueReason": None,
                "reason": "", "evidenceUnavailable": True}
    return dict(event)


def project_outcome(root: Path, entries: list[Row]) -> Row:
    """Retain the latest change of commitment even after completion is recorded."""
    records: dict[Path, Any] = {}
    history: list[Row] = []
    previous: Row = {}
    shift: Row = {"previousDue": None, "previousQuarter": None, "dueChangedOn": None, "dueReason": None}
    decision: Row | None = None
    for event in entries:
        changed = commitment(previous) != commitment(event)
        if changed and not _refinement(previous, event):
            moved = bool(commitment(previous))
            shift = {"previousDue": previous.get("due"), "previousQuarter": previous.get("dueQuarter"),
                     "dueChangedOn": event["changedOn"] if moved else None, "dueReason": event["reason"] if moved else None}
            if previous.get("dueMonth"):
                shift["previousMonth"] = previous.get("dueMonth")
            decision = None
        refs = [observation_reference(root, s, records=records) for s in event["sources"]]
        visible = protect_evidence_text({**event, **shift, "sources": refs})
        if event.get("customerApproved") or event.get("customerDecision"):
            decision = {"from": commitment(previous), "to": commitment(event), "reason": visible["reason"],
                        "sources": refs, "changedOn": event["changedOn"]}
        if decision and not any(s.get("unavailable") for s in decision["sources"]):
            visible["customerDecision"] = decision
        if event.get("proposedMonth"):
            proposed = [observation_reference(root, s, records=records) for s in event["proposalSources"]]
            visible.update(proposalSources=proposed)
            if any(s.get("unavailable") for s in proposed):
                visible.update(proposalReason="", proposedMonth=None, proposalUnavailable=True)
        history.append(visible)
        shift["dueReason"] = history[-1]["dueReason"]
        previous = effective_outcome(history[-1])
        if previous.get("evidenceUnavailable"):
            shift = {key: None for key in shift}
    return {**previous, "history": history}
