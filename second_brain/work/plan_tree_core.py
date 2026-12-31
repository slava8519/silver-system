"""Pure work-breakdown tree helpers, parent links, and Gantt group titles."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..core import state_store, storage
from ..core.markdown_sections import fenced_lines, has_marker
from .cycle_snapshots import closed_metadata
from .models import PlanReader

PARENT_MARKER = " <!-- brain-plan-parent: "
KR_KIND_BAND_ORDER: dict[str, int] = {
    "monthly_metric": 0,
    "quarterly_metric": 1,
    "deadline": 2,
}


def _is_cancelled_criterion(criterion: Mapping[str, Any]) -> bool:
    if criterion.get("excludedFromCalculation"):
        return True
    res = criterion.get("resolution")
    if isinstance(res, Mapping) and res.get("status") == "cancelled":
        return True
    res_hist = criterion.get("resolutionHistory")
    if isinstance(res_hist, Sequence) and not isinstance(res_hist, (str, bytes)) and res_hist:
        last = res_hist[-1]
        if isinstance(last, Mapping) and last.get("status") == "cancelled":
            return True
    return False


def effective_kr_kind(
    outcome: Mapping[str, Any] | None,
    criteria: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    kr: Mapping[str, Any] | None = None,
) -> str:
    """Deterministically classify a KR into monthly_metric, quarterly_metric, or deadline."""
    items = list(criteria.values()) if isinstance(criteria, Mapping) else list(criteria or ())
    active = [c for c in items if isinstance(c, Mapping) and not _is_cancelled_criterion(c)]
    mode = outcome.get("mode") if isinstance(outcome, Mapping) and outcome else None
    if mode in ("monthly_metric", "quarterly_metric", "deadline"):
        return str(mode)
    if mode == "metric":
        if any(c.get("period") == "month" and c.get("mode") == "every" for c in active):
            return "monthly_metric"
        return "quarterly_metric"
    if kr is not None and kr.get("krKind") in ("deadline", "monthly_metric", "quarterly_metric"):
        return str(kr["krKind"])
    has_due = bool(isinstance(outcome, Mapping) and (outcome.get("due") or outcome.get("dueMonth")))
    if any(c.get("period") == "month" and c.get("mode") == "every" for c in active):
        return "monthly_metric"
    if not has_due and ((kr is not None and kr.get("unit") is not None) or any(c.get("kind") == "numeric" for c in active)):
        return "quarterly_metric"
    return "deadline"


def sort_objective_results(
    results: Sequence[dict[str, Any]],
    result_order: Sequence[str] | None,
    *,
    effective_kind_fn: Callable[..., str] = effective_kr_kind,
) -> list[dict[str, Any]]:
    """Group one objective's KRs by krKind band and sort within each band by resultOrder."""
    rank = {str(kr_id): idx for idx, kr_id in enumerate(result_order or ())}
    fallback = len(rank)
    indexed = list(enumerate(results))
    indexed.sort(
        key=lambda pair: (
            KR_KIND_BAND_ORDER.get(
                str(effective_kind_fn(pair[1].get("outcome"), pair[1].get("criteria"), pair[1])),
                2,
            ),
            rank.get(str(pair[1].get("id", "")), fallback),
            pair[0],
        )
    )
    return [row for _, row in indexed]


def sort_plan_board(
    objectives: Sequence[dict[str, Any]],
    plan_order: Mapping[str, Any] | None,
    *,
    effective_kind_fn: Callable[..., str] = effective_kr_kind,
) -> list[dict[str, Any]]:
    """Sort objectives and KRs by planOrder when present; preserve legacy order untouched when absent."""
    if not isinstance(plan_order, Mapping):
        return list(objectives)
    obj_order = plan_order.get("objectiveOrder") or ()
    res_order_map = plan_order.get("resultOrder") or {}
    if not obj_order and not res_order_map:
        return list(objectives)
    obj_rank = {str(obj_id): idx for idx, obj_id in enumerate(obj_order)}
    fallback = len(obj_rank)
    indexed = list(enumerate(objectives))
    indexed.sort(key=lambda pair: (obj_rank.get(str(pair[1].get("id", "")), fallback), pair[0]))
    sorted_goals: list[dict[str, Any]] = []
    for _, goal in indexed:
        goal_id = str(goal.get("id", ""))
        sorted_goals.append({
            **goal,
            "results": sort_objective_results(
                goal.get("results", ()),
                res_order_map.get(goal_id) if isinstance(res_order_map, Mapping) else None,
                effective_kind_fn=effective_kind_fn,
            ),
        })
    return sorted_goals


