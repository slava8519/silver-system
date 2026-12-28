"""Plan-specific result settings and their projection at the close of a reporting day."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.entry_dates import validate_due
from ..okr.api import (
    KeyResults, commitment, effective_outcome, observation_reference, outcome_events,
    prepare_outcome, project_outcome, propose_month, protect_evidence_text, transfer_events,
)
from ..work.api import closed_metadata
from .planning import Planning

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
    planning = Planning(root)
    try:
        plan_path, _, plan_record, _ = planning.find("plan", plan_id)
        plan_status = planning.plan_summary(plan_path, plan_record, closed_metadata(plan_record)).get("status", "active")
    except FileNotFoundError:
        plan_status = "active"
    present, baseline = state_store.get_domain(root, "plan", plan_id, "baselineComposition")
    baseline_objectives = (
        baseline.get("objectives")
        if present and isinstance(baseline, Mapping) and isinstance(baseline.get("objectives"), Mapping)
        else None
    )
    for goal in goals:
        active = {r["id"] for r in goal["results"] if not r.get("exclusion")}
        if plan_status == "draft":
            composition[goal["id"]] = {
                "originalCount": len(active),
                "activeCount": len(active),
                "addedCount": 0,
                "removedCount": 0,
            }
        elif baseline_objectives is not None:
            obj_id = goal["id"]
            if obj_id in baseline_objectives:
                base = {str(kr_id) for kr_id in (baseline_objectives[obj_id] or ())}
                composition[obj_id] = {
                    "originalCount": len(base),
                    "activeCount": len(active),
                    "addedCount": len(active - base),
                    "removedCount": len(base - active),
                }
            else:
                composition[obj_id] = {
                    "originalCount": 0,
                    "activeCount": len(active),
                    "addedCount": len(active),
                    "removedCount": 0,
                }
        else:
            members = {r["id"] for r in goal["results"]}
            former = {e["resultId"] for e in events if e["objectiveId"] == goal["id"]}
            composition[goal["id"]] = {"originalCount": len(members | former), "activeCount": len(active)}
    for event in events:
        row = {k: event[k] for k in ("sourcePlanId", "targetPlanId", "objectiveId", "targetObjectiveId",
                                     "resultId", "title", "from", "to", "changedOn", "reason", "customerDecision")}
        row["sources"] = [observation_reference(root, s, records=records) for s in event["sources"]]
        if any(s.get("unavailable") for s in row["sources"]):
            row.update(reason="", customerDecision=False, evidenceUnavailable=True)
        rows.append(protect_evidence_text(row))
    return {"transfers": rows, "composition": composition}


def _tx_entry(
    root: Path,
    path: Path,
    before: bytes | None,
    after: bytes | None,
    *,
    record_kind: str,
    record_id: str,
) -> Row:
    return {
        "rel_path": path.relative_to(root).as_posix(),
        "record_kind": record_kind,
        "record_id": record_id,
        "action": "create" if before is None else ("delete" if after is None else "update"),
        "before_bytes": before,
        "after_bytes": after,
        "paired_path": None,
    }


def _tx_guards(entries: list[Row]) -> list[Row]:
    guards: list[Row] = []
    for entry in entries:
        after_bytes = entry["after_bytes"]
        if after_bytes is None:
            guards.append({
                "guard_type": "file_absent", "target_kind": entry["record_kind"],
                "target_id": entry["record_id"], "rel_path": entry["rel_path"], "expected": {"absent": True},
            })
        else:
            guards.append({
                "guard_type": "file_sha256", "target_kind": entry["record_kind"],
                "target_id": entry["record_id"], "rel_path": entry["rel_path"],
                "expected": {"sha256": hashlib.sha256(after_bytes).hexdigest(), "byteLen": len(after_bytes)},
            })
    return guards


def _outcome_fingerprint(
    plan_id: str, owner_key: str, mode: str, *, due: str | None, due_month: str | None,
    due_quarter: str | None, proposed_month: str | None, clear_proposal: bool,
    clear_deadline: bool, customer_decision: bool, owner_confirmed: bool, actor: str, reason: str,
) -> str:
    return hashlib.sha256(json.dumps({
        "command": "gantt.outcome", "planId": plan_id, "ownerKey": owner_key, "mode": mode,
        "due": due, "dueMonth": due_month, "dueQuarter": due_quarter, "proposedMonth": proposed_month,
        "clearProposal": clear_proposal, "clearDeadline": clear_deadline,
        "customerDecision": customer_decision, "ownerConfirmed": owner_confirmed,
        "actor": actor, "reason": reason,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _build_outcome_event(
    root: Path, owner_key: str, before: Row, *, mode: str, due: str | None,
    completed: object, confirmed_on_time: bool, reason: str, due_quarter: str | None,
    actor: str, sources: list[Row] | None, start: object, due_month: str | None,
    proposed_month: str | None, clear_proposal: bool, clear_deadline: bool,
    customer_decision: bool, owner_confirmed: bool, date_basis: Mapping[str, Any] | None,
) -> Row | None:
    is_result = owner_key.startswith("result/")
    if start is state_store.UNSET:
        start = before.get("start")
    if not is_result and start is not None:
        raise ValueError("Плановое начало можно указать только для КР.")
    proposing = proposed_month is not None or clear_proposal
    if not is_result and (proposing or due_month is not None or customer_decision):
        raise ValueError("Выберите КР, чтобы изменить месяц сдачи.")
    if clear_deadline and (due or due_quarter or due_month):
        raise ValueError("Выберите срок или его снятие.")
    if (before.get("mode", "deadline") == "deadline"
            and mode in ("monthly_metric", "quarterly_metric")
            and (before.get("due") or before.get("dueMonth") or before.get("dueQuarter") or before.get("proposedMonth"))
            and (not clear_deadline or not reason)):
        raise ValueError("Для перехода с проектного срока на метрику передайте clear_deadline=True и непустое основание reason.")
    preserve_completion = completed is state_store.UNSET
    if preserve_completion:
        completed = None
    if proposing:
        if (due or due_quarter or due_month or clear_deadline or customer_decision or owner_confirmed or date_basis is not None
                or completed or confirmed_on_time or clear_proposal and proposed_month is not None):
            raise ValueError("Предложение не меняет согласованные даты.")
        if clear_proposal and not before.get("proposedMonth"):
            if not before:
                raise ValueError("Нет предложения месяца.")
            return None
        return propose_month(root, before, month=proposed_month, reason=reason, actor=actor, mode=mode,
                             sources=sources if sources is not None else [], day=date.today().isoformat())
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
        "confirmedOnTime": confirmed_on_time, "reason": reason,
        "actor": actor, "sources": sources if sources is not None else [], "changedOn": date.today().isoformat(),
        **({"dueMonth": due_month} if due_month is not None else {}),
        **({"customerApproved": True} if customer_decision else {}),
        **({"ownerConfirmed": True} if owner_confirmed else {}),
        **({"date_basis": date_basis} if date_basis is not None else {}),
    }
    if before.get("proposedMonth") and commitment(payload) == commitment(before) and not clear_deadline:
        payload.update({key: before[key] for key in ("proposedMonth", "proposalActor",
                                                     "proposalReason", "proposalSources")})
    return prepare_outcome(root, payload, before)


def prepare_set_outcome(
    root: Path | str, plan_id: str, owner_key: str, *, revision: str, mode: str, due: str | None = None,
    completed: object = state_store.UNSET, confirmed_on_time: bool = False, reason: str = "",
    due_quarter: str | None = None, actor: str = "manual", sources: list[Row] | None = None,
    start: object = state_store.UNSET, due_month: str | None = None, proposed_month: str | None = None,
    clear_proposal: object = False, clear_deadline: object = False, customer_decision: object = False,
    owner_confirmed: object = False, date_basis: Mapping[str, Any] | None = None,
) -> Row:
    """Validate and stage one outcome update under caller's write_lock without writing to disk."""
    vault_root = Path(root).expanduser().resolve()
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise ValueError("Укажите план.")
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision):
        raise ValueError("Укажите прочитанную версию плана.")
    if not all(type(flag) is bool for flag in (clear_proposal, clear_deadline, customer_decision)):
        raise ValueError("Укажите логическое значение действия.")
    if type(owner_confirmed) is not bool:
        raise ValueError("Укажите явное подтверждение владельца.")
    if not isinstance(reason, str):
        raise ValueError("Укажите причину текстом.")
    clean_reason = reason.strip()
    fp = _outcome_fingerprint(
        plan_id, owner_key, mode, due=due, due_month=due_month, due_quarter=due_quarter,
        proposed_month=proposed_month, clear_proposal=bool(clear_proposal),
        clear_deadline=bool(clear_deadline), customer_decision=bool(customer_decision),
        owner_confirmed=bool(owner_confirmed), actor=actor, reason=clean_reason,
    )
    with storage.write_lock(vault_root):
        service = KeyResults(vault_root)
        _, record = service.active_plan(plan_id)
        _check_owner(service, plan_id, owner_key)
        streams = outcome_events(vault_root, plan_id)
        history = streams.get(owner_key, [])
        before = history[-1] if history else {}
        event = _build_outcome_event(
            vault_root, owner_key, before, mode=mode, due=due, completed=completed,
            confirmed_on_time=confirmed_on_time, reason=clean_reason, due_quarter=due_quarter,
            actor=actor, sources=sources, start=start, due_month=due_month,
            proposed_month=proposed_month, clear_proposal=bool(clear_proposal),
            clear_deadline=bool(clear_deadline), customer_decision=bool(customer_decision),
            owner_confirmed=bool(owner_confirmed), date_basis=date_basis,
        )
        changed = event is not None and any(
            event.get(key) != before.get(key) for key in event.keys() | before.keys() if key != "changedOn"
        )
        if not changed or event is None:
            return {
                "tx_ops": [], "entries": [], "guards": [],
                "target_kind": "plan", "target_id": plan_id,
                "summary": {"action": "gantt.outcome", "planId": plan_id, "ownerKey": owner_key,
                            "mode": mode, "actor": actor, "updatedPaths": [], "entryCount": 0},
                "result": {"id": plan_id, "ownerKey": owner_key, "revision": record["revision"],
                           "changed": False, "outcome": project_outcome(vault_root, history)},
                "request_fingerprint": fp,
            }
        if customer_decision and commitment(event) == commitment(before):
            raise ValueError("Для решения заказчика укажите новый срок или явно снимите прежний.")
        if record["revision"] != revision:
            raise storage.ConflictError("План изменился. Перечитайте результат перед сохранением.")
        updated_history = [*history, event]
        s_path, s_before, s_after = state_store.prepare_domains(
            vault_root, "plan", plan_id, {"outcomeHistory": {**streams, owner_key: updated_history}},
        )
        new_rev = state_store.effective_revision(
            vault_root, "plan", plan_id, record["md_revision"], state_bytes=s_after,
        )
        tx_ops = [(s_path, s_before, s_after)] if s_before != s_after else []
        entries = [_tx_entry(vault_root, s_path, s_before, s_after, record_kind="plan", record_id=plan_id)] if tx_ops else []
        return {
            "tx_ops": tx_ops,
            "entries": entries,
            "guards": _tx_guards(entries),
            "target_kind": "plan",
            "target_id": plan_id,
            "summary": {
                "action": "gantt.outcome", "planId": plan_id, "ownerKey": owner_key,
                "mode": mode, "actor": actor, "ownerConfirmed": bool(owner_confirmed),
                "updatedPaths": [e["rel_path"] for e in entries], "entryCount": len(entries),
            },
            "result": {"id": plan_id, "ownerKey": owner_key, "revision": new_rev,
                       "changed": True, "outcome": project_outcome(vault_root, updated_history)},
            "request_fingerprint": fp,
        }


