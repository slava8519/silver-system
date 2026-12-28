"""Plan-local display links from a criterion to calendar records.

Display settings and planned thresholds belong here. The criterion remains
the authority for measurements and the milestone for all calendar dates.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..core import state_store, storage
from .okr_core import parse_number


def binding_weight(binding: Mapping[str, Any]) -> str | None:
    """Objective-level bindings are contextual indicators with weight 0."""
    return "0" if binding.get("owner") == "objective" else None


def _identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value and value.splitlines() == [value]


def metric_bindings(root: Path, plan_id: str) -> list[dict[str, Any]]:
    present, raw = state_store.get_domain(root, "plan", plan_id, "metricBindings")
    if not present:
        return []
    error = storage.ConflictError("Проверьте привязки метрик в состоянии плана.")
    if not isinstance(raw, list):
        raise error
    seen: set[tuple[str, str]] = set()
    points: set[str] = set()
    for row in raw:
        if not isinstance(row, dict) or set(row) - {"shortLabel"} != {"resultId", "criterionId", "owner", "points"}:
            raise error
        if "shortLabel" in row and (not _identifier(row["shortLabel"]) or len(row["shortLabel"]) > 80):
            raise error
        ids = row["resultId"], row["criterionId"]
        if not all(map(_identifier, ids)) or ids in seen or row["owner"] not in ("objective", "result"):
            raise error
        seen.add(ids)
        if not isinstance(row["points"], list):
            raise error
        for point in row["points"]:
            if not isinstance(point, dict) or set(point) != {"taskId", "target"}:
                raise error
            if not _identifier(point["taskId"]) or point["taskId"] in points:
                raise error
            points.add(point["taskId"])
            if point["target"] is not None:
                try:
                    normalized = parse_number(point["target"])
                except ValueError as exc:
                    raise error from exc
                if normalized != point["target"]:
                    raise error
    return raw


def metric_task_ids(root: Path, plan_id: str) -> set[str]:
    return {p["taskId"] for row in metric_bindings(root, plan_id) for p in row["points"]}
