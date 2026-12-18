"""Storage for authored date decisions, shared by schedule and dependency scenarios."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.evidence import linked_source
from .gantt_core import changes_for, prepare_history
from .plan_core import validate_due

PLAN_DATES = ("start", "baseline")
_LABELS = {"forecast": "Прогноз", "completed": "Факт завершения"}
_MARK = " <!-- brain-schedule: "


def payload_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _validate_entry(change: Mapping[str, Any], seen: set[str]) -> dict[str, Any]:
    if not isinstance(change, dict):
        raise ValueError
    token = change["revision"]
    if (not re.fullmatch("[0-9a-f]{64}", token) or token in seen or change["field"] not in _LABELS
            or not re.fullmatch("[0-9a-f]{64}", change["requestHash"])
            or change["actor"] not in ("ai", "manual") or type(change["ownerConfirmed"]) is not bool):
        raise ValueError
    validate_due(change["before"])
    validate_due(change["after"])
    sources = [linked_source(s, allow_originals=True) for s in change["sources"]]
    seen.add(token)
    return {**change, "sources": sources}


def entry_to_state(entry: Mapping[str, Any]) -> dict[str, Any]:
    cleaned = {k: v for k, v in entry.items() if k not in ("path", "line")}
    cleaned["sources"] = [{k: v for k, v in s.items() if k != "href"} for s in cleaned["sources"]]
    return cleaned


def _legacy_entries(record: Mapping[str, Any], path: str) -> list[dict[str, Any]]:
    entries = []
    seen: set[str] = set()
    for number, line in enumerate(record["body"].splitlines(), record["body_start"]):
        if _MARK not in line:
            continue
        try:
            if not line.startswith("- ") or not line.endswith(" -->"):
                raise ValueError
            change = _validate_entry(json.loads(line.rsplit(_MARK, 1)[1][:-4]), seen)
        except (TypeError, KeyError, ValueError) as error:
            raise storage.ConflictError(f"Проверьте запись истории дат в {path}, строка {number}.") from error
        entries.append({**change, "path": path, "line": number})
    return entries


def read_entries(record: Mapping[str, Any], path: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    present, raw = state_store.get_domain(root, "task", record.get("id"), "scheduleHistory")
    if present and root is not None:
        state_rel = state_store.relative_path(root, "task", record["id"])
        if not isinstance(raw, list):
            raise storage.ConflictError(f"Проверьте историю дат в {state_rel}.")
        entries = []
        seen: set[str] = set()
        for item in raw:
            try:
                change = _validate_entry(item, seen)
            except (TypeError, KeyError, ValueError) as error:
                raise storage.ConflictError(f"Проверьте запись истории дат в {state_rel}.") from error
            entries.append({**change, "path": path, "line": 0})
        return entries
    return _legacy_entries(record, path)


def latest_forecast(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((entry for entry in reversed(entries) if entry["field"] == "forecast"), None)


def owner_date_protected(before: str | None, last: Mapping[str, Any] | None) -> bool:
    """Only an untouched AI estimate or a never-set field can be changed autonomously."""
    if last is None:
        return before is not None
    return last.get("after") != before or last.get("actor") != "ai" or bool(last.get("ownerConfirmed"))


def schedule_history(record: Mapping[str, Any], relative_path: str, *, root: Path | None = None) -> list[dict[str, Any]]:
    """Return authored changes, oldest first, with clickable original evidence."""
    return [{k: v for k, v in entry.items() if k != "requestHash"}
            for entry in read_entries(record, relative_path, root=root)]


def plan_date_entries(root: Path, record: Mapping[str, Any], field: str) -> list[dict[str, Any]]:
    """Use the original Gantt journal for start, including pre-state Markdown edits."""
    if field not in PLAN_DATES:
        raise ValueError("Выберите start или baseline.")
    rows = changes_for(record, record["body"].splitlines(), base=record["body_start"], root=root, with_lines=True)
    entries = []
    for row in rows:
        if row.get("field") != field:
            continue
        try:
            validate_due(row["before"])
            validate_due(row["after"])
            sources = [linked_source(ref, allow_originals=True) for ref in row.get("sources", [])]
        except (KeyError, TypeError, ValueError) as error:
            raise storage.ConflictError("Проверьте историю плановых дат задачи.") from error
        entries.append({"line": 0, **row, "sources": sources})
    return entries


def prepare_change(
    root: Path, record: Mapping[str, Any], header: bytes, change: Mapping[str, Any],
    entries: list[dict[str, Any]],
) -> tuple[bytes, tuple[Path, bytes | None, bytes]]:
    header = storage.patch_header(header, record, {change["field"]: change["after"]})
    updated = header + record["body"].encode("utf-8")
    if change["field"] in PLAN_DATES:
        return updated, prepare_history(root, record, record["body"].splitlines(), entry_to_state(change))
    state_entries = [entry_to_state(entry) for entry in entries] + [entry_to_state(change)]
    state_op = state_store.prepare_domains(root, "task", record["id"], {"scheduleHistory": state_entries})
    return updated, state_op
