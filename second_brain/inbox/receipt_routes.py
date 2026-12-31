"""Attest an existing move between projects without replaying a receipt or writing either card."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core import state_store, storage
from ..core.api import UNSET, is_hex64
from ..core.project_layout import parse_layout
from ..project_records import api as records
from . import inbox_core
from .inbox_markers import match_stream_event, project_event_key


Row = dict[str, Any]


def _identifier(value: str) -> str:
    if not is_hex64(value):
        raise ValueError("Укажите полный идентификатор оригинала или события Inbox.")
    return value


def _decisions(root: Path, source: str) -> dict[str, list[Row]]:
    raw = inbox_core.receipt_bytes(inbox_core.receipt_path(root, source), source)
    if raw is None:
        raise FileNotFoundError("Квитанция оригинала не найдена.")
    if inbox_core.file_digest(inbox_core.original_path(root, source))[0] != source:
        raise storage.ConflictError("Оригинал изменился.")
    jobs, _ = inbox_core.read_journal(raw, source, root=root)
    decisions: dict[str, list[Row]] = {}
    for job in jobs.values():
        if not job["done"]:
            continue
        for index, step in job["steps"].items():
            if step["kind"] != "project_event":
                continue
            action = job["actions"][index]
            expected_key = project_event_key(
                source, action["line"], action["quote"], step["project"],
                fact_key=action["fact_key"] if "fact_key" in action else UNSET,
            )
            if (action.get("project") != step["project"] or action.get("visibility", "shared") != "shared"
                    or action.get("personal") or action.get("skip") or not action.get("direction")
                    or expected_key != step["eventId"]):
                raise storage.ConflictError("Не подтверждена исходная запись события Inbox.")
            decisions.setdefault(step["eventId"], []).append(action)
    return decisions


def _project(root: Path, identifier: str) -> tuple[str, list[Row]]:
    path, _, record, _ = records.load_stream_card(root, identifier, kinds=("project",))
    direction = record.get("direction")
    if not direction:
        raise storage.ConflictError("Сверьте направление проекта.")
    records.load_stream_card(root, direction, kinds=("direction",))
    _, rows, _ = parse_layout(record, root=root, strict=True)
    events = [row for row, _, _ in rows if row["field"] == "event"]
    warnings: list[str] = []
    events.extend(records.archived_events(root, path, record, warnings=warnings))
    if warnings:
        raise storage.ConflictError("Проверьте доступность всей истории проекта.")
    return direction, events


def _verified(
    root: Path, source: str, decisions: dict[str, list[Row]], event: str, card: str, entry: str,
) -> dict[str, str]:
    if len(decisions.get(event, [])) != 1:
        raise storage.ConflictError("Нужно единственное завершённое событие проекта из квитанции.")
    action = decisions[event][0]
    previous = action["project"]
    if previous == card:
        raise storage.ConflictError("Укажите другой проект с уже перенесённой записью.")
    text = action.get("text") or action["quote"]
    old_direction, original = _project(root, previous)
    if old_direction != action["direction"] or any(
        row["text"] == text or match_stream_event(row, source_id=source, line=action["line"], quote=action["quote"])
        for row in original
    ):
        raise storage.ConflictError("Проверьте прежний проект. Прежняя запись должна отсутствовать и в архиве.")
    direction, current = _project(root, card)
    matches = [
        row for row in current
        if match_stream_event(row, source_id=source, line=action["line"], quote=action["quote"], text=text)
    ]
    if (len(matches) != 1 or matches[0].get("entryId") != entry or matches[0].get("archiveId")
            or matches[0]["manual"] or matches[0]["author"] != "ai"
            or (action.get("date") and matches[0]["date"] != action["date"])):
        raise storage.ConflictError("Нужно точное совпадение ID, текста, даты и основания перенесённого события.")
    for ref in matches[0]["sources"]:
        records.verify_source(root, ref)
    return {"cardId": card, "entryId": entry, "direction": direction, "previousCardId": previous}


def _routes(root: Path, source: str) -> dict[str, Row]:
    present, routes = state_store.get_domain(root, "receipt", source, "routes")
    if not present:
        return {}
    if not isinstance(routes, dict) or not routes:
        raise storage.ConflictError("Проверьте журнал перенаправлений в квитанции.")
    return routes


def receipt_routes(root: Path | str, source_id: str) -> dict[str, dict[str, str]]:
    """Read verified destinations only. A stale destination must never restore the old one."""
    root = Path(root).resolve()
    routes = _routes(root, _identifier(source_id))
    if not routes:
        return {}
    decisions = _decisions(root, source_id)
    result = {}
    for event, item in routes.items():
        if (not isinstance(item, dict) or item.get("actor") != "ai"
                or not all(isinstance(item.get(k), str) and item[k].strip()
                           for k in ("cardId", "entryId", "updated", "reason"))):
            raise storage.ConflictError("Повреждена отметка о переносе события.")
        route = _verified(root, source_id, decisions, event, item["cardId"], item["entryId"])
        if (any(item.get(k) != v for k, v in route.items())
                or item.get("previousDirection") != decisions[event][0]["direction"]):
            raise storage.ConflictError("Проекты или направления не совпадают с проверенным переносом.")
        result[event] = route
    return result


def link_existing_route(
    root: Path | str, source_id: str, event_id: str, card_id: str, entry_id: str, reason: str,
) -> Row:
    """Acknowledge one reviewed reassignment. Preserve original actions, step IDs and addresses."""
    root = Path(root).resolve()
    _identifier(source_id)
    _identifier(event_id)
    if (not all(isinstance(s, str) and s.strip() and s.splitlines() == [s] and "\0" not in s
                for s in (card_id, entry_id, reason)) or len(reason) > 600):
        raise ValueError("Укажите проект, ID записи и основание переноса одной строкой до 600 символов.")
    with storage.write_lock(root):
        previous = receipt_routes(root, source_id)
        decisions = _decisions(root, source_id)
        route = _verified(root, source_id, decisions, event_id, card_id, entry_id)
        old = decisions[event_id][0]
        result = {"sourceId": source_id, "eventId": event_id, "entryId": entry_id, "id": card_id,
                  "path": inbox_core.receipt_path(root, source_id).relative_to(root).as_posix(),
                  "before": {"cardId": old["project"], "direction": old["direction"]}, "after": route}
        if event_id in previous:
            if previous[event_id] != route:
                raise storage.ConflictError("Сохраните прежнюю связь. Событие уже связано с другой карточкой.")
            return {**result, "changed": False}
        item = {**route, "previousDirection": old["direction"], "reason": reason, "actor": "ai",
                "updated": datetime.now(timezone.utc).isoformat()}
        routes = {**_routes(root, source_id), event_id: item}
        change = state_store.prepare_domains(root, "receipt", source_id, {"routes": routes})
        storage.publish_transaction(root, [change])
        return {**result, "changed": True}
