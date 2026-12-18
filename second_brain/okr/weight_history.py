"""Reconstruct the original weight budget after detaching a task from one KR."""

from __future__ import annotations

from decimal import Decimal, localcontext
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence

from ..core import state_store, storage
from .okr_core import parse_number


def link_history(root: Path, identifier: str) -> list[dict[str, Any]]:
    present, raw = state_store.get_domain(root, "key_result", identifier, "linksHistory")
    if not present:
        return []
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        raise storage.ConflictError("Проверьте историю связей ключевого результата.")
    return list(raw)


def partial_allocation(weights: Iterable[str]) -> bool:
    with localcontext() as ctx:
        ctx.prec = 600
        return 0 < sum((Decimal(w) for w in weights), Decimal(0)) < 1


def exclusion_basis(result: Mapping[str, Any], task_id: str) -> dict[str, str]:
    """Keep the original denominator if exclusion already normalized a partial allocation."""
    progress = result.get("progress") or {}
    if (task_id in result["taskIds"] and "contributions" in progress and task_id not in progress["contributions"]
            and not progress.get("retained") and not progress.get("missingWeights") and progress.get("weightSum")):
        return {"includedWeightSum": progress["weightSum"]}
    return {}


def _recorded_weight(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        weight = Decimal(parse_number(value))
    except ValueError:
        return None
    return weight if 0 <= weight <= 1 else None


def _removed_weight(event: Mapping[str, Any]) -> Decimal | None:
    if "previousWeight" in event:
        return _recorded_weight(event["previousWeight"])
    # Older versions recorded only a generated note. Never search titles,
    # annotations or free text for a decimal that happens to fill the gap.
    match = re.match(r"^Снята связь с работой · прежняя запись веса — вес ([0-9.]+)(?: · |$)",
                     str(event.get("note", "")))
    return _recorded_weight(match[1]) if match else None


def normalize_after_removal(weights: Mapping[str, str], history: Sequence[Mapping[str, Any]]) -> bool:
    """Only restore a proven full allocation, never fill arbitrary partial weights."""
    with localcontext() as ctx:
        ctx.prec = 600
        total = sum((Decimal(w) for w in weights.values()), Decimal(0))
        if not 0 < total < 1:
            return False
        counted = set(weights)
        for event in reversed(history):
            if event.get("kind") == "taskWeight":
                # A subsequent explicit allocation starts a new budget.
                break
            if event.get("kind") != "task" or event.get("present") is not False:
                continue
            identifier = event.get("id")
            if not isinstance(identifier, str) or not identifier.strip() or identifier in counted:
                break
            if _recorded_weight(event.get("includedWeightSum")) == total:
                return True
            weight = _removed_weight(event)
            if weight is None:
                continue
            counted.add(identifier)
            total += weight
            if total >= 1:
                return total == 1
    return False


def project_task_link(result: dict[str, Any], task_id: str, *, present: bool) -> None:
    """Apply the same edit to the detached board copy used for a preview."""
    ids, weights = result["taskIds"], result["taskWeights"]
    if present:
        if task_id not in ids:
            ids.append(task_id)
            weights.pop(task_id, None)
        return
    basis = exclusion_basis(result, task_id) if partial_allocation(weights.values()) else {}
    if task_id in ids:
        ids.remove(task_id)
    event = {"kind": "task", "id": task_id, "present": False, "previousWeight": weights.pop(task_id, None), **basis}
    if not any(w != "0" for w in weights.values()):
        result.pop("normalizeTaskWeights", None)
    elif normalize_after_removal(weights, [event]):
        result["normalizeTaskWeights"] = True
