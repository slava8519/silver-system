"""Promote direction desk items and events into a new project card."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import uuid

from ...core import evidence, storage
from ...projects import api as project_updates
from ...core.types import Record
from .common import (
    locate_managed_card,
    validate_bool,
    validate_revision,
    validate_single_line,
    validate_title,
    vault_root,
)


def _validate_promote_args(
    entry_ids: list[str] | None,
    desk_texts: list[str] | None,
    summary: str | None,
    project_start: str | None,
    due: str | None,
    request_id: str | None,
) -> str | None:
    if entry_ids is not None and (not isinstance(entry_ids, list) or not all(isinstance(v, str) and v.strip() for v in entry_ids)):
        raise ValueError("Параметр entry_ids должен быть списком непустых ID записей.")
    if desk_texts is not None and (not isinstance(desk_texts, list) or not all(isinstance(v, str) and v.strip() for v in desk_texts)):
        raise ValueError("Параметр desk_texts должен быть списком непустых формулировок «На столе».")
    validated_summary = project_updates.validate_entry_text(summary) if summary is not None else None
    storage.validate_project_dates("project", {}, {
        **({"project_start": project_start} if project_start is not None else {}),
        **({"due": due} if due is not None else {}),
    })
    if request_id is not None and (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128):
        raise ValueError("Некорректный идентификатор запроса.")
    return str(validated_summary) if validated_summary is not None else None


def _select_and_verify_entries(
    root: Path,
    dir_path: Path,
    dir_record: Record,
    entry_ids: list[str] | None,
    desk_texts: list[str] | None,
) -> tuple[
    list[tuple[dict[str, Any], list[dict[str, Any]]]],
    list[tuple[dict[str, Any], list[dict[str, Any]]]],
    list[str],
]:
    _, live_rows, _ = project_updates.parse_layout(dir_record, strict=True, root=root)
    live_entries = [row for row, _, _ in live_rows]
    live_by_id = {row["entryId"]: row for row in live_entries if row.get("entryId")}
    archived_by_id: dict[str, dict[str, Any]] | None = None

    selected_desk: list[dict[str, Any]] = []
    selected_events: list[dict[str, Any]] = []
    seen_keys: set[tuple[Any, ...]] = set()

    def _register(entry: dict[str, Any], *, from_live: bool) -> None:
        if entry.get("splitParts"):
            raise storage.ConflictError("Выберите отдельные части разделённого события для переноса в проект.")
        key: tuple[Any, ...] = (
            ("id", entry["entryId"])
            if entry.get("entryId")
            else ("text", entry["field"], entry["text"], entry.get("line"))
        )
        if key in seen_keys:
            return
        seen_keys.add(key)
        item = {**entry, "_from_live": from_live}
        if entry["field"] == "desk":
            selected_desk.append(item)
        elif entry["field"] == "event":
            selected_events.append(item)

    for eid in (entry_ids or []):
        eid = eid.strip()
        found = live_by_id.get(eid)
        if found is not None:
            _register(found, from_live=True)
            continue
        if archived_by_id is None:
            archived_by_id = {
                ev["entryId"]: ev
                for ev in project_updates.archived_events(root, dir_path, dir_record)
                if ev.get("entryId")
            }
        archived = archived_by_id.get(eid)
        if archived is None:
            raise FileNotFoundError(f"Запись {eid} не найдена в направлении.")
        _register(archived, from_live=False)

    live_desk = [row for row in live_entries if row["field"] == "desk"]
    for raw_text in (desk_texts or []):
        needle = raw_text.strip()
        found = next((row for row in live_desk if row["text"] == needle), None)
        if found is None:
            raise FileNotFoundError(f"Пункт «{needle}» не найден в разделе «На столе».")
        _register(found, from_live=True)

    warnings: list[str] = []

    def _verify_entry_sources(entry: dict[str, Any]) -> list[dict[str, Any]]:
        verified: list[dict[str, Any]] = []
        for src in entry.get("sources") or []:
            try:
                resolved = project_updates.verify_source(root, src, resolve=True)
                verified.append({"path": resolved["path"], "line": resolved["line"], "quote": resolved["quote"]})
            except (OSError, ValueError) as error:
                warnings.append(f"Источник {src.get('path', '?')}:{src.get('line', '?')} недоступен: {error}")
        return verified

    prepared_desk = [(entry, _verify_entry_sources(entry)) for entry in selected_desk]
    prepared_events = [(entry, _verify_entry_sources(entry)) for entry in selected_events]
    # Preserve chronological order when copying events onto the new project (oldest written first so newest lands on top).
    prepared_events.sort(key=lambda pair: (pair[0].get("date") or "", pair[0].get("line") or 0))
    return prepared_desk, prepared_events, warnings


def _copy_origin(origin: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    parent = {"recordId": origin["directionId"], "entryId": entry.get("entryId"),
              "line": entry["line"], "textDigest": project_updates.entry_digest(entry["text"])}
    if entry.get("archiveId"):
        parent["archiveId"] = entry["archiveId"]
    return {**origin, "copiedFrom": parent, "protected": bool(entry.get("protected") or entry.get("manual"))}


def _verified_inputs(
    root: Path, rows: list[tuple[dict[str, Any], list[dict[str, Any]]]], summary: str | None, author: str,
) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for item, refs in rows:
        if item.get("author") == "system":
            raise storage.ConflictError("Служебное событие выделения проекта нельзя переносить в другой проект.")
        if len(refs) != len(item["sources"]):
            raise storage.ConflictError("Проверьте отсутствующие основания записи перед выделением проекта.")
        if item.get("author") == "ai":
            try:
                if not refs:
                    raise ValueError("Нет подтверждающих цитат.")
                if item.get("date"):
                    evidence.require_event_date(item["date"], refs, item.get("dateEvidence"), root=root)
                if item.get("reportedOn"):
                    evidence.require_event_date(item["reportedOn"], refs, item.get("reportedEvidence"), root=root)
            except ValueError as error:
                raise storage.ConflictError("Проверьте основания записи ИИ перед выделением проекта.") from error
        if summary and author == "ai":
            for ref in refs:
                if ref not in sources and len(sources) < 8:
                    sources.append(ref)
    if summary and author == "ai" and not sources:
        raise storage.ConflictError("Для сводки ИИ выберите записи с подтверждёнными основаниями.")
    return sources


def _apply_promote_writes(
    root: Path,
    direction_id: str,
    dir_path: Path,
    dir_record: Record,
    title: str,
    *,
    summary: str | None,
    summary_author: str,
    summary_sources: list[dict[str, Any]],
    status: str | None,
    due: str | None,
    project_start: str | None,
    next_step: str | None,
    close_desk_items: bool,
    request_id: str | None,
    prepared_desk: list[tuple[dict[str, Any], list[dict[str, Any]]]],
    prepared_events: list[tuple[dict[str, Any], list[dict[str, Any]]]],
    warnings: list[str],
) -> dict[str, Any]:
    proj_path = storage.create(
        root, "project", title, body="", direction=direction_id,
        status=status, due=due, project_start=project_start, next_step=next_step,
        request_id=request_id,
    )
    proj_rec = storage.read_record(proj_path)
    proj_id = proj_rec["id"]
    proj_state = project_updates.read_updates(root, proj_id)
    proj_rev = proj_state["revision"]
    origin = {"operation": "promote_to_project", "directionId": direction_id, "projectId": proj_id,
              "initiatedBy": "owner" if summary_author == "manual" else "ai", "executedBy": "system"}

    if summary is not None:
        proj_state = project_updates.write_update(
            root, proj_id, field="brief", text=summary, actor=summary_author, revision=proj_rev,
            sources=summary_sources, promotion=origin,
        )
        proj_rev = proj_state["revision"]

    migrated_desk = 0
    for entry, verified_sources in prepared_desk:
        proj_state = project_updates.write_update(
            root, proj_id, field="desk", text=entry["text"], date=entry.get("date"),
            actor=entry["author"], promotion=_copy_origin(origin, entry), date_basis=entry.get("dateEvidence"),
            reported_on=entry.get("reportedOn"), reported_basis=entry.get("reportedEvidence"),
            sources=verified_sources,
            revision=proj_rev,
        )
        proj_rev = proj_state["revision"]
        migrated_desk += 1

    migrated_events = 0
    for entry, verified_sources in prepared_events:
        proj_state = project_updates.write_update(
            root, proj_id, field="event", text=entry["text"], date=entry.get("date"),
            actor=entry["author"], promotion=_copy_origin(origin, entry), date_basis=entry.get("dateEvidence"),
            reported_on=entry.get("reportedOn"), reported_basis=entry.get("reportedEvidence"),
            sources=verified_sources,
            revision=proj_rev,
        )
        proj_rev = proj_state["revision"]
        migrated_events += 1

    dir_rev = dir_record["revision"]
    closed_desk = 0
    if close_desk_items:
        for entry, _ in prepared_desk:
            if not entry.get("_from_live"):
                continue
            closed = project_updates.close_desk(
                root, direction_id, revision=dir_rev,
                entry_id=entry.get("entryId"),
                text=None if entry.get("entryId") else entry["text"],
                actor="manual", record_event=False,
            )
            dir_rev = closed["revision"]
            closed_desk += 1

    proj_link = storage.markdown_link(title, proj_path, dir_path.parent)
    dir_updated = project_updates.write_update(
        root, direction_id, field="event",
        text=f"Выделен проект {proj_link}.",
        actor="system", revision=dir_rev, promotion=origin,
    )
    return {
        "action": "promote_to_project",
        "dryRun": False,
        "directionId": direction_id,
        "directionRevision": dir_updated["revision"],
        "project": {
            "id": proj_id,
            "title": title,
            "path": proj_path.relative_to(root).as_posix(),
            "revision": proj_rev,
        },
        "migratedDeskCount": migrated_desk,
        "migratedEventCount": migrated_events,
        "closedDeskCount": closed_desk,
        **({"warnings": warnings} if warnings else {}),
    }


def promote_to_project(
    root: Path,
    direction_id: str,
    revision: str,
    title: str,
    *,
    entry_ids: list[str] | None = None,
    desk_texts: list[str] | None = None,
    summary: str | None = None,
    summary_author: str = "ai",
    status: str | None = None,
    due: str | None = None,
    project_start: str | None = None,
    next_step: str | None = None,
    close_desk_items: bool = True,
    dry_run: bool = False,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Create a project card under a direction from selected desk items and/or events with source verification."""
    root = vault_root(root)
    direction_id = validate_single_line(direction_id, "ID направления")
    revision = validate_revision(revision)
    title = validate_title(title)
    validate_bool(close_desk_items, "close_desk_items")
    validate_bool(dry_run, "dry_run")
    if summary_author not in ("manual", "ai"):
        raise ValueError("Укажите автора сводки ai или manual.")
    summary = _validate_promote_args(entry_ids, desk_texts, summary, project_start, due, request_id)

    lock = storage.vault_lock(root, write=False) if dry_run else storage.write_lock(root)
    with lock:
        if request_id is not None:
            candidate_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "second-brain/create/" + request_id))
            try:
                storage.find_record(root, candidate_id)
            except FileNotFoundError:
                pass
            else:
                raise storage.ConflictError("Идентификатор запроса уже использован для другой записи.")
        dir_path, _, dir_record, _ = locate_managed_card(root, direction_id)
        if dir_record["type"] != "direction":
            raise ValueError("Для выделения проекта укажите ID существующего направления.")
        if dir_record["revision"] != revision:
            raise storage.ConflictError(f"Направление изменилось. Перечитайте запись: {dir_path}")

        prepared_desk, prepared_events, warnings = _select_and_verify_entries(
            root, dir_path, dir_record, entry_ids, desk_texts
        )
        summary_sources = _verified_inputs(root, [*prepared_desk, *reversed(prepared_events)], summary, summary_author)
        preview: dict[str, Any] = {
            "action": "promote_to_project",
            "dryRun": dry_run,
            "directionId": direction_id,
            "directionTitle": dir_record["title"],
            "title": title,
            "summaryAuthor": summary_author if summary else None,
            "summarySources": len(summary_sources),
            "selectedDesk": [
                {"entryId": e.get("entryId"), "text": e["text"], "date": e.get("date"), "verifiedSources": len(srcs)}
                for e, srcs in prepared_desk
            ],
            "selectedEvents": [
                {"entryId": e.get("entryId"), "text": e["text"], "date": e.get("date"), "verifiedSources": len(srcs)}
                for e, srcs in prepared_events
            ],
            "closeDeskItems": close_desk_items,
            **({"warnings": warnings} if warnings else {}),
        }
        if dry_run:
            return preview

        return _apply_promote_writes(
            root,
            direction_id,
            dir_path,
            dir_record,
            title,
            summary=summary,
            summary_author=summary_author,
            summary_sources=summary_sources,
            status=status,
            due=due,
            project_start=project_start,
            next_step=next_step,
            close_desk_items=close_desk_items,
            request_id=request_id,
            prepared_desk=prepared_desk,
            prepared_events=prepared_events,
            warnings=warnings,
        )
