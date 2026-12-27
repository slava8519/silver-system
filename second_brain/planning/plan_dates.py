"""Preview and record a change to the single due date shared by a task's plans."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

import hashlib
import json
import re

from ..core import evidence, plan_transaction, state_store, storage
from ..okr import readiness_api
from ..okr.api import decision_sources
from ..work.api import due_options, read_due_history, validate_due
from .dependencies import date_impact
from .planning import Planning

__all__ = ["Deadlines", "date_event", "read_history"]


def read_history(record: Mapping[str, Any], path: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    return read_due_history(record, path, root=root, provider=readiness_api)


def date_event(entry: Mapping[str, Any], state_path: str) -> dict[str, Any]:
    """Expose the actual storage location of a change, keeping its stable revision."""
    event = {"field": "due", **entry}
    if event.get("line") == 0:
        del event["line"]
        event["path"] = state_path
        event["domain"] = {"due": "dueHistory", "start": "ganttHistory", "baseline": "ganttHistory"}.get(
            event["field"], "scheduleHistory")
    return event


def _change_to_state(change: Mapping[str, Any]) -> dict[str, Any]:
    return {k: change[k] for k in ("before", "after", "revision", "updated", "reason", "correction",
                                   "customerDecision", "actor", "sources", "dateEvidence") if k in change}


def _options(root: Path, due: str | None, reason: str | None, correction: bool, customer: bool,
             sources: list[dict[str, Any]] | None, actor: str,
             date_basis: Mapping[str, Any] | None = None) -> dict[str, Any]:
    options = due_options(reason, correction)
    if type(customer) is not bool or (not customer and sources):
        raise ValueError("Для атрибуции требуется явное решение заказчика.")
    if date_basis is not None:
        if not isinstance(date_basis, Mapping):
            raise ValueError("Проверьте состав основания даты события.")
        if due is None:
            raise ValueError("Укажите подтверждённую дату вместе с основанием.")
        if not customer:
            raise ValueError("Для атрибуции требуется явное решение заказчика.")
    if customer:
        if correction or not options.get("reason"):
            raise ValueError("Укажите основание переноса. Исправление ошибки не является переносом.")
        refs = decision_sources(root, sources or [], actor=actor, customer=True, target=due)
        if date_basis is not None:
            evidence.require_event_date(due, refs, dict(date_basis), root=root)
            options["dateEvidence"] = dict(date_basis)
        options.update(customerDecision=True, actor=actor, sources=refs)
    return options


class Deadlines:
    def __init__(self, root: str | Path) -> None:
        self.planning = Planning(root)
        self.root = self.planning.root

    def _preview(self, path: str, record: Mapping[str, Any], header: bytes, due: str | None,
                 options: dict[str, Any]) -> dict[str, Any]:
        before = validate_due(storage.editable_scalar(record, header, "due"))
        plans = [{key: plan[key] for key in ("id", "title", "path")}
                 for plan in self.planning.plans_for_task(record["id"])]
        # Membership matters to what the owner previews; unrelated plan text does not.
        impact = date_impact(self.planning, record, "due", due)
        snapshot = [record["id"], record["revision"], due, sorted(plan["id"] for plan in plans), impact]
        if options:
            snapshot.append(options)
        revision = hashlib.sha256(json.dumps(snapshot, separators=(",", ":")).encode()).hexdigest()
        return {"id": record["id"], "title": record["title"], "path": path,
                "due": before, "before": before, "after": due, "revision": revision,
                "taskRevision": record["revision"], "plans": plans, "changed": before != due, **options, **impact}

    def preview(self, task_id: str, due: str | None, *, reason: str | None = None,
                correction: bool = False, customer_decision: bool = False,
              sources: list[dict[str, Any]] | None = None, actor: str = "manual",
              date_basis: Mapping[str, Any] | None = None) -> dict[str, Any]:
        due = validate_due(due)
        with storage.vault_lock(self.root, write=False):
            path, _, record, header = self.planning.find("task", task_id)
            self._check_start(record, due)
            options = _options(self.root, due, reason, correction, customer_decision, sources, actor,
                               date_basis=date_basis)
            return self._preview(path.relative_to(self.root).as_posix(), record, header, due, options)

    @staticmethod
    def _check_start(record: Mapping[str, Any], due: str | None) -> None:
        start = validate_due(record["start"]) if due and record.get("start") else None
        if due and start and due < start:
            raise ValueError("Срок раньше начала задачи. Проверьте обе даты.")

    def history(self, task_id: str) -> list[dict[str, Any]]:
        path, _, record, _ = self.planning.find("task", task_id)
        return read_history(record, path.relative_to(self.root).as_posix(), root=self.root)

    def apply(self, task_id: str, due: str | None, revision: str, *, reason: str | None = None,
              correction: bool = False, customer_decision: bool = False,
              sources: list[dict[str, Any]] | None = None, actor: str = "manual",
              date_basis: Mapping[str, Any] | None = None) -> dict[str, Any]:
        due = validate_due(due)
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise ValueError("Укажите версию из предварительного просмотра.")
        with storage.write_lock(self.root):
            options = _options(self.root, due, reason, correction, customer_decision, sources, actor,
                               date_basis=date_basis)
            file, data, record, header = self.planning.find("task", task_id)
            path = file.relative_to(self.root).as_posix()
            proposal = self._preview(path, record, header, due, options)
            changes = read_history(record, path, root=self.root)
            # Reads may redact withdrawn references. Preserve the actual ledger on subsequent writes.
            present, raw = state_store.get_domain(self.root, "task", task_id, "dueHistory")
            ledger = raw if present and isinstance(raw, list) else [_change_to_state(c) for c in changes]
            existing = next((change for change in changes if change["revision"] == revision), None)
            result = {key: proposal[key] for key in ("id", "title", "path", "due", "taskRevision", "plans")}
            previous = next(({k: c[k] for k in ("reason", "correction", "customerDecision", "actor", "sources", "dateEvidence") if k in c}
                             for c in ledger if c["revision"] == revision), None)
            if existing and existing["after"] == due and previous == options:
                return {**result, "changed": False, "replayed": True, "change": existing}
            if revision != proposal["revision"] or existing:
                raise storage.ConflictError("Задача, предложенный срок или состав планов изменились. Повторите предпросмотр.")
            self._check_start(record, due)
            if not proposal["changed"]:
                return {**result, "changed": False, "replayed": False, "change": None}
            updated = storage.patch_header(header, record, {"due": proposal["after"]}) + record["body"].encode("utf-8")
            change = {**_change_to_state(proposal), "updated": datetime.now().astimezone().isoformat()}
            state_entries = [*ledger, change]
            s_path, s_before, s_after = state_store.prepare_domains(
                self.root, "task", record["id"], {"dueHistory": state_entries}
            )
            saved, _ = storage.parse_record(file, updated, kinds={"task"})
            state_store.apply_revision(self.root, saved, state_bytes=s_after)
            plan_transaction.publish(self.root, [(file, data, updated), (s_path, s_before, s_after, file)])
            change = read_history(saved, path, root=self.root)[-1]
            return {**result, "due": due, "taskRevision": saved["revision"], "changed": True,
                    "replayed": False, "change": change}
