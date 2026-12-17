"""Shared agreed-date history, retaining undated changes on older task cards."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping

from ..core import originals, state_store, storage
from ..core.entry_dates import validate_due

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


def due_options(reason: str | None, correction: bool) -> dict[str, Any]:
    if type(correction) is not bool:
        raise ValueError("Укажите, исправляется ли ошибочная дата.")
    if reason is not None:
        if not isinstance(reason, str) or len(reason) > 600 or any(ord(c) < 32 for c in reason) or len(reason.splitlines()) > 1:
            raise ValueError("Опишите основание одной строкой до 600 символов.")
        reason = reason.strip()
    return {**({"reason": reason} if reason else {}), **({"correction": True} if correction else {})}


def read_due_history(record: Mapping[str, Any], path: str, *, root: Path | None = None) -> list[dict[str, Any]]:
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
                extra = due_options(item.get("reason"), item.get("correction", False))
                if "updated" in item:
                    if not originals.timestamp(item["updated"]):
                        raise ValueError
                    extra["updated"] = item["updated"]
            except (KeyError, TypeError, ValueError) as error:
                raise storage.ConflictError(f"Проверьте запись истории срока в {state_rel}.") from error
            seen.add(revision)
            changes.append({"before": before, "after": after, "path": path, "line": 0, "revision": revision, **extra})
        return changes
    return _legacy_history(record, path)


def due_fields(root: Path, record: Mapping[str, Any], path: str) -> dict[str, Any]:
    """No forecast, baseline or completion can establish a change to an agreed date."""
    events = read_due_history(record, path, root=root)
    if not events:
        return {}
    dates = [{"before": e["before"], "after": e["after"], "changedOn": e.get("updated", "")[:10] or None,
              "reason": e.get("reason"), "correction": e.get("correction", False)} for e in events]
    latest = dates[-1]
    fields: dict[str, Any] = {"dueChanges": dates}
    if latest["after"] != record.get("due"):
        return fields
    if latest["correction"]:
        fields["dueCorrection"] = True
    elif latest["before"] and latest["after"] and latest["before"] != latest["after"]:
        fields.update(previousDue=latest["before"], dueChangedOn=latest["changedOn"],
                      dueReason=latest["reason"], dueCorrection=False)
    return fields
