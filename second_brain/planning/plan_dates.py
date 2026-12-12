"""Preview and record a change to the single due date shared by a task's plans."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import hashlib
import json
import re

from ..core import plan_transaction, state_store, storage
from .plan_core import validate_due
from .planning import Planning


_EMPTY = "без срока"
_DATE = r"(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|без срока)"
_ENTRY = re.compile(rf"- Срок: ({_DATE}) → ({_DATE}) <!-- brain-due:([0-9a-f]{{64}}) -->")


def _legacy_history(record: Mapping[str, Any], path: str) -> list[dict[str, Any]]:
    changes = []
    seen = set()
    for number, line in enumerate(record["body"].splitlines(), record["body_start"]):
        if "<!-- brain-due:" not in line:
            continue
        entry = _ENTRY.fullmatch(line)
        if not entry or entry[3] in seen:
            raise storage.ConflictError(f"Проверьте запись истории срока в {path}, строка {number}.")
        before, after, revision = entry.groups()
        seen.add(revision)
        changes.append({"before": None if before == _EMPTY else validate_due(before),
                        "after": None if after == _EMPTY else validate_due(after),
                        "path": path, "line": number, "revision": revision})
    return changes


def read_history(record: Mapping[str, Any], path: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    present, raw = state_store.get_domain(root, "task", record.get("id"), "dueHistory")
    if present and root is not None:
        state_rel = state_store.relative_path(root, "task", record["id"])
        if not isinstance(raw, list):
            raise storage.ConflictError(f"Проверьте историю сроков в {state_rel}.")
        changes = []
        seen = set()
        for item in raw:
            try:
                if not isinstance(item, dict):
                    raise ValueError
                revision = item["revision"]
                if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision) or revision in seen:
                    raise ValueError
                before = validate_due(item["before"])
                after = validate_due(item["after"])
            except (KeyError, TypeError, ValueError) as error:
                raise storage.ConflictError(f"Проверьте запись истории срока в {state_rel}.") from error
            seen.add(revision)
            changes.append({"before": before, "after": after, "path": path, "line": 0, "revision": revision})
        return changes
    return _legacy_history(record, path)


def date_event(entry: Mapping[str, Any], state_path: str) -> dict[str, Any]:
    """Expose the actual storage location of a change, keeping its stable revision."""
    event = {"field": "due", **entry}
    if event.get("line") == 0:
        del event["line"]
        event["path"] = state_path
        event["domain"] = "dueHistory" if event["field"] == "due" else "scheduleHistory"
    return event


def _change_to_state(change: Mapping[str, Any]) -> dict[str, Any]:
    return {"before": change["before"], "after": change["after"], "revision": change["revision"]}


class Deadlines:
    def __init__(self, root: str | Path) -> None:
        self.planning = Planning(root)
        self.root = self.planning.root

    def _preview(self, path: str, record: Mapping[str, Any], header: bytes, due: str | None) -> dict[str, Any]:
        before = validate_due(storage.editable_scalar(record, header, "due"))
        plans = [{key: plan[key] for key in ("id", "title", "path")}
                 for plan in self.planning.plans_for_task(record["id"])]
        # Membership matters to what the owner previews; unrelated plan text does not.
        snapshot = [record["id"], record["revision"], due, sorted(plan["id"] for plan in plans)]
        revision = hashlib.sha256(json.dumps(snapshot, separators=(",", ":")).encode()).hexdigest()
        return {"id": record["id"], "title": record["title"], "path": path,
                "due": before, "before": before, "after": due, "revision": revision,
                "taskRevision": record["revision"], "plans": plans, "changed": before != due}

    def preview(self, task_id: str, due: str | None) -> dict[str, Any]:
        due = validate_due(due)
        path, _, record, header = self.planning.find("task", task_id)
        self._check_start(record, due)
        return self._preview(path.relative_to(self.root).as_posix(), record, header, due)

    @staticmethod
    def _check_start(record: Mapping[str, Any], due: str | None) -> None:
        start = validate_due(record["start"]) if due and record.get("start") else None
        if due and start and due < start:
            raise ValueError("Срок раньше начала задачи. Проверьте обе даты.")

    def history(self, task_id: str) -> list[dict[str, Any]]:
        path, _, record, _ = self.planning.find("task", task_id)
        return read_history(record, path.relative_to(self.root).as_posix(), root=self.root)

    def apply(self, task_id: str, due: str | None, revision: str) -> dict[str, Any]:
        due = validate_due(due)
        if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
            raise ValueError("Укажите версию из предварительного просмотра.")
        with storage.write_lock(self.root):
            file, data, record, header = self.planning.find("task", task_id)
            path = file.relative_to(self.root).as_posix()
            proposal = self._preview(path, record, header, due)
            changes = read_history(record, path, root=self.root)
            existing = next((change for change in changes if change["revision"] == revision), None)
            result = {key: proposal[key] for key in ("id", "title", "path", "due", "taskRevision", "plans")}
            if existing and existing["after"] == due:
                return {**result, "changed": False, "replayed": True, "change": existing}
            if revision != proposal["revision"] or existing:
                raise storage.ConflictError("Задача, предложенный срок или состав планов изменились. Повторите предпросмотр.")
            self._check_start(record, due)
            if not proposal["changed"]:
                return {**result, "changed": False, "replayed": False, "change": None}
            updated = storage.patch_header(header, record, {"due": proposal["after"]}) + record["body"].encode("utf-8")
            state_entries = [_change_to_state(c) for c in changes] + [_change_to_state(proposal)]
            s_path, s_before, s_after = state_store.prepare_domains(
                self.root, "task", record["id"], {"dueHistory": state_entries}
            )
            saved, _ = storage.parse_record(file, updated, kinds={"task"})
            state_store.apply_revision(self.root, saved, state_bytes=s_after)
            plan_transaction.publish(self.root, [(file, data, updated), (s_path, s_before, s_after, file)])
            change = read_history(saved, path, root=self.root)[-1]
            return {**result, "due": due, "taskRevision": saved["revision"], "changed": True,
                    "replayed": False, "change": change}
