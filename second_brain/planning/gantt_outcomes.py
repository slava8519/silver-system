"""Plan-specific result settings and their projection at the close of a reporting day."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import re
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.entry_dates import validate_due
from ..okr.api import (
    KeyResults, commitment, effective_outcome, observation_reference, outcome_events,
    prepare_outcome, project_outcome, propose_month, protect_evidence_text, transfer_events,
)

Row = dict[str, Any]


def _day(as_of: str | date) -> str:
    value = validate_due(as_of.isoformat() if hasattr(as_of, "isoformat") else as_of)
    if not value:
        raise ValueError("Укажите дату отчёта.")
    return value


def _check_owner(service: KeyResults, plan_id: str, owner_key: str) -> None:
    if not isinstance(owner_key, str) or not owner_key.startswith(("objective/", "result/")):
        raise ValueError("Укажите строку цели или КР.")
    kind, _, identifier = owner_key.partition("/")
    goals = {goal["id"] for goal in service.iter_objectives({plan_id})}
    belongs = identifier in goals if kind == "objective" else any(
        record["id"] == identifier for _, _, record, _ in service.entries(goals)
    )
    if not belongs:
        raise ValueError("Цель или КР не принадлежат выбранному плану.")


def delivery_context(root: Path, plan_id: str, goals: list[Row]) -> Row:
    """Only one owning goal, plus separate historical movement receipts for departed results."""
    root = Path(root).expanduser().resolve()
    events = transfer_events(root, plan_id)
    rows: list[Row] = []
    records: dict[Path, Any] = {}
    composition: dict[str, Row] = {}
    for goal in goals:
        members = {r["id"] for r in goal["results"]}
        former = {e["resultId"] for e in events if e["objectiveId"] == goal["id"]}
        active = {r["id"] for r in goal["results"] if not r.get("exclusion")}
        composition[goal["id"]] = {"originalCount": len(members | former), "activeCount": len(active)}
    for event in events:
        row = {k: event[k] for k in ("sourcePlanId", "targetPlanId", "objectiveId", "targetObjectiveId",
                                     "resultId", "title", "from", "to", "changedOn", "reason", "customerDecision")}
        row["sources"] = [observation_reference(root, s, records=records) for s in event["sources"]]
        if any(s.get("unavailable") for s in row["sources"]):
            row.update(reason="", customerDecision=False, evidenceUnavailable=True)
        rows.append(protect_evidence_text(row))
    return {"transfers": rows, "composition": composition}


def set_outcome(
    root: Path, plan_id: str, owner_key: str, *, revision: str, mode: str, due: str | None = None,
    completed: object = state_store.UNSET, confirmed_on_time: bool = False, reason: str = "",
    due_quarter: str | None = None, actor: str = "manual", sources: list[Row] | None = None,
    start: object = state_store.UNSET, due_month: str | None = None, proposed_month: str | None = None,
    clear_proposal: object = False, clear_deadline: object = False, customer_decision: object = False,
    date_basis: Mapping[str, Any] | None = None,
) -> Row:
    """Replace one outcome. Older clients omit the KR start; only an explicit null clears it."""
    root = Path(root).expanduser().resolve()
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise ValueError("Укажите план.")
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("Укажите прочитанную версию плана.")
    with storage.write_lock(root):
        service = KeyResults(root)
        _, record = service.active_plan(plan_id)
        _check_owner(service, plan_id, owner_key)
        streams = outcome_events(root, plan_id)
        history = streams.get(owner_key, [])
        before = history[-1] if history else {}
        if start is state_store.UNSET:
            start = before.get("start")
        is_result = owner_key.startswith("result/")
        if not is_result and start is not None:
            raise ValueError("Плановое начало можно указать только для КР.")
        proposing = proposed_month is not None or clear_proposal
        if not all(type(flag) is bool for flag in (clear_proposal, clear_deadline, customer_decision)):
            raise ValueError("Укажите логическое значение действия.")
        if not is_result and (proposing or due_month is not None or customer_decision):
            raise ValueError("Выберите КР, чтобы изменить месяц сдачи.")
        if not isinstance(reason, str):
            raise ValueError("Укажите причину текстом.")
        reason = reason.strip()
        if clear_deadline and (due or due_quarter or due_month):
            raise ValueError("Выберите срок или его снятие.")
        preserve_completion = completed is state_store.UNSET
        if preserve_completion:
            completed = None
        if proposing:
            if (due or due_quarter or due_month or clear_deadline or customer_decision or date_basis is not None
                    or completed or confirmed_on_time or clear_proposal and proposed_month is not None):
                raise ValueError("Предложение не меняет согласованные даты.")
            if clear_proposal and not before.get("proposedMonth"):
                if not before:
                    raise ValueError("Нет предложения месяца.")
                return {"id": plan_id, "ownerKey": owner_key, "revision": record["revision"],
                        "changed": False, "outcome": project_outcome(root, history)}
            event = propose_month(root, before, month=proposed_month, reason=reason, actor=actor, mode=mode,
                                  sources=sources if sources is not None else [], day=date.today().isoformat())
        else:
            if before.get("dueMonth") and not (due or due_quarter or clear_deadline or due_month):
                due_month = before["dueMonth"]
            if due_month is not None and before and preserve_completion and not confirmed_on_time:
                completed = before.get("completed")
                confirmed_on_time = before.get("confirmedOnTime", False)
            if customer_decision and not (due or due_quarter or due_month or clear_deadline):
                raise ValueError("Для решения заказчика укажите новый срок или явно снимите прежний.")
            if due_month and not sources and actor == "manual" and not customer_decision:
                if due_month == before.get("proposedMonth"):
                    sources = before["proposalSources"]
                elif due_month == before.get("dueMonth") and before.get("actor") == "manual":
                    sources = before["sources"]
            if due_month and actor == "manual" and not reason:
                reason = "Месяц сдачи подтверждён владельцем."
            payload = {
                **({"start": start} if is_result else {}),
                "mode": mode, "due": due, "dueQuarter": due_quarter, "completed": completed,
                "confirmedOnTime": confirmed_on_time, "reason": reason.strip() if isinstance(reason, str) else reason,
                "actor": actor, "sources": sources if sources is not None else [], "changedOn": date.today().isoformat(),
                **({"dueMonth": due_month} if due_month is not None else {}),
                **({"customerApproved": True} if customer_decision else {}),
                **({"date_basis": date_basis} if date_basis is not None else {}),
            }
            if before.get("proposedMonth") and commitment(payload) == commitment(before) and not clear_deadline:
                payload.update({key: before[key] for key in ("proposedMonth", "proposalActor",
                                                             "proposalReason", "proposalSources")})
            event = prepare_outcome(root, payload, before)
        changed = any(event.get(key) != before.get(key) for key in event.keys() | before.keys() if key != "changedOn")
        if changed:
            if customer_decision and commitment(event) == commitment(before):
                raise ValueError("Для решения заказчика укажите новый срок или явно снимите прежний.")
            if record["revision"] != revision:
                raise storage.ConflictError("План изменился. Перечитайте результат перед сохранением.")
            history = [*history, event]
            _, saved = state_store.write_domain(root, "plan", plan_id, "outcomeHistory",
                                                {**streams, owner_key: history})
            revision = state_store.effective_revision(root, "plan", plan_id, record["md_revision"], state_bytes=saved)
        else:
            revision = record["revision"]
        return {"id": plan_id, "ownerKey": owner_key, "revision": revision, "changed": changed,
                "outcome": project_outcome(root, history)}


def outcome_at(outcome: Mapping[str, Any] | None, as_of: str | date) -> Row | None:
    """A later backdated completion must not change what was known at the cutoff."""
    if not outcome:
        return None
    day = _day(as_of)
    events = outcome.get("history", [outcome])
    known = [effective_outcome(row) for row in events if row.get("changedOn") and row["changedOn"] <= day
             and (not row.get("completed") or row["completed"] <= day)]
    return {**known[-1], "history": known} if known else None


def task_due_at(task: Mapping[str, Any], as_of: str | date, *, known_day: str | None = None) -> Row:
    """Roll back only a continuous sequence of recorded edits to the agreed due date."""
    day = _day(as_of)
    row = dict(task)
    changes = row.pop("dueChanges", [])
    for key in ("previousDue", "dueChangedOn", "dueReason", "dueCorrection"):
        row.pop(key, None)
    for change in reversed(changes):
        when = change.get("changedOn")
        if change["after"] != row.get("due") or not when:
            # Legacy changes have no edit date. Do not assign them to a past month.
            if day < (known_day or date.today().isoformat()):
                row.update(due=None, dueLine=None)
            break
        if when > day:
            row.update(due=change["before"], dueLine=None)
            continue
        if change["before"] and change["after"] and not change.get("correction"):
            row.update(previousDue=change["before"], dueChangedOn=when, dueReason=change.get("reason"))
        break
    return row
