"""Track owner decisions about the scope of a plan and their review by the agent."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterator, Mapping

from ..core.types import Record
from ..core import brief, state_store, storage
from ..work.api import PlanCards

_MARK = " <!-- brain-project-change: "
_PREFIX = "plan-projects:"


def _validate_event(event: object) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise ValueError
    if (event["action"] not in ("include", "exclude", "add-task") or event["actor"] not in ("ai", "manual")
            or datetime.fromisoformat(event["updated"]).tzinfo is None):
        raise ValueError
    keys: tuple[str, ...] = ("projectId", "projectTitle")
    if event["action"] == "add-task":
        keys += ("taskId", "taskTitle")
    if any(not isinstance(event[key], str) or not event[key] for key in keys):
        raise ValueError
    return event


def append_event(
    events: list[dict[str, Any]], *, project_id: str, title: str, present: bool, actor: str,
    newline: str | None = None, task_id: str | None = None, task_title: str | None = None,
) -> dict[str, Any]:
    """Validate and append one audit event for plan project/task membership."""
    if actor not in ("ai", "manual"):
        raise ValueError("Укажите автора изменения плана.")
    stamp = datetime.now(timezone.utc)
    event: dict[str, Any] = {"action": "include" if present else "exclude", "actor": actor, "updated": stamp.isoformat(),
             "projectId": project_id, "projectTitle": title}
    if task_id is not None:
        event.update(action="add-task", taskId=task_id, taskTitle=task_title)
    events.append(event)
    return event


def _legacy_history(record: Mapping[str, Any], path: str) -> Iterator[dict[str, Any]]:
    for number, line in enumerate(record["body"].splitlines(), record["body_start"]):
        if _MARK not in line:
            continue
        try:
            if not line.startswith("- ") or not line.endswith(" -->"):
                raise ValueError
            event = _validate_event(json.loads(line.rsplit(_MARK, 1)[1][:-4]))
        except (ValueError, TypeError, KeyError) as error:
            raise storage.ConflictError(f"Проверьте историю выбора проектов в {path}, строка {number}.") from error
        yield {**event, "path": path, "line": number}


def events_for(root: Path | None, record: Mapping[str, Any], path: str) -> list[dict[str, Any]]:
    present, raw = state_store.get_domain(root, "plan", record.get("id"), "projectChanges")
    if present and root is not None:
        state_rel = state_store.relative_path(root, "plan", record["id"])
        if not isinstance(raw, list):
            raise storage.ConflictError(f"Проверьте историю выбора проектов в {state_rel}.")
        events = []
        for item in raw:
            try:
                event = _validate_event(item)
            except (ValueError, TypeError, KeyError) as error:
                raise storage.ConflictError(f"Проверьте историю выбора проектов в {state_rel}.") from error
            events.append({**event, "path": state_rel, "line": 0})
        return events
    return list(_legacy_history(record, path))


def _history(record: Mapping[str, Any], path: str, *, root: Path | None = None) -> Iterator[dict[str, Any]]:
    yield from events_for(root, record, path)


class ProjectFeedback:
    def __init__(self, root: Path | str) -> None:
        self.planning = PlanCards(root)

    def _receipt(self, plan_id: str) -> Path:
        # Acknowledging a closed plan leaves the sealed Markdown and its evidence lines unchanged.
        key = hashlib.sha256(plan_id.encode()).hexdigest()
        return storage.inside_vault(self.planning.root, f"Settings/Reviews/PlanProjects/{key}.txt")

    def _state(
        self, entry: tuple[Path, bytes, Record, bytes],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None, str | None]:
        path, _, record, _ = entry
        relative = path.relative_to(self.planning.root).as_posix()
        receipt = self._receipt(record["id"])
        previous = receipt.read_text(encoding="ascii").strip() if receipt.exists() else None
        if previous is not None and not re.fullmatch(_PREFIX + "[0-9a-f]{64}", previous):
            raise storage.ConflictError("Проверьте отметку сверки проектов плана в Settings/Reviews.")
        events = events_for(self.planning.root, record, relative)
        digest = hashlib.sha256(record["id"].encode())
        pending = []
        token = None
        for event in events:
            if event["actor"] != "manual":
                continue
            # Cite the current line, but do not invalidate a receipt when the file is moved.
            fields = {k: v for k, v in event.items() if k not in ("path", "line")}
            digest.update(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode() + b"\n")
            token = _PREFIX + digest.hexdigest()
            pending.append(event)
            if token == previous:
                pending.clear()
        return events, pending, previous, token

    def pending(self, plan_id: str | None = None) -> list[dict[str, Any]]:
        rows = []
        with storage.vault_lock(self.planning.root, write=False):
            entries = [self.planning.find("plan", plan_id)] if plan_id is not None else self.planning.entries("plan")
            for entry in entries:
                if _MARK not in entry[2]["body"] and not state_store.has_state(self.planning.root, "plan", entry[2]["id"]):
                    continue
                _, pending, previous, token = self._state(entry)
                if pending:
                    row = {"kind": "plan-projects", "id": entry[2]["id"], "title": entry[2]["title"],
                           "manualEntries": len(pending), "firstReview": previous is None, "token": token,
                           "path": pending[-1]["path"], "line": pending[-1]["line"]}
                    brief.clip_fields(row, ("title",))
                    rows.append(row)
        return rows

    def history(self, plan_id: str, *, pending: bool, limit: int, offset: int) -> dict[str, Any]:
        with storage.vault_lock(self.planning.root, write=False):
            entry = self.planning.find("plan", plan_id)
            events, unread, _, token = self._state(entry)
            page = brief.page(reversed(unread if pending else events), limit, offset)
        for item in page["items"]:
            brief.clip_fields(item, [k for k in ("projectTitle", "taskTitle") if k in item])
        return {"id": plan_id, "token": token, **page}

    def acknowledge(self, plan_id: str, token: str) -> dict[str, Any]:
        with storage.write_lock(self.planning.root):
            entry = self.planning.find("plan", plan_id)
            _, _, previous, current = self._state(entry)
            if current is None or current != token:
                raise storage.ConflictError("После чтения изменился выбор проектов или работ. Перечитайте историю плана.")
            changed = previous != current
            if changed:
                receipt = self._receipt(plan_id)
                receipt.parent.mkdir(parents=True, exist_ok=True)
                before = receipt.read_bytes() if receipt.exists() else None
                storage.replace_bytes(receipt, before, (current + "\n").encode("ascii"))
            return {"id": plan_id, "reviewed": True, "changed": changed}
