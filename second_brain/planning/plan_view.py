"""Select plan rows by original, unabridged identities before display formatting."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Mapping

from ..core import brief, plan_transaction, storage
from ..core.types import PLAN_SCALARS
from ..okr.api import KeyResults
from .cycles import resolve_active_plan_id
from .planning import Planning


def plan_list(
    root: Path | str, *, status: str | None = None, include_counts: bool = False,
) -> list[dict[str, Any]]:
    """Optionally count distinct membership links, including unresolved task IDs."""
    if status not in (None, "draft", "active", "closed"):
        raise ValueError("Укажите статус плана: draft, active или closed.")
    planning = Planning(root)
    if not include_counts:
        rows = planning.plans()
        return rows if status is None else [plan for plan in rows if plan["status"] == status]

    counted = []
    for plan, members in planning.memberships(include_closed=status != "active"):
        current = plan.get("status", "active")
        if status is None or status == current:
            counted.append({**plan, "status": current, "closedAt": plan.get("closedAt"),
                            "taskCount": len(set(members))})
    return sorted(counted, key=lambda row: row["taskCount"], reverse=True)


def filter_plan_scope(
    objectives: list[dict[str, Any]],
    items: list[dict[str, Any]],
    *,
    direction: str | None,
    objective_id: str | None,
    result_id: str | None,
    project_id: str | None,
    hierarchy_recorded: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not hierarchy_recorded and (objective_id is not None or result_id is not None):
        raise ValueError("В снимке плана не сохранены связи с целями и КР. Уберите фильтры objective_id и result_id.")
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


def _plan_line(root: Path, plan: Mapping[str, Any]) -> int:
    """Point to the plan's identity, never to an inferred total in its Markdown."""
    path = storage.inside_vault(root, plan["path"])
    pending = plan_transaction.previous_versions(root)
    data = storage.read_version(path, pending) if path in pending else storage.read_header(path)
    record, _ = storage.parse_record(path, data, kinds=("plan",), optional_scalars=PLAN_SCALARS)
    if record["id"] != plan["id"]:
        raise storage.ConflictError("Карточка плана изменилась. Повторите запрос.")
    # A closed snapshot may preserve a title different from the live header.
    field = "title" if record["title"] == plan["title"] else "id"
    return record["field_lines"][field]


def _task_counts(items: list[dict[str, Any]], *, include_exclusions: bool = False,
                 limit: int = 10, offset: int = 0) -> dict[str, Any]:
    """Count each selected task once, independent of how many OKR branches reference it."""
    seen: set[str] = set()
    statuses: Counter[str] = Counter()
    completed = ready = excluded = excluded_completed = missing = invalid = without_status = 0
    by_kind: dict[str, dict[str, int]] = {}
    selected: list[dict[str, Any]] = []
    for row in items:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        is_excluded = bool(row.get("exclusion") or row.get("excludedFromCalculation"))
        if is_excluded:
            if include_exclusions and offset <= excluded < offset + limit:
                detail = {k: row[k] for k in ("id", "title", "kind", "path", "exclusion", "completed",
                                               "snapshotLine", "missing", "excludedFromCalculation") if k in row}
                if "title" in detail:
                    brief.clip_fields(detail, ("title",))
                selected.append(detail)
            excluded += 1
        if row.get("missing"):
            missing += 1
            continue
        kind = row.get("kind")
        # A legacy snapshot may lack a kind. Do not silently classify it as a task.
        group = kind if kind in ("task", "milestone") else "unknown"
        counts = by_kind.setdefault(group, {"total": 0, "completed": 0})
        counts["total"] += 1
        status = row.get("status")
        if isinstance(status, str) and status.strip():
            statuses[status] += 1
        else:
            without_status += 1
        if storage.iso_date(row.get("completed")) is not None:
            completed += 1
            counts["completed"] += 1
            if is_excluded:
                excluded_completed += 1
        else:
            if row.get("completed"):
                invalid += 1
            if (row.get("readiness") or {}).get("value") in ("100", 100):
                ready += 1

    # Free-form statuses can be arbitrarily long or distinct on every task.
    visible = {key: count for key, count in statuses.most_common(12) if len(key) <= 128}
    duplicates = len(items) - len(seen)
    page: dict[str, Any] = {}
    if include_exclusions:
        end = offset + len(selected)
        page = {"excludedWork": {"items": selected, "offset": offset, "total": excluded,
                                 "truncated": end < excluded, **({"nextOffset": end} if end < excluded else {})}}
    return {
        "totalMatching": len(items), "uniqueTasks": len(seen),
        "completed": completed, "withoutCompleted": len(seen) - missing - completed,
        "readyWithoutCompleted": ready, "excluded": excluded,
        "excludedCompleted": excluded_completed, "byKind": by_kind, **page,
        "missing": missing, "duplicates": duplicates, "complete": not (missing or duplicates or invalid),
        **({"invalidCompleted": invalid} if invalid else {}),
        "taskStatuses": visible, "withoutStatus": without_status,
        **({"taskStatusesOmitted": len(statuses) - len(visible)} if len(visible) < len(statuses) else {}),
    }


def plan_summary(
    root: Path | str, plan_id: str | None = None, *,
    direction: str | None = None, objective_id: str | None = None,
    result_id: str | None = None, project_id: str | None = None,
    include_exclusions: bool = False, limit: int = 10, offset: int = 0,
) -> dict[str, Any]:
    """Aggregate the live or frozen board. Page only the optional list of distinct exclusions."""
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Укажите от 1 до 100 строк и неотрицательное смещение.")
    results = KeyResults(root)
    with storage.vault_lock(results.root, write=False):
        board = results.board(resolve_active_plan_id(results.root, plan_id))
        plan = board["plan"]
        line = _plan_line(results.root, plan)
    selectors = {"direction": direction, "objective_id": objective_id, "result_id": result_id, "project_id": project_id}
    _, items = filter_plan_scope(board["objectives"], board["items"],
                                 hierarchy_recorded=board["hierarchyRecorded"], **selectors)
    counts = _task_counts(items, include_exclusions=include_exclusions, limit=limit, offset=offset)
    # Missing cards have no project or direction. Their OKR membership is still
    # known, so only flag those which could belong to the requested selection.
    if direction is not None or project_id is not None:
        missing = [row for row in board["items"] if row.get("missing")]
        if missing:
            _, unknown = filter_plan_scope(
                board["objectives"], missing, direction=None, project_id=None,
                objective_id=objective_id, result_id=result_id,
            )
            if unknown:
                counts.update(complete=False, unresolvedMembership=len({row["id"] for row in unknown}))
    return {
        **{key: plan[key] for key in ("id", "title", "path", "revision", "status", "closedAt")},
        "line": line, "historical": board["historical"], "hierarchyRecorded": board["hierarchyRecorded"],
        "filters": {key: value for key, value in selectors.items() if value is not None},
        **counts,
    }