def legacy_parent_links(body: str) -> dict[str, str]:
    parents: dict[str, str] = {}
    if PARENT_MARKER not in body:
        return parents
    lines = body.splitlines()
    fenced, _ = fenced_lines(lines, comments=True)
    for i, line in enumerate(lines):
        if i in fenced or not line.startswith("- ") or not has_marker(line, PARENT_MARKER):
            continue
        try:
            payload = line.rsplit(PARENT_MARKER, 1)[1]
            if not payload.endswith(" -->"):
                raise ValueError
            event = json.loads(payload[:-4])
            child, parent = event["child"], event["parent"]
            if not isinstance(child, str) or (parent is not None and not isinstance(parent, str)):
                raise ValueError
            if parent is None:
                parents.pop(child, None)
            else:
                parents[child] = parent
        except (ValueError, TypeError, KeyError) as error:
            raise ValueError("Проверьте запись вложенности в карточке плана.") from error
    return parents


def validate_state_parents(raw: object, location: str | Path) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise storage.ConflictError(f"Проверьте запись вложенности в файле состояния {location}.")
    parents: dict[str, str] = {}
    for child, parent in raw.items():
        if not isinstance(child, str) or not child.strip() or not isinstance(parent, str) or not parent.strip():
            raise storage.ConflictError(f"Проверьте запись вложенности в файле состояния {location}.")
        parents[child] = parent
    return parents


def parent_links(body: str, *, root: Path | None = None, plan_id: str | None = None) -> dict[str, str]:
    if root is not None and plan_id is not None:
        present, raw = state_store.get_domain(root, "plan", plan_id, "parents")
        if present:
            return validate_state_parents(raw, state_store.relative_path(root, "plan", plan_id))
    return legacy_parent_links(body)


def check_parents(parents: dict[str, str]) -> None:
    done = set()
    for start in parents:
        chain = set()
        cursor = start
        while cursor in parents and cursor not in done:
            if cursor in chain:
                raise ValueError("Связь замыкает цепочку родительских работ.")
            chain.add(cursor)
            cursor = parents[cursor]
        done.update(chain)


def attach_work(
    parents: dict[str, str], task_id: str, parent_id: str, initiatives: set[str] | None, *, milestone: bool,
) -> dict[str, str]:
    """Validate a new edge only. Existing chains remain readable and removable."""
    updated = {**parents, task_id: parent_id}
    check_parents(updated)
    if initiatives is not None:
        if task_id in initiatives:
            raise ValueError("Инициатива уже связана с КР. Её нельзя вложить в другую работу.")
        if milestone or (parent_id in parents and parent_id not in initiatives) or task_id in parents.values():
            raise ValueError("В плане OKR добавляйте работы непосредственно к инициативе, без следующего уровня.")
    return updated


def set_parent(planning: PlanReader, plan_id: str, task_id: str, parent_id: str | None, revision: str) -> dict[str, Any]:
    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{64}", revision):
        raise ValueError("Укажите прочитанную версию плана.")
    if not isinstance(task_id, str) or (parent_id is not None and not isinstance(parent_id, str)):
        raise ValueError("Укажите ID работы и родителя.")
    with storage.write_lock(planning.root):
        path, raw, record, header = planning.find("plan", plan_id)
        if closed_metadata(record):
            raise storage.ConflictError("Вложенность сохранена в закрытом плане.")
        members = {r["id"]: r for r in planning.plan_view(path, record)["items"]}
        child = members.get(task_id)
        parent = members.get(parent_id)
        if not child or child.get("missing") or (parent_id is not None and (not parent or parent.get("missing"))):
            raise ValueError("Выберите существующие работы этого плана.")
        parents = parent_links(record["body"], root=planning.root, plan_id=plan_id)
        if parents.get(task_id) != parent_id:
            if revision != record["revision"]:
                raise storage.ConflictError("План изменился. Перечитайте его перед изменением вложенности.")
            updated_parents = dict(parents)
            if parent_id is None:
                updated_parents.pop(task_id, None)
            else:
                updated_parents = attach_work(
                    parents, task_id, parent_id, planning.initiative_ids(plan_id),
                    milestone=members[parent_id]["kind"] == "milestone",
                )
            updated_parents = dict(sorted(updated_parents.items()))
            _, state_bytes = state_store.write_domain(planning.root, "plan", plan_id, "parents", updated_parents)
            revision = state_store.effective_revision(
                planning.root, "plan", plan_id, record["md_revision"], state_bytes=state_bytes
            )
        else:
            revision = record["revision"]
        return {"id": plan_id, "taskId": task_id, "parentId": parent_id, "revision": revision}


