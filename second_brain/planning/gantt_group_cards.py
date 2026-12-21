"""Markdown for a named grouping of work within one plan."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from typing import Any, Iterator
from uuid import NAMESPACE_URL, uuid5

from ..core import brief, evidence, state_store, storage
from ..core.linked_facts import fact_id
from ..core.types import Record
from ..okr.api import KeyResults, metric_task_ids
from ..people.visibility_api import require_shared_sources
from ..project_records.api import resolve_event_source
from ..work.api import CardEntry, GroupEntry, PlanCards, group_title, outline
from .gantt_core import read_entries

GROUP_FIELDS = ("plan_id", "group_key")
GROUP_FOLDER = "Plans/Groups"
# Imported work journals also record regenerated summaries and administrative changes.
_JOURNAL_MAINTENANCE = {"сводка", "влияние пересчитано", "нагрузка применена", "правки возвращены"}


def _directory(plan_id: str) -> Path:
    # Imported record IDs are opaque and may contain filename punctuation.
    return Path(GROUP_FOLDER) / str(uuid5(NAMESPACE_URL, "second-brain/plan/" + plan_id))


def group_card_id(plan_id: str, key: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(["second-brain/gantt-group", plan_id, key], ensure_ascii=False)))


def read_saved_gantt_group(root: Path | str, group_id: str) -> dict[str, Any] | None:
    """Resolve an already-saved gantt_group card without creating any file on disk."""
    if not isinstance(group_id, str) or not group_id.strip() or group_id.splitlines() != [group_id] or "\x00" in group_id:
        raise ValueError("Укажите корректный ID группы плана.")
    vault_root = Path(root).resolve()
    pending = storage.previous_versions(vault_root)
    matches: list[tuple[Record, str, str]] = []
    for path in storage.versioned_paths(vault_root, (GROUP_FOLDER,), pending):
        if any(part.startswith(".") for part in path.relative_to(vault_root).parts):
            continue
        data = storage.read_version(path, pending)
        header = storage.read_header_from(BytesIO(data))
        if not storage.header_has(header, b"id:", group_id):
            continue
        try:
            record, _ = storage.parse_record(path, data, kinds=("gantt_group",), optional_scalars=GROUP_FIELDS)
        except storage.UnmanagedMarkdown:
            continue
        if record["id"] != group_id:
            continue
        plan_id = record.get("plan_id")
        group_key = record.get("group_key")
        if (
            not isinstance(plan_id, str) or not plan_id
            or not isinstance(group_key, str) or not group_key
            or record["id"] != group_card_id(plan_id, group_key)
        ):
            raise storage.ConflictError("invalid_scope")
        matches.append((record, plan_id, group_key))
    if len(matches) > 1:
        raise storage.ConflictError("invalid_scope")
    if not matches:
        return None
    record, plan_id, group_key = matches[0]
    state_store.apply_revision(vault_root, record)
    return {"id": group_id, "plan_id": plan_id, "group_key": group_key, "revision": record["revision"]}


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


def _task_events(root: Path, row: dict[str, Any]) -> Iterator[dict[str, Any]]:
    path = storage.inside_vault(root, row["path"])
    record, _ = storage.parse_record(path, path.read_bytes(), kinds=("task",))
    state_store.apply_revision(root, record)
    if record["id"] != row["id"] or record["revision"] != row["revision"]:
        raise storage.ConflictError("Состав работ изменился. Обновите Гант.")
    events = read_entries(record["body"].splitlines(keepends=True), "latest", base=record["body_start"],
                          record=record, root=root)
    records: dict[Path, Any] = {}
    for event, _, _ in events:
        operation, separator, _ = event["text"].partition(" · ")
        if separator and operation.casefold() in _JOURNAL_MAINTENANCE:
            continue
        item = {**event, "taskId": row["id"], "taskTitle": row["title"], "taskPath": row["path"]}
        link = fact_id(root, "task", row["id"], event)
        if link or any(evidence.is_original_path(ref["path"]) for ref in event["sources"]):
            item["sources"] = []
            for ref in event["sources"]:
                try:
                    item["sources"].append(dict(resolve_event_source(root, ref, records=records, bind_section=False)))
                except (OSError, ValueError):
                    link = None
                    item["sources"].append({"unavailable": True})
                    if evidence.is_original_path(ref["path"]):
                        # The quotation itself may be the prose or the date basis.
                        item.update(text="", sources=[{"unavailable": True}])
                        item.pop("dateEvidence", None)
                        item.pop("reportedEvidence", None)
                        break
        if link:
            item.update(factId=link, projectId=row.get("project"))
        yield item


def _work_fact(entries: list[dict[str, Any]]) -> dict[str, Any]:
    if len(entries) == 1:
        return entries[0]
    # Keep one ordinary event at the top level, independent of plan membership order.
    entries.sort(key=lambda item: item["taskId"])
    primary = entries[0]
    effects = []
    for item in entries:
        effect = {key: item[key] for key in ("taskId", "taskTitle", "taskPath", "projectId", "text")}
        effect["entryId"] = item["id"]
        # A later corroboration may have added evidence to only one task.
        if item["sources"] != primary["sources"]:
            effect["sources"] = item["sources"]
        effects.append(effect)
    return {**primary, "effects": effects}


def work_events(root: Path, plan_id: str | None, kind: str, identifier: str, *, limit: int, offset: int) -> dict[str, Any]:
    """Page the facts visible in this row, retaining every task-specific consequence."""
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        groups: list[list[dict[str, Any]]] = []
        linked: dict[tuple[str, str | None, str | None], list[dict[str, Any]]] = {}
        for row in row_tasks(root, plan_id, kind, identifier):
            with state_store.read_snapshot():
                for event in _task_events(root, row):
                    if "factId" in event:
                        key = (event["factId"], event["date"], event.get("reportedOn"))
                        if key in linked:
                            linked[key].append(event)
                            continue
                        linked[key] = [event]
                        groups.append(linked[key])
                    else:
                        groups.append([event])
        groups.sort(key=lambda group: (group[0].get("date") or "", group[0].get("factId", "")), reverse=True)
        page = brief.page(groups, limit, offset)
        require_shared_sources(root, [ref for group in page["items"] for event in group
                                      for ref in event["sources"] if ref.get("path")])
        page["items"] = [_work_fact(group) for group in page["items"]]
        return page
