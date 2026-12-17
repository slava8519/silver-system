"""Pure work-breakdown tree helpers, parent links, and Gantt group titles."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from ..core import state_store, storage
from ..core.markdown_sections import fenced_lines, has_marker
from .cycle_snapshots import closed_metadata
from .models import PlanReader

PARENT_MARKER = " <!-- brain-plan-parent: "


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


def outline(board: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One occurrence per branch. Repeated occurrences refer to the same task ID."""
    rows = {r["id"]: r for r in board["items"]}
    parents = {r["id"]: r["parentId"] for r in rows.values() if r.get("parentId") in rows}
    check_parents(parents)
    links: dict[str, set[str]] = {}
    goals = board["objectives"]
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