def set_outcome(
    root: Path | str, plan_id: str, owner_key: str, *, revision: str, mode: str, due: str | None = None,
    completed: object = state_store.UNSET, confirmed_on_time: bool = False, reason: str = "",
    due_quarter: str | None = None, actor: str = "manual", sources: list[Row] | None = None,
    start: object = state_store.UNSET, due_month: str | None = None, proposed_month: str | None = None,
    clear_proposal: object = False, clear_deadline: object = False, customer_decision: object = False,
    owner_confirmed: object = False, date_basis: Mapping[str, Any] | None = None,
) -> Row:
    """Replace one outcome. Older clients omit the KR start; only an explicit null clears it."""
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        prepared = prepare_set_outcome(
            vault_root, plan_id, owner_key, revision=revision, mode=mode, due=due,
            completed=completed, confirmed_on_time=confirmed_on_time, reason=reason,
            due_quarter=due_quarter, actor=actor, sources=sources, start=start,
            due_month=due_month, proposed_month=proposed_month, clear_proposal=clear_proposal,
            clear_deadline=clear_deadline, customer_decision=customer_decision,
            owner_confirmed=owner_confirmed, date_basis=date_basis,
        )
        if prepared["tx_ops"]:
            storage.publish_transaction(vault_root, prepared["tx_ops"])
        return dict(prepared["result"])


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
