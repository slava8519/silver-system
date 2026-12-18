"""Plan-specific result settings and their projection at the close of a reporting day."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import re
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.entry_dates import validate_due
from ..okr.api import KeyResults, effective_outcome, outcome_events, prepare_outcome, project_outcome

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


def set_outcome(
    root: Path, plan_id: str, owner_key: str, *, revision: str, mode: str, due: str | None = None,
    completed: str | None = None, confirmed_on_time: bool = False, reason: str = "",
    due_quarter: str | None = None, actor: str = "manual", sources: list[Row] | None = None,
    start: object = state_store.UNSET,
) -> Row:
    """Replace one outcome. Older clients omit the KR start; only an explicit null clears it."""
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
        event = prepare_outcome(root, {
            **({"start": start} if is_result else {}),
            "mode": mode, "due": due, "dueQuarter": due_quarter, "completed": completed,
            "confirmedOnTime": confirmed_on_time, "reason": reason.strip() if isinstance(reason, str) else reason,
            "actor": actor, "sources": sources if sources is not None else [], "changedOn": date.today().isoformat(),
        }, before)
        changed = any(event[key] != before.get(key) for key in event if key != "changedOn")
        if changed:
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
