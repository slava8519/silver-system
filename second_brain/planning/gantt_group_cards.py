"""Markdown for a named grouping of work within one plan."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator
from uuid import NAMESPACE_URL, uuid5

from ..core import brief, state_store, storage
from ..okr.api import KeyResults, metric_task_ids
from ..work.api import CardEntry, GroupEntry, PlanCards
from .gantt_core import read_entries
from .plan_tree_core import group_title, outline

GROUP_FIELDS = ("plan_id", "group_key")
GROUP_FOLDER = "Plans/Groups"
# Imported work journals also record regenerated summaries and administrative changes.
_JOURNAL_MAINTENANCE = {"сводка", "влияние пересчитано", "нагрузка применена", "правки возвращены"}


def _directory(plan_id: str) -> Path:
    # Imported record IDs are opaque and may contain filename punctuation.
    return Path(GROUP_FOLDER) / str(uuid5(NAMESPACE_URL, "second-brain/plan/" + plan_id))


def group_card_id(plan_id: str, key: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(["second-brain/gantt-group", plan_id, key], ensure_ascii=False)))


def iter_group_entries(planning: PlanCards, plan_entry: CardEntry) -> Iterator[tuple[str, CardEntry]]:
    plan_id = plan_entry[2]["id"]
    seen = set()
    for path in storage.iter_markdown_paths(planning.root, folders=(str(_directory(plan_id)),)):
        data = path.read_bytes()
        try:
            record, header = storage.parse_record(path, data, kinds=("gantt_group",), optional_scalars=GROUP_FIELDS)
        except storage.UnmanagedMarkdown:
            continue
        key = record.get("group_key")
        if not isinstance(key, str) or not key or record.get("plan_id") != plan_id or record["id"] != group_card_id(plan_id, key) or key in seen:
            raise storage.ConflictError(f"Проверьте идентификатор группы плана в {path.name}.")
        seen.add(key)
        state_store.apply_revision(planning.root, record)
        yield key, (path, data, record, header)


def group_entry(planning: PlanCards, plan_entry: CardEntry, identifier: str) -> GroupEntry:
    plan = plan_entry[2]
    board = KeyResults(planning.root).board(plan["id"])
    has_outside = identifier == "outside" and any(row["kind"] == "outside" for row in outline(board))
    title = group_title(identifier, board["items"], has_outside)
    for key, entry in iter_group_entries(planning, plan_entry):
        if key == identifier:
            return entry
    stable_id = group_card_id(plan["id"], identifier)
    path = storage.inside_vault(planning.root, _directory(plan["id"]) / (stable_id + ".md"))
    if path.exists():
        raise storage.ConflictError("Путь карточки группы занят другим файлом.")
    fields = {"type": "gantt_group", "schema_version": 1, "id": stable_id, "title": title,
              "plan_id": plan["id"], "group_key": identifier}
    origin = storage.markdown_link(plan["title"], plan_entry[0], path.parent)
    text = "---\n" + "".join(k + ": " + json.dumps(v, ensure_ascii=False) + "\n" for k, v in fields.items())
    text += "---\n\n# " + title + "\n\n" + origin + "\n"
    record, header = storage.parse_record(path, text.encode(), kinds=("gantt_group",), optional_scalars=GROUP_FIELDS)
    state_store.apply_revision(planning.root, record)
    return path, None, record, header


def row_tasks(root: Path, plan_id: str | None, kind: str, identifier: str) -> list[dict[str, Any]]:
    """Canonical task rows belonging to a plan grouping or an independent key result."""
    if not isinstance(identifier, str) or not identifier:
        raise ValueError("Укажите ID выбранной строки.")
    service = KeyResults(root)
    with storage.vault_lock(service.root, write=False):
        if plan_id is None:
            if kind != "key_result":
                raise ValueError("Укажите план для выбранной строки.")
            path, _, result, _ = service.standalone_entry(identifier)
            tasks = service.summarize(path, result, detailed=True)["tasks"]
            return [service.planning.task(task["id"]) for task in tasks if not task.get("missing")]
        rows = board_tasks(service.board(plan_id), kind, identifier)
        if kind == "initiative":
            points = metric_task_ids(root, plan_id)
            return [row for row in rows if row["id"] not in points]
        return rows


def initiative_work(board: dict[str, Any], identifier: str) -> list[dict[str, Any]]:
    """Follow plan-specific support links, stopping at every explicit initiative."""
    linked = {tid for goal in board["objectives"] for kr in goal["results"] for tid in kr["taskIds"]}
    if identifier not in linked:
        raise FileNotFoundError("Инициатива не входит в этот план.")
    children: dict[str, list[str]] = {}
    for row in board["items"]:
        if row.get("parentId") and row["id"] not in linked:
            children.setdefault(row["parentId"], []).append(row["id"])
    members: set[str] = set()
    stack = [identifier]
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in members:
                members.add(child)
                stack.append(child)
    return [row for row in board["items"] if row["id"] in members and not row.get("missing")]


def board_tasks(board: dict[str, Any], kind: str, identifier: str) -> list[dict[str, Any]]:
    """Reuse the active board across several row membership checks."""
    plan_id = board["plan"]["id"]
    if board["historical"]:
        raise ValueError("В закрытом плане доступны только события, сохранённые в снимке.")
    if kind == "initiative":
        return initiative_work(board, identifier)
    rows = board["items"]
    tree = outline(board)
    if kind == "group" and identifier != "outside":
        group_title(identifier, rows, False)
        field, value = identifier.split("/", 1)
        members = {r["id"] for r in rows if (r.get(field) or "") == value}
    elif kind == "plan" and identifier == plan_id:
        members = {r["id"] for r in rows}
    else:
        key = {"objective": "objective/" + identifier, "key_result": "result/" + identifier,
               "group": "outside" if identifier == "outside" else None}.get(kind)
        if not key or not any(item["key"] == key for item in tree):
            raise FileNotFoundError("Эта строка не входит в выбранный план.")
        descendants = {key}
        members = set()
        for item in tree:
            if item["parentKey"] in descendants:
                descendants.add(item["key"])
                if item["kind"] == "task" and not item.get("contextOnly"):
                    members.add(item["id"])
    return [row for row in rows if row["id"] in members and not row.get("missing")]


def work_events(root: Path, plan_id: str | None, kind: str, identifier: str, *, limit: int, offset: int) -> dict[str, Any]:
    """A bounded, attributed view of the work below a row, independent of its own journal."""
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        entries = []
        for row in row_tasks(root, plan_id, kind, identifier):
            path = storage.inside_vault(root, row["path"])
            record, _ = storage.parse_record(path, path.read_bytes(), kinds=("task",))
            state_store.apply_revision(root, record)
            if record["id"] != row["id"] or record["revision"] != row["revision"]:
                raise storage.ConflictError("Состав работ изменился. Обновите Гант.")
            events = read_entries(record["body"].splitlines(keepends=True), "latest", base=record["body_start"],
                              record=record, root=root)
            for event, _, _ in events:
                operation, separator, _ = event["text"].partition(" · ")
                if separator and operation.casefold() in _JOURNAL_MAINTENANCE:
                    continue
                entries.append({**event, "taskId": row["id"], "taskTitle": row["title"], "taskPath": row["path"]})
        entries.sort(key=lambda event: event.get("date") or "", reverse=True)
        return brief.page(entries, limit, offset)
