"""Repair attribution on live promoted entries, preserving IDs and all previous revisions."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Mapping

from ...core import state_store, storage
from ...core.types import Record
from ...inbox.api import verified_desk_event
from ...projects import api as projects
from .common import validate_single_line


def _entry(root: Path, record: Record, entry_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    entries = projects.load_entries_state(root, record)
    _, rows, _ = projects.parse_layout(record, root=root, strict=True, state_entries=entries)
    found = [row for row, _, _ in rows if row.get("entryId") == entry_id]
    meta = entries.get(entry_id)
    if len(found) != 1 or not meta or meta.get("deleted"):
        raise storage.ConflictError("Запись отсутствует или неоднозначна. Проверьте рабочую карточку и архив.")
    row = found[0]
    if (row["text"] != meta.get("textSnapshot") or row["author"] != meta["author"]
            or row["updated"] != meta["updated"] or row["sources"] != meta["sources"]
            or meta["digest"] != projects.entry_digest(row["text"] + "\0" + meta["footer"])):
        raise storage.ConflictError("Формулировка или основание изменены вручную. Нужна отдельная сверка.")
    return row, entries


def _marker(project_path: Path, project: Record, direction_path: Path) -> str:
    return "Выделен проект " + storage.markdown_link(project["title"], project_path, direction_path.parent) + "."


def _promotion_marker(
    root: Path, path: Path, record: Record, direction_path: Path, direction: Record,
) -> str:
    _, rows, _ = projects.parse_layout(direction, root=root, strict=True)
    marker = _marker(path, record, direction_path)
    ids = [r["entryId"] for r, _, _ in rows if r["field"] == "event" and r["text"] == marker and r.get("entryId")]
    if len(ids) != 1:
        raise storage.ConflictError("Не найдено единственное событие выделения проекта в направлении.")
    event, _ = _entry(root, direction, ids[0])
    if (event["author"] not in ("manual", "system") or event["sources"] or event.get("acceptedByOwner")
            or (event.get("provenance") and event["provenance"]["projectId"] != record["id"])):
        raise storage.ConflictError("Проверьте происхождение события выделения проекта.")
    return str(ids[0])


def _promotion(
    root: Path, path: Path, record: Record, entry: dict[str, Any],
) -> dict[str, Any]:
    """Only recognize the exact generated link and an original, unreplaced brief."""
    if record["type"] == "direction" and entry["field"] == "event":
        matches = []
        for candidate in storage.inside_vault(root, "Projects").glob("*.md"):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            try:
                project = storage.read_record(candidate)
            except storage.UnmanagedMarkdown:
                continue
            if (project["type"] == "project" and project.get("direction") == record["id"]
                    and entry["text"] == _marker(candidate, project, path)):
                matches.append(project["id"])
        if len(matches) != 1:
            raise storage.ConflictError("Не удалось подтвердить связь события с выделенным проектом.")
        project_id, direction_id = matches[0], record["id"]
    elif record["type"] == "project" and entry["field"] == "brief" and record.get("direction"):
        project_id, direction_id = record["id"], str(record["direction"])
        direction_path, _, direction, _ = projects.load_stream_card(root, direction_id, kinds=("direction",))
        _promotion_marker(root, path, record, direction_path, direction)
        _, history = state_store.get_domain(root, "project", project_id, "briefHistory")
        if (not isinstance(history, list) or len(history) != 1 or not isinstance(history[0], dict)
                or history[0].get("after") != entry["text"] or history[0].get("before") is not None
                or history[0].get("updated") != entry["updated"] or history[0].get("actor") != "manual"
                or history[0].get("acceptedByOwner")):
            raise storage.ConflictError("Это не исходная сводка проекта или её изменили вручную.")
    else:
        raise storage.ConflictError("Укажите первую сводку проекта или событие о его выделении.")
    return {"operation": "promote_to_project", "projectId": project_id, "directionId": direction_id,
            "executedBy": "system", "corrected": True}


def _publish(
    root: Path, path: Path, record: Record, entries: dict[str, Any], entry_id: str, reason: str,
    updates: Mapping[str, Any], result: dict[str, Any],
) -> dict[str, Any]:
    kind, identifier = record["type"], record["id"]
    present, previous = state_store.get_domain(root, kind, identifier, "authorCorrections")
    if present and not isinstance(previous, list):
        raise storage.ConflictError("Журнал поправок авторства повреждён.")
    if not isinstance(previous, list):
        previous = []
    record_change = {**result, "reason": reason, "actor": "ai", "previousRevision": record["revision"],
                     "updated": datetime.now(timezone.utc).isoformat(),
                     "original": {k: entries[entry_id][k] for k in ("author", "updated", "digest")}}
    corrected = {**entries, entry_id: {**entries[entry_id], **updates}}
    projects.parse_layout(record, root=root, strict=True, state_entries=corrected)
    state_path, before, after = state_store.prepare_domains(
        root, kind, identifier, {"entries": corrected, "authorCorrections": [*previous, record_change]},
    )
    if state_store.effective_revision(root, kind, identifier, storage.read_record(path)["revision"],
                                      state_bytes=before) != record["revision"]:
        raise storage.ConflictError("Карточка изменилась во время восстановления.")
    storage.publish_transaction(root, [(state_path, before, after)])
    _, _, saved, _ = projects.load_stream_card(root, identifier)
    return {**result, "changed": True, "revision": saved["revision"]}


def _brief_sources(
    root: Path, record: Record, sources: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Keep Markdown line numbers stable. Bind only the requested citations to corroborated copies."""
    if not isinstance(sources, list) or not 1 <= len(sources) <= 8 or record["type"] != "project":
        raise ValueError("Для сводки укажите от одной до восьми цитат из скопированных событий проекта.")
    _, _, parent, _ = projects.load_stream_card(root, str(record["direction"]), kinds=("direction",))
    _, project_rows, _ = projects.parse_layout(record, root=root, strict=True)
    _, parent_rows, _ = projects.parse_layout(parent, root=root, strict=True)
    approved: list[dict[str, Any]] = []
    links: list[dict[str, str]] = []
    for source in sources:
        ref = dict(projects.verify_source(root, source))
        if ref["id"] == record["id"]:
            raise storage.ConflictError("Для сводки нужно независимое основание.")
        if ref in approved:
            continue
        candidates: list[dict[str, str]] = []
        key = (ref["id"], ref["line"], ref["quote"])
        for copy, _, _ in project_rows:
            if (copy["field"] != "event" or copy["manual"] or copy["author"] != "ai"
                    or not copy.get("entryId") or not any(s["quote"] == ref["quote"] for s in copy["sources"])):
                continue
            if key not in _identity(root, copy):
                continue
            bound = copy.get("provenance", {}).get("copiedFrom", {})
            for original, _, _ in parent_rows:
                if (original["field"] != "event" or original["manual"] or original["author"] != "ai"
                        or not original.get("entryId") or original["text"] != copy["text"]
                        or (bound and (bound.get("entryId") != original["entryId"]
                                       or bound.get("recordId") != parent["id"]))
                        or (original["date"] and copy["date"] and original["date"] != copy["date"])):
                    continue
                if key in _identity(root, original):
                    candidates.append({"entryId": copy["entryId"], "sourceEntryId": original["entryId"]})
        if len(candidates) != 1:
            raise storage.ConflictError("Для цитаты не подтверждена единственная копия события направления.")
        approved.append(ref)
        links.append(candidates[0])
    return approved, links