def group_title(identifier: str, rows: list[dict[str, Any]], has_outside: bool) -> str:
    if identifier == "outside" and has_outside:
        return "Другие работы плана"
    kind, separator, value = identifier.partition("/")
    if separator and kind in ("project", "direction"):
        for row in rows:
            if (row.get(kind) or "") == value:
                return row.get(kind + "Title") or ("Без проекта" if kind == "project" else "Без направления")
    raise FileNotFoundError("Такая группа не входит в план.")


def _readiness_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    progress = row.get("progress") or {}
    return {"readiness": progress.get("value"), "hasEstimates": progress.get("hasEstimates"),
            **{key: progress[key] for key in ("readinessBasis", "awaitingAcceptance", "childValue", "childHasEstimates")
               if key in progress}}


def outline(
    board: Mapping[str, Any],
    *,
    plan_order: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """One occurrence per branch. Repeated occurrences refer to the same task ID."""
    rows = {r["id"]: r for r in board["items"]}
    parents = {r["id"]: r["parentId"] for r in rows.values() if r.get("parentId") in rows}
    check_parents(parents)
    links: dict[str, set[str]] = {}
    order = plan_order if plan_order is not None else (
        board.get("planOrder")
        or (board.get("plan", {}).get("planOrder") if isinstance(board.get("plan"), Mapping) else None)
    )
    goals = sort_plan_board(
        list(board["objectives"]),
        order if isinstance(order, Mapping) else None,
    )
    for goal in goals:
        for result in goal["results"]:
            for task_id in result["taskIds"]:
                links.setdefault(task_id, set()).add(result["id"])
    branches: dict[str | None, list[str]] = {}
    for task_id in rows:
        ancestor = task_id
        while ancestor not in links and ancestor in parents:
            ancestor = parents[ancestor]
        for branch in links.get(ancestor, (None,)):
            branches.setdefault(branch, []).append(task_id)

    entries: list[dict[str, Any]] = []

    def append(
        key: str, kind: str, identifier: str | None, title: str, parent_key: str | None = None, level: int = 0,
        result_id: str | None = None,
    ) -> None:
        entries.append({"key": key, "kind": kind, "id": identifier, "title": title,
                        "parentKey": parent_key, "level": level, "resultId": result_id})

    def tasks(branch: str | None, root_key: str | None, level: int, exclusion: Mapping[str, Any] | None = None) -> None:
        ids = branches.get(branch, [])
        included = set(ids)
        contextual = set()
        for identifier in ids:
            parent = parents.get(identifier)
            while parent is not None and parent not in included:
                included.add(parent)
                contextual.add(parent)
                parent = parents.get(parent)
        children: dict[str | None, list[str]] = {}
        for identifier in rows:
            if identifier not in included:
                continue
            parent = parents.get(identifier)
            children.setdefault(parent if parent in included else None, []).append(identifier)
        stack = [(identifier, root_key, level) for identifier in reversed(children.get(None, []))]
        while stack:
            identifier, previous, depth = stack.pop()
            key = (branch or "outside") + "/task/" + identifier
            append(key, "task", identifier, rows[identifier].get("title") or identifier, previous, depth, branch)
            own = rows[identifier].get("exclusion")
            decision = own if own and own["kind"] in ("task", "group") else exclusion or own
            if decision:
                entries[-1]["exclusion"] = decision
            entries[-1].update(contextOnly=identifier in contextual, linkedToResult=branch in links.get(identifier, ()))
            stack.extend((child, key, depth + 1) for child in reversed(children.get(identifier, [])))

    for goal in goals:
        goal_key = "objective/" + goal["id"]
        append(goal_key, "objective", goal["id"], goal["title"])
        if goal.get("exclusion"):
            entries[-1]["exclusion"] = goal["exclusion"]
        entries[-1].update(_readiness_fields(goal))
        for kr in goal["results"]:
            key = "result/" + kr["id"]
            append(key, "result", kr["id"], kr["title"], goal_key, 1, kr["id"])
            exclusion = kr.get("exclusion") or goal.get("exclusion")
            if exclusion:
                entries[-1]["exclusion"] = exclusion
            entries[-1].update(_readiness_fields(kr))
            tasks(kr["id"], key, 2, exclusion)
    if branches.get(None):
        if goals:
            append("outside", "outside", None, "Другие работы плана")
            decision = next((e for e in board.get("plan", {}).get("exclusions", ())
                             if (e["kind"], e["id"]) == ("group", "outside")), None)
            if decision:
                entries[-1]["exclusion"] = decision
        tasks(None, "outside" if goals else None, 1 if goals else 0)
    return entries
