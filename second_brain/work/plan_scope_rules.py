"""Read-only scope-decision parsing and exclusion propagation rules for plan readiness."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.markdown_sections import fenced_lines
from ..core.text_utils import require_line
from .plan_tree_core import outline

SCOPE_MARKER = " <!-- plan-scope: "
SCOPE_KINDS = ("task", "key_result", "objective", "group")
SCOPE_HEADING = "## Участие строк в плане"


def normalize_reason(value: str | None) -> str | None:
    if value is not None:
        value = require_line(value, "причину исключения")
        if len(value) > 240:
            raise ValueError("Укажите причину длиной до 240 символов.")
    return value


def validate_event(event: Mapping[str, Any], error_message: str) -> dict[str, Any]:
    try:
        if not isinstance(event, dict):
            raise ValueError
        kind = event["kind"]
        identifier = require_line(event["id"], "ID строки")
        reason = normalize_reason(event["reason"])
        title = require_line(event.get("title", identifier), "название строки")
        if kind not in SCOPE_KINDS:
            raise ValueError
        normalized = {"kind": kind, "id": identifier, "title": title, "reason": reason}
        if "updated" in event:
            if not isinstance(event["updated"], str) or not event["updated"].strip():
                raise ValueError
            normalized["updated"] = event["updated"]
        if "actor" in event:
            if event["actor"] not in ("manual", "ai"):
                raise ValueError
            normalized["actor"] = event["actor"]
        return normalized
    except (TypeError, KeyError, ValueError) as error:
        raise storage.ConflictError(error_message) from error


def legacy_events(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    body = plan["body"]
    if SCOPE_MARKER not in body:
        return []
    lines = body.splitlines()
    protected, _ = fenced_lines(lines)
    events = []
    for index, line in enumerate(lines):
        if index in protected or not line.startswith("- ") or SCOPE_MARKER not in line:
            continue
        error_msg = f'Проверьте решение об участии в плане в строке {plan["body_start"] + index}.'
        try:
            encoded = line.rsplit(SCOPE_MARKER, 1)[1]
            if not encoded.endswith(" -->"):
                raise ValueError
            event = json.loads(encoded[:-4])
        except ValueError as error:
            raise storage.ConflictError(error_msg) from error
        events.append(validate_event(event, error_msg))
    return events


def scope_history(plan: Mapping[str, Any], *, root: Path | None = None) -> list[dict[str, Any]]:
    if root is not None:
        present, raw = state_store.get_domain(root, "plan", plan["id"], "scopeHistory")
        if present:
            location = state_store.relative_path(root, "plan", plan["id"])
            error_msg = f"Проверьте решения об участии в плане в файле состояния {location}."
            if not isinstance(raw, list):
                raise storage.ConflictError(error_msg)
            return [validate_event(item, error_msg) for item in raw]
    return legacy_events(plan)


def last_decisions(plan: Mapping[str, Any], *, root: Path | None = None) -> dict[tuple[str, str], dict[str, Any]]:
    current = {}
    for event in scope_history(plan, root=root):
        current[event["kind"], event["id"]] = {
            "kind": event["kind"], "id": event["id"], "reason": event["reason"], "title": event["title"],
        }
    return current


def decisions(plan: Mapping[str, Any], *, root: Path | None = None) -> list[dict[str, Any]]:
    return [{k: event[k] for k in ("kind", "id", "reason")}
            for event in last_decisions(plan, root=root).values() if event["reason"] is not None]


def mark_rows(view: dict[str, Any], structure: dict[str, Any]) -> None:
    """Mark explicit and grouped tasks before calculating which branches contribute."""
    entries = {(d["kind"], d["id"]): d for d in view["exclusions"]}
    outside = set()
    if ("group", "outside") in entries:
        outside = {e["id"] for e in outline({**structure, "items": view["items"]})
                   if e["kind"] == "task" and not e["resultId"] and not e["contextOnly"]}
    for row in view["items"]:
        keys = [("task", row["id"]), ("group", "project/" + (row.get("project") or "")),
                ("group", "direction/" + (row.get("direction") or ""))]
        if row["id"] in outside:
            keys.append(("group", "outside"))
        decision = next((entries[key] for key in keys if key in entries), None)
        if decision:
            row["exclusion"] = decision
    for goal in structure["objectives"]:
        if ("objective", goal["id"]) in entries:
            goal["exclusion"] = entries["objective", goal["id"]]
        for result in goal["results"]:
            if ("key_result", result["id"]) in entries:
                result["exclusion"] = entries["key_result", result["id"]]


def propagate_exclusions(view: dict[str, Any], structure: dict[str, Any]) -> None:
    """A shared task stays in the plan whenever at least one of its branches participates."""
    for goal in structure["objectives"]:
        if goal.get("exclusion"):
            for result in goal["results"]:
                result.setdefault("exclusion", goal["exclusion"])
    occurrences: dict[str, list[dict[str, Any] | None]] = {}
    tree = outline({"items": view["items"], **structure})
    for entry in tree:
        if entry["kind"] == "task" and not entry.get("contextOnly"):
            occurrences.setdefault(entry["id"], []).append(entry.get("exclusion"))
    for row in view["items"]:
        branches = occurrences.get(row["id"], [])
        if branches and all(branches):
            row.setdefault("exclusion", branches[0] if all(b == branches[0] for b in branches)
                           else {"kind": "children", "id": row["id"], "reason": "Все ветви работы исключены из расчёта"})