def correct_promotion_author(
    root: Path | str, record_id: str, entry_id: str, *, reason: str, sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Correct a specific legacy promotion using independent evidence supplied by the caller."""
    root = Path(root).resolve()
    reason = validate_single_line(reason, "Основание поправки")
    with storage.write_lock(root):
        path, _, record, _ = projects.load_stream_card(root, record_id)
        row, entries = _entry(root, record, entry_id)
        author = "ai" if row["field"] == "brief" else "system"
        result: dict[str, Any] = {"id": record_id, "entryId": entry_id, "path": path.relative_to(root).as_posix(),
                                  "before": row["author"], "after": author}
        extra: dict[str, Any] = {}
        if sources is not None:
            if row["field"] != "brief":
                raise ValueError("Дополнительные основания авторства допустимы только для сводки.")
            refs, copies = _brief_sources(root, record, sources)
            extra["sources"] = refs
            result.update(sources=refs, verifiedCopies=copies)
        if row.get("provenance") and row["author"] == author:
            if not extra or row["sources"] == extra["sources"]:
                return {**result, "changed": False, "revision": record["revision"]}
            if row["sources"] or row["manual"] or not row["provenance"].get("corrected") or not row.get("protected"):
                raise storage.ConflictError("Нельзя заменять уже привязанные основания сводки.")
        elif row["author"] != "manual" or row.get("acceptedByOwner") or row.get("provenance") or row["sources"]:
            raise storage.ConflictError("Сохраните ручное решение и действующее происхождение записи.")
        origin = _promotion(root, path, record, row)
        if extra:
            origin["verifiedCopies"] = result["verifiedCopies"]
        return _publish(root, path, record, entries, entry_id, reason,
                        {"author": author, "protected": True, "provenance": origin, **extra}, result)


def _identity(root: Path, row: dict[str, Any]) -> set[tuple[Any, ...]]:
    sources = [projects.verify_source(root, s, resolve=True) for s in row["sources"]]
    return {(s["id"], s["line"], s["quote"]) for s in sources}


def _closed_desk(
    root: Path, parent: Record, row: dict[str, Any], event_id: str, marker_id: str,
) -> dict[str, Any]:
    """close_desk removed the random entry ID. Bind to the surviving receipt ID without reopening it."""
    if row["field"] != "desk" or row["author"] != "ai" or row["manual"] or len(row["sources"]) != 1:
        raise storage.ConflictError("Укажите исходный пункт ИИ с единственным проверенным оригиналом.")
    source_id, line, quote = next(iter(_identity(root, row)))
    decision = verified_desk_event(root, parent["id"], event_id, source_id)
    if (decision["text"], decision["date"], decision["line"], decision["quote"]) != (
        row["text"], row["date"], line, quote
    ):
        raise storage.ConflictError("Пункт проекта не совпадает с исходным решением.")
    _, live, _ = projects.parse_layout(parent, root=root, strict=True)
    if any(item["field"] == "desk" and (item["text"] == row["text"] or any(
        (s["id"], s["line"], s["quote"]) == (source_id, line, quote) for s in item["sources"]
    )) for item, _, _ in live):
        raise storage.ConflictError("Пункт может быть открыт. Проверьте его и укажите действующий entryId.")
    return {"recordId": parent["id"], "eventId": event_id, "sourceId": source_id, "line": line,
            "closed": True, "promotionEntryId": marker_id, "signature": decision["signature"]}


def link_promotion_copy(
    root: Path | str, record_id: str, entry_id: str, source_entry_id: str, *, reason: str,
) -> dict[str, Any]:
    """Link a copy to a live entry or a closed desk's Inbox event without changing either card's text."""
    root = Path(root).resolve()
    reason = validate_single_line(reason, "Основание связи")
    with storage.write_lock(root):
        path, _, record, _ = projects.load_stream_card(root, record_id, kinds=("project",))
        row, entries = _entry(root, record, entry_id)
        direction_id = record.get("direction")
        if not direction_id or row["field"] not in ("event", "desk"):
            raise storage.ConflictError("Укажите запись проекта в направлении.")
        direction_path, _, parent, _ = projects.load_stream_card(root, direction_id, kinds=("direction",))
        marker_id = _promotion_marker(root, path, record, direction_path, parent)
        if re.fullmatch(r"[a-f0-9]{64}", source_entry_id):
            source = _closed_desk(root, parent, row, source_entry_id, marker_id)
        else:
            original, _ = _entry(root, parent, source_entry_id)
            if (row["manual"] or original["manual"] or row["field"] != original["field"]
                    or row["text"] != original["text"] or not row["sources"] or not original["sources"]
                    or (row["date"] and original["date"] and row["date"] != original["date"])):
                raise storage.ConflictError("У записей разные формулировки, решения, связи или даты.")
            a, b = _identity(root, row), _identity(root, original)
            if not (a <= b or b <= a):
                raise storage.ConflictError("Не совпадают основания событий.")
            source = {"recordId": direction_id, "entryId": source_entry_id}
        existing = row.get("provenance", {}).get("copiedFrom")
        result = {"id": record_id, "entryId": entry_id, "path": path.relative_to(root).as_posix(),
                  "before": existing, "after": source}
        if existing and all(existing.get(k) == v for k, v in source.items()):
            return {**result, "changed": False, "revision": record["revision"]}
        if row.get("provenance"):
            raise storage.ConflictError("Сохраните действующую связь записи.")
        origin = {"operation": "promote_to_project", "projectId": record_id, "directionId": direction_id,
                  "copiedFrom": source, "executedBy": "system", "corrected": True}
        return _publish(root, path, record, entries, entry_id, reason, {"provenance": origin}, result)
