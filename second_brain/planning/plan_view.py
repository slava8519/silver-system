"""Select plan rows by original, unabridged identities before display formatting."""

from __future__ import annotations

from typing import Any


def filter_plan_scope(
    objectives: list[dict[str, Any]],
    items: list[dict[str, Any]],
    *,
    direction: str | None,
    objective_id: str | None,
    result_id: str | None,
    project_id: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    filtered_goals = objectives
    # Explicit goals can contain tasks from another direction. Intersect their
    # membership with each task's own direction, retaining the requested branch.
    if direction is not None and objective_id is None and result_id is None:
        filtered_goals = [g for g in filtered_goals if g.get("direction") == direction]
    if objective_id is not None:
        filtered_goals = [g for g in filtered_goals if g.get("id") == objective_id]
    if result_id is not None:
        narrowed: list[dict[str, Any]] = []
        for g in filtered_goals:
            matches = [r for r in (g.get("results") or ()) if r.get("id") == result_id]
            if matches:
                narrowed.append({**g, "results": matches})
        filtered_goals = narrowed

    scoped_task_ids: set[str] | None = None
    if objective_id is not None or result_id is not None:
        scoped_task_ids = set()
        for g in filtered_goals:
            for r in g.get("results") or ():
                for tid in r.get("taskIds") or ():
                    scoped_task_ids.add(str(tid))

    filtered_items: list[dict[str, Any]] = []
    for item in items:
        if direction is not None and item.get("direction") != direction:
            continue
        if project_id is not None and item.get("project") != project_id:
            continue
        if scoped_task_ids is not None and str(item.get("id")) not in scoped_task_ids:
            continue
        filtered_items.append(item)
    return filtered_goals, filtered_items
