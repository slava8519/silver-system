"""Source-backed brief, desk, and event streams in direction and project Markdown cards."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Iterator, Mapping, Sequence

from ..people.visibility_api import require_shared_sources, resolve_event_source as resolve_event_source
from ..core.types import EvidenceRef, Record
from ..core import archive_reader, evidence, state_store, storage
from ..core.markdown_sections import FENCE, fenced_lines
from ..core.entry_dates import validate_due
from ..core.project_layout import (
    SECTION_HEADINGS, HISTORY_MARKER, SECTION_END_MARKER, MAX_STREAM_SOURCES, parse_layout,
    make_entry_row, scan_sections, projection, validate_entries,
)
from .event_coverage import EventCoverage
from .project_render import StreamEdit


_STREAM_KINDS = ("project", "direction")


def load_entries_state(root: Path, record: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    present, raw = state_store.get_domain(root, record.get("type", ""), record.get("id"), "entries")
    if present:
        return dict(validate_entries(raw))
    return {}


def validate_brief_history(entries: object) -> list[dict[str, Any]]:
    if not isinstance(entries, list):
        raise ValueError("Проверьте историю сводки в структурированном состоянии.")
    result = []
    for item in entries:
        if (not isinstance(item, dict)
                or not isinstance(item.get("after"), str)
                or item.get("actor") not in ("ai", "manual")
                or not isinstance(item.get("updated"), str)):
            raise ValueError("Проверьте запись истории сводки в структурированном состоянии.")
        previous = item.get("before")
        if previous is not None:
            if (not isinstance(previous, dict)
                    or not isinstance(previous.get("text"), str)
                    or previous.get("author") not in ("ai", "manual")
                    or not isinstance(previous.get("sources"), list)):
                raise ValueError("Проверьте прежнюю версию в истории сводки.")
        if "acceptedByOwner" in item and type(item["acceptedByOwner"]) is not bool:
            raise ValueError("Проверьте отметку согласия владельца в истории сводки.")
        if "acceptedManualRevision" in item and not isinstance(item["acceptedManualRevision"], str):
            raise ValueError("Проверьте ревизию согласования в истории сводки.")
        result.append(item)
    return result


def brief_history(
    root: Path, record: Mapping[str, Any], *, lines: Sequence[str] | None = None, hidden: set[int] | None = None,
) -> list[dict[str, Any]]:
    present, raw = state_store.get_domain(root, record.get("type", ""), record.get("id"), "briefHistory")
    if present:
        return validate_brief_history(raw)
    return []


def has_brief_history(
    root: Path, record: Mapping[str, Any], *, lines: Sequence[str] | None = None, hidden: set[int] | None = None,
) -> bool:
    present, raw = state_store.get_domain(root, record.get("type", ""), record.get("id"), "briefHistory")
    if present:
        return bool(validate_brief_history(raw))
    return False


def next_brief_history(root: Path, record: Mapping[str, Any], change: dict[str, Any]) -> list[dict[str, Any]]:
    existing = list(brief_history(root, record))
    existing.append(change)
    return existing


def verify_source(root: Path, item: object, *, resolve: bool = False) -> EvidenceRef:
    if not isinstance(item, dict) or not isinstance(item.get("path"), str):
        raise ValueError("Укажите путь, строку и цитату источника проекта.")
    if resolve:
        return resolve_event_source(root, item)
    if not isinstance(item.get("quote"), str) or not item["quote"].strip():
        raise ValueError("Укажите точную цитату источника.")
    source, _ = evidence.verify_source_line(root, item, allow_originals=True, bind_section=True)
    require_shared_sources(root, [source])
    return source


def _sources(root: Path, values: object, actor: str, *, inherited: bool = False) -> list[EvidenceRef]:
    limit = MAX_STREAM_SOURCES if inherited else 8
    if not isinstance(values, list) or len(values) > limit or (actor == "ai" and not values):
        if inherited:
            raise ValueError(f"Для переноса записи ИИ нужны от 1 до {limit} цитат источников.")
        raise ValueError("Для записи ИИ укажите от одной до восьми цитат источников.")
    verified = []
    for value in values:
        source = verify_source(root, value)
        if source not in verified:
            verified.append(source)
    return verified


def current_brief(entries: Sequence[tuple[dict[str, Any], int, int]]) -> dict[str, Any] | None:
    summaries = [entry for entry, _, _ in entries if entry["field"] == "brief"]
    if len(summaries) > 1:
        # Several hand-written paragraphs are one owner-authored summary.
        first, last = summaries[0], summaries[-1]
        return make_entry_row("\n\n".join(s["text"] for s in summaries), "brief", first["line"], last["end"])
    return next(iter(summaries), None)


_FIELD_CHANGES_HEADING = "## Изменения полей"


def append_field_change(body: str, entry: str, newline: str) -> str:
    """Keep the Inbox field journal outside hand-written project sections and fenced examples."""
    lines = body.splitlines(keepends=True)
    _, insert = fenced_lines(lines, comments=True)
    plain_head = [s.rstrip("\r\n") for s in lines[:insert]]
    headings, code_head, visible = scan_sections(plain_head)
    # If ## Изменения полей already exists, append at the end of that section.
    fc_indices = [i for i, line in visible.items() if line == _FIELD_CHANGES_HEADING]
    if len(fc_indices) == 1:
        fc_start = fc_indices[0] + 1
        fc_end = next(
            (i for i in range(fc_start, len(plain_head)) if i not in code_head and plain_head[i].startswith(("# ", "## "))),
            insert,
        )
        pos = fc_end
        while pos > fc_start and not lines[pos - 1].strip():
            pos -= 1
        if pos and not lines[pos - 1].endswith(("\r", "\n")):
            lines[pos - 1] += newline
        prefix = newline if pos == fc_start else ""
        lines.insert(pos, prefix + entry + newline)
        return "".join(lines)
    active = False
    for i, line in visible.items():
        if line.startswith(("# ", "## ")):
            active = i in headings.values()
        elif line == SECTION_END_MARKER or line.startswith(HISTORY_MARKER):
            active = False
    prefix = ""
    if insert and not lines[insert - 1].endswith(("\r", "\n")):
        prefix = newline
    if active:
        lines.insert(insert, prefix + newline + _FIELD_CHANGES_HEADING + newline + newline + entry + newline)
    else:
        lines.insert(insert, prefix + newline + entry + newline)
    return "".join(lines)


def _archive_period_overlaps(filename: str, start: str | None, end: str | None) -> bool:
    if not start and not end:
        return True
    prefix = filename[:7]
    if len(prefix) == 7 and prefix[4] == "-":
        year = prefix[:4]
        if year.isdigit():
            if prefix[5] == "Q" and prefix[6] in "1234":
                quarter = int(prefix[6])
                p_start = f"{year}-{(quarter - 1) * 3 + 1:02d}-01"
                p_end = f"{year}-{quarter * 3:02d}-31"
            elif prefix[5:7].isdigit():
                p_start = f"{prefix}-01"
                p_end = f"{prefix}-31"
            else:
                return True
            return (not start or p_end >= start) and (not end or p_start <= end)
    return True


def archived_events(
    root: Path, path: Path, record: Mapping[str, Any], *, warnings: list[str] | None = None,
    start: str | None = None, end: str | None = None,
) -> Iterator[dict[str, Any]]:
    for archived_path, part in archive_reader.parts(root, path, record, warnings=warnings):
        if not _archive_period_overlaps(archived_path.name, start, end):
            continue
        relative = archived_path.relative_to(root).as_posix()
        entries, _ = projection(part, root=root)
        for entry in entries:
            if entry["field"] == "event":
                yield {**entry, "path": relative, "archiveId": part["id"]}


def read_record_updates(
    root: Path, path: Path, record: Record, limit: int = 5, offset: int = 0, *, start: str | None = None,
    end: str | None = None, include_archived: bool = True,
    accept_entry: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    start = validate_due(start)
    end = validate_due(end)
    if start and end and start > end:
        raise ValueError("Дата начала периода позже даты окончания.")
    warnings: list[str] = []
    _, entries, _ = parse_layout(record, warnings=warnings, root=root)
    summary = current_brief(entries)
    desk_items = [entry for entry, _, _ in entries if entry["field"] == "desk" and entry["text"]]
    events = [entry for entry, _, _ in entries if entry["field"] == "event" and entry["text"]]
    if record["type"] == "direction":
        archives = [{"path": rel, "period": Path(rel).name[:7], "quarter": Path(rel).name[:7]}
                    for rel in archive_reader.pointers(record, root=root)]
    else:
        archives = [{"path": rel, "quarter": Path(rel).name[:7]} for rel in archive_reader.pointers(record, root=root)]
    if include_archived and archives:
        events.extend(archived_events(root, path, record, warnings=warnings, start=start, end=end))
    if accept_entry is not None:
        if summary and not accept_entry(summary):
            summary = None
        desk_items = [item for item in desk_items if accept_entry(item)]
        events = [event for event in events if accept_entry(event)]
    coverage = EventCoverage(limit, offset, include_archived)
    coverage.collect(events, record["id"], path.relative_to(root).as_posix(), start, end)
    if start or end:
        events = [event for event in events if not event.get("splitParts") and event["date"] and (not start or start <= event["date"])
                  and (not end or event["date"] <= end)]
    # New entries are inserted at the start of the section. A stable sort keeps
    # entry order for two events on the same date, including two undated events.
    events.sort(key=lambda event: event["date"] or "", reverse=True)

    records: dict[Path, Any] = {}

    def resolved(entry: Mapping[str, Any]) -> dict[str, Any]:
        sources = []
        hidden = False
        for item in entry["sources"]:
            try:
                sources.append({**resolve_event_source(root, item, records=records), "available": True})
            except (ValueError, OSError) as error:
                original = evidence.is_original_path(item["path"])
                hidden |= original
                keys = ("path", "line", "id", "ref") if original else ("path", "line", "quote")
                unavailable = {k: item[k] for k in keys}
                if item.get("section") and isinstance(error, storage.ConflictError):
                    unavailable["reviewRecordId"] = item["id"]
                sources.append({**unavailable, "available": False})
        if hidden:
            # Text, date evidence and provenance can repeat the restricted excerpt.
            safe = ("field", "line", "end", "entryId", "path", "archiveId", "author", "manual",
                    "updated", "protected", "acceptedByOwner", "date", "reportedOn", "splitParts", "splitFrom")
            return {**{k: entry[k] for k in safe if k in entry}, "text": "[…]", "sources": sources}
        return {**entry, "sources": sources}

    # Several paragraphs form one manual brief. Check each before combining their text.
    if summary and not summary["sources"]:
        paragraphs = [resolved(row)["text"] for row, _, _ in entries if row["field"] == "brief"]
        if len(paragraphs) > 1:
            summary = {**summary, "text": "\n\n".join(paragraphs)}
    state_store.apply_revision(root, record)
    result = {
        **coverage.result(int(bool(warnings))),
        **({"archives": archives} if archives else {}),
        "id": record["id"], "type": record["type"],
        "path": path.relative_to(root).as_posix(), "revision": record["revision"],
        "brief": resolved(summary) if summary and summary["text"] else None,
        "desk": [resolved(item) for item in desk_items],
        "deskTotal": len(desk_items),
        "events": [resolved(e) for e in events[offset:offset+limit]], "total": len(events),
        "offset": offset, "truncated": offset+limit < len(events),
        **({"warnings": warnings} if warnings else {}),
    }
    return result


def load_stream_card(
    root: Path, identifier: str, *, kinds: Collection[str] = _STREAM_KINDS,
) -> tuple[Path, bytes, Record, bytes]:
    path = storage.find_record(root, identifier)
    before = path.read_bytes()
    record, header = storage.parse_record(path, before)
    if record["type"] not in kinds or record["id"] != identifier:
        raise ValueError("Укажите ID существующего проекта или направления.")
    state_store.apply_revision(root, record)
    return path, before, record, header


def _project(root: Path, identifier: str) -> tuple[Path, bytes, Record, bytes]:
    return load_stream_card(root, identifier)


def read_updates(
    root: Path | str, card_id: str, limit: int = 5, offset: int = 0, *, start: str | None = None,
    end: str | None = None, include_archived: bool = True,
) -> dict[str, Any]:
    root = Path(root).resolve()
    with storage.vault_lock(root, write=False):
        path, _, record, _ = load_stream_card(root, card_id)
        return read_record_updates(root, path, record, limit, offset, start=start, end=end,
                                   include_archived=include_archived)


def validate_entry_text(value: object) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 2400
            or value.splitlines() != [value] or "\0" in value
            or value.strip().startswith(("# ", "## ")) or FENCE.match(value.strip()) or "<!--" in value):
        raise ValueError("Введите одну фразу до 2400 символов без служебной разметки.")
    return value.strip()


def _same(
    root: Path, entry: Mapping[str, Any], text: str, actor: str, date: str | None,
    sources: Sequence[Mapping[str, Any]],
) -> bool:
    def keys(items: Iterable[Mapping[str, Any]]) -> set[tuple[evidence.SourceIdentity, str]]:
        return {(evidence.source_identity(s), s.get("section", "").partition(".")[0]) for s in items}
    if (entry["text"], entry["author"], entry["date"]) != (text, actor, date):
        return False
    wanted = keys(sources)
    if keys(entry["sources"]) == wanted:
        return True
    # Re-resolve the old citation before recording an apparent source change:
    # its heading may have been renamed, or its line moved into an archive.
    try:
        resolved = [verify_source(root, item, resolve=True) for item in entry["sources"]]
        return keys(verify_source(root, item) for item in resolved) == wanted
    except (OSError, ValueError):
        return False


def _already_saved(edit: StreamEdit, entries: Sequence[dict[str, Any]], text: str) -> bool:
    for entry in entries:
        if _same(edit.root, entry, text, edit.actor, edit.date, edit.sources):
            if edit.reported_on and entry.get("reportedOn") != edit.reported_on:
                raise storage.ConflictError("Для сохранённого события уточните дату сообщения через историю.")
            return True
    return False


def _check_independent_sources(
    root: Path, path: Path, record: Mapping[str, Any], sources: Sequence[Mapping[str, Any]],
    entries: Sequence[tuple[dict[str, Any], int, int]], hidden: set[int],
) -> None:
    for source in sources:
        line = source["line"]
        self_reference = source["id"] == record["id"] and (line in hidden or any(
            row["line"] <= line <= row["end"] for row, _, _ in entries))
        if archive_reader.archive_path(source["path"]) and Path(source["path"]).parent.name == archive_reader.owner_folder(record["id"]):
            part = archive_reader.read_path(root, source["path"], owner=(path, record))
            self_reference = any(span["section"] == "Последнее" and
                                 span["archiveStart"] <= line <= span["archiveStart"] + span["end"] - span["start"]
                                 for span in part["archiveOrigin"]["ranges"])
        if self_reference:
            raise ValueError("Для записи нужно независимое основание. Сошлитесь на исходное решение или заметку.")


def _summary_status(
    edit: StreamEdit, record: Mapping[str, Any], summary: str, current: dict[str, Any] | None,
    events: Sequence[dict[str, Any]], *, ambiguous: bool, hidden: set[int], inbox: bool,
) -> str:
    protected = ((current["manual"] or current.get("protected")) if current else
                 has_brief_history(edit.root, record, lines=record["body"].splitlines(), hidden=hidden))
    if edit.accepted and not protected:
        raise storage.ConflictError("У этой сводки нет ручной правки для согласования.")
    if ambiguous or (edit.actor == "ai" and protected and not edit.accepted):
        if not inbox:
            raise storage.ConflictError("Сверьте ручную формулировку и единственный раздел «Коротко» в карточке.")
        return "manual_preserved"
    newest = max((e["date"] for e in events if e["date"]), default=None)
    if inbox and current and newest and (edit.date or "") < newest:
        return "older_event"
    if current and (not edit.owner_question or current.get("acceptedByOwner")) and _same(
            edit.root, current, summary, edit.actor, edit.date, edit.sources):
        return "unchanged"
    return "updated"


def _validate_promotion(
    root: Path, path: Path, record: Mapping[str, Any], promotion: Mapping[str, Any], actor: str, text: str | None,
) -> None:
    if promotion.get("operation") != "promote_to_project" or promotion.get("executedBy") != "system":
        raise ValueError("Укажите основание выделения проекта.")
    if actor != "system":
        if (record["type"] != "project" or promotion.get("projectId") != record["id"]
                or promotion.get("directionId") != record.get("direction")):
            raise ValueError("Сверьте направление и проект для переноса записи.")
        return
    if (record["type"] != "direction" or promotion.get("directionId") != record["id"]
            or not isinstance(promotion.get("projectId"), str) or promotion.get("copiedFrom")):
        raise ValueError("Служебное событие должно относиться к направлению выделенного проекта.")
    project_path = storage.find_record(root, promotion["projectId"])
    project = storage.read_record(project_path)
    if (project["type"] != "project" or project.get("direction") != record["id"]
            or text != "Выделен проект " + storage.markdown_link(project["title"], project_path, path.parent) + "."):
        raise ValueError("Служебное событие не соответствует выделенному проекту.")


def apply_changes(
    root: Path, path: Path, record: Mapping[str, Any], *, actor: str, sources: Sequence[Mapping[str, Any]],
    date: str | None = None, text: str | None = None, summary: str | None = None,
    desk: str | None = None, inbox: bool = False, accepted: bool = False, owner_question: str | None = None,
    promotion: Mapping[str, Any] | None = None,
    date_basis: Mapping[str, Any] | None = None,
    reported_on: str | None = None, reported_basis: Mapping[str, Any] | None = None,
    distinct: bool = False,
) -> tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]:
    system_event = (actor == "system" and promotion is not None and text is not None
                    and not sources and date is None and summary is None and desk is None)
    if (actor not in ("ai", "manual") and not system_event) or (text is None and summary is None and desk is None):
        raise ValueError("Укажите событие, пункт «На столе» или сводку и автора записи.")
    inherited = False
    if promotion is not None:
        _validate_promotion(root, path, record, promotion, actor, text)
        origin = promotion.get("copiedFrom")
        inherited = (actor == "ai" and summary is None and isinstance(origin, Mapping)
                     and origin.get("recordId") == record.get("direction") and bool(origin.get("entryId")))
    return _apply_verified_changes(
        root, path, record, actor=actor, sources=_sources(root, sources, actor, inherited=inherited),
        date=date, text=text, summary=summary, desk=desk, inbox=inbox, accepted=accepted, owner_question=owner_question,
        promotion=promotion, date_basis=date_basis, reported_on=reported_on, reported_basis=reported_basis, distinct=distinct,
    )


def _apply_verified_changes(
    root: Path, path: Path, record: Mapping[str, Any], *, actor: str, sources: Sequence[Mapping[str, Any]],
    date: str | None = None, text: str | None = None, summary: str | None = None, desk: str | None = None,
    inbox: bool = False, accepted: bool = False, owner_question: str | None = None, promotion: Mapping[str, Any] | None = None,
    date_basis: Mapping[str, Any] | None = None, reported_on: str | None = None, reported_basis: Mapping[str, Any] | None = None,
    distinct: bool = False, desk_action: str | None = None,
) -> tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]:
    if desk_action is not None and (desk_action != "closed" or text is None):
        raise ValueError("Отметка deskAction=\"closed\" допустима только для события закрытия пункта «На столе».")
    date = validate_due(date)
    if date and actor == "ai":
        evidence.require_event_date(date, sources, date_basis, root=root)
    reported_on = validate_due(reported_on)
    if reported_on:
        if text is None and desk is None:
            raise ValueError("Укажите запись, к которой относится дата сообщения.")
        evidence.require_event_date(reported_on, sources, reported_basis, root=root)
    elif reported_basis is not None:
        raise ValueError("Для основания сообщения нужна дата сообщения.")
    entries_state = load_entries_state(root, record)
    sections, entries, hidden = parse_layout(record, strict=True, root=root, state_entries=entries_state)
    _check_independent_sources(root, path, record, sources, entries, hidden)
    body = record["body"]
    newline = "\r\n" if "\r\n" in body or (not body and storage.header_newline(path.read_bytes()) == "\r\n") else "\n"
    current = current_brief(entries)
    desk_entries = [entry for entry, _, _ in entries if entry["field"] == "desk"]
    events = [entry for entry, _, _ in entries if entry["field"] == "event"]
    events.extend(archived_events(root, path, record))
    status = "unchanged"
    stamp = datetime.now(timezone.utc).isoformat()
    edit = StreamEdit(root, path, actor, date, sources, accepted, stamp, newline, promotion, date_basis,
                      reported_on, reported_basis, owner_question)
    changes = {}
    if summary is not None:
        summary = validate_entry_text(summary)
        status = _summary_status(edit, record, summary, current, events, hidden=hidden, inbox=inbox,
                                 ambiguous="brief" in sections and sections["brief"] is None)
        if status == "updated":
            changes["brief"] = summary
    if desk is not None:
        desk = validate_entry_text(desk)
        if "desk" in sections and sections["desk"] is None:
            raise storage.ConflictError("В карточке несколько разделов «На столе». Уточните заголовки в Markdown.")
        if promotion or not _already_saved(edit, desk_entries, desk):
            changes["desk"] = desk
    if text is not None:
        text = validate_entry_text(text)
        if "event" in sections and sections["event"] is None:
            raise storage.ConflictError("В карточке несколько разделов «Последнее». Уточните заголовки в Markdown.")
        if promotion or distinct or not _already_saved(edit, events, text):
            changes["event"] = text
    if not changes:
        return body, status, None, None

    body, next_entries = edit.render(record, changes, sections, entries, entries_state)
    if desk_action is not None:
        for eid, meta in next_entries.items():
            if eid not in entries_state and meta.get("field") == "event":
                next_entries[eid] = {**meta, "deskAction": desk_action}
    brief_change: dict[str, Any] | None = None
    if "brief" in changes:
        previous = None if not current else {k: current[k] for k in (
            "text", "author", "sources", "date", "protected", "provenance", "acceptedByOwner", "dateEvidence"
        ) if k in current}
        brief_change = {"before": previous, "after": summary, "actor": actor, "updated": stamp}
        if promotion:
            brief_change.update(provenance=dict(promotion), protected=True)
        if owner_question:
            brief_change.update(acceptedByOwner=True, ownerQuestion=owner_question)
        if accepted:
            brief_change.update(acceptedByOwner=True, acceptedManualRevision=record["revision"])
    return body, status, brief_change, next_entries


def prepare_inbox_update(
    root: Path, path: Path, record: Mapping[str, Any], *, source: Mapping[str, Any], date: str | None = None,
    text: str | None = None, summary: str | None = None, desk: str | None = None,
    additional_sources: Sequence[Mapping[str, Any]] = (), date_basis: Mapping[str, Any] | None = None,
    reported_on: str | None = None, reported_basis: Mapping[str, Any] | None = None,
    distinct: bool = False,
) -> tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]:
    """Prepare body changes and structured state updates under the importer's lock."""
    return apply_changes(root, path, record, actor="ai", sources=[source, *additional_sources], date=date, text=text,
                         summary=summary, desk=desk, inbox=True, date_basis=date_basis,
                         reported_on=reported_on, reported_basis=reported_basis, distinct=distinct)


def inbox_update(
    root: Path, path: Path, record: Mapping[str, Any], *, source: Mapping[str, Any], date: str | None = None,
    text: str | None = None, summary: str | None = None, desk: str | None = None,
) -> tuple[str, str]:
    """Prepare changes as one body under the importer's revision and write lock."""
    body, status, _, _ = prepare_inbox_update(root, path, record, source=source, date=date,
                                              text=text, summary=summary, desk=desk)
    return body, status


def _publish_stream_write(
    root: Path, path: Path, before: bytes, header: bytes, record: Record, body: str, *,
    brief_change: dict[str, Any] | None = None, entries_state: dict[str, Any] | None = None,
    receipt: Callable[[str], tuple[Path, bytes | None, bytes]] | None = None,
) -> dict[str, Any]:
    if not header.endswith((b"\n", b"\r")):
        header += b"\n"
    after = header + body.encode("utf-8")
    saved, _ = storage.parse_record(path, after)
    parse_layout(saved, strict=True, root=root, state_entries=entries_state)
    state_updates: dict[str, object] = {}
    if entries_state is not None:
        state_updates["entries"] = entries_state
    if brief_change is not None:
        state_updates["briefHistory"] = next_brief_history(root, record, brief_change)
    if state_updates:
        s_path, s_before, s_after = state_store.prepare_domains(root, record["type"], record["id"], state_updates)
        state_store.apply_revision(root, saved, state_bytes=s_after)
        changes: list[tuple[Any, ...]] = [(path, before, after), (s_path, s_before, s_after, path)]
        if receipt is not None:
            changes.append(receipt(saved["revision"]))
        storage.publish_transaction(root, changes)
    else:
        storage.replace_bytes(path, before, after)
        state_store.apply_revision(root, saved)
    return read_record_updates(root, path, saved)


def write_update(
    root: Path | str, card_id: str, *, field: str, text: str, revision: str, actor: str = "ai",
    sources: list[dict[str, Any]] | None = None, date: str | None = None,
    accepted_manual_revision: str | None = None, promotion: Mapping[str, Any] | None = None,
    date_basis: Mapping[str, Any] | None = None,
    reported_on: str | None = None, reported_basis: Mapping[str, Any] | None = None,
    distinct: bool = False, owner_question: str | None = None,
    receipt: Callable[[str], tuple[Path, bytes | None, bytes]] | None = None,
) -> dict[str, Any]:
    if field not in SECTION_HEADINGS or (field == "brief" and date is not None):
        raise ValueError("Выберите brief, desk или event. Дата указывается для события или пункта «На столе».")
    root = Path(root).resolve()
    with storage.write_lock(root):
        path, before, record, header = load_stream_card(root, card_id)
        if owner_question and (not receipt or field != "brief" or actor != "ai" or record["revision"] != revision):
            raise storage.ConflictError("Решение владельца требует актуальной сводки и записи итога.")
        accepted = accepted_manual_revision is not None
        if accepted and (field != "brief" or actor != "ai" or accepted_manual_revision != revision
                         or record["revision"] != revision):
            raise storage.ConflictError("Согласие владельца должно относиться к актуальной версии ручной сводки.")
        body, _, brief_change, entries_state = apply_changes(
            root, path, record, actor=actor, sources=[] if sources is None else sources,
            date=date, accepted=accepted, owner_question=owner_question, summary=text if field == "brief" else None,
            desk=text if field == "desk" else None, text=text if field == "event" else None, promotion=promotion,
            date_basis=date_basis, reported_on=reported_on, reported_basis=reported_basis, distinct=distinct,
        )
        if body == record["body"] and brief_change is None and entries_state is None:
            return read_record_updates(root, path, record)
        if record["revision"] != revision:
            raise storage.ConflictError("Карточка изменилась. Перечитайте её и сверьте правку.")
        return _publish_stream_write(
            root, path, before, header, record, body,
            brief_change=brief_change, entries_state=entries_state, receipt=receipt,
        )


def close_desk(
    root: Path | str, card_id: str, *, revision: str, entry_id: str | None = None, text: str | None = None,
    actor: str = "ai", resolution: str | None = None, date: str | None = None,
    sources: list[dict[str, Any]] | None = None, record_event: bool = True,
) -> dict[str, Any]:
    """Remove an item from «## На столе» and optionally log its completion in «## Последнее»."""
    if not entry_id and not (isinstance(text, str) and text.strip()):
        raise ValueError("Укажите entry_id или точный текст пункта «На столе».")
    if actor not in ("ai", "manual"):
        raise ValueError("Укажите автора: ai или manual.")
    if type(record_event) is not bool:
        raise ValueError("Параметр record_event должен быть логическим.")
    root = Path(root).resolve()
    with storage.write_lock(root):
        path, before, record, header = load_stream_card(root, card_id)
        if record["revision"] != revision:
            raise storage.ConflictError("Карточка изменилась. Перечитайте её и сверьте правку.")
        entries_state = load_entries_state(root, record)
        _, entries, _ = parse_layout(record, strict=True, root=root, state_entries=entries_state)
        match = None
        for entry, begin, end in entries:
            if entry["field"] != "desk":
                continue
            if entry_id and entry.get("entryId") == entry_id:
                match = (entry, begin, end)
                break
            if not entry_id and text and entry["text"] == text.strip():
                match = (entry, begin, end)
                break
        if match is None:
            raise FileNotFoundError("Указанный пункт не найден в разделе «На столе».")
        item, begin, end = match
        body_lines = record["body"].splitlines(keepends=True)
        # Trim one adjacent blank line if removing the entry would leave consecutive blanks.
        stop = end
        if stop < len(body_lines) and not body_lines[stop].strip() and begin > 0 and not body_lines[begin - 1].strip():
            stop += 1
        del body_lines[begin:stop]
        next_entries = dict(entries_state)
        if item.get("entryId"):
            next_entries.pop(item["entryId"], None)
        body = "".join(body_lines)
        brief_change = None
        if record_event:
            event_text = validate_entry_text(resolution) if resolution is not None else validate_entry_text(f"Закрыто со стола: {item['text']}")
            inherited = sources is None and actor == "ai"
            ev_sources = item.get("sources", []) if inherited else ([] if sources is None else sources)
            checked = _sources(root, ev_sources, actor, inherited=inherited)
            # Even a manual close can copy the original desk wording automatically.
            # Retain those citations so a later withdrawal still hides the copied text.
            if not inherited:
                for ref in item["sources"]:
                    if evidence.is_original_path(ref["path"]) and (item["text"] in event_text or ref["quote"] in event_text):
                        source = verify_source(root, ref)
                        if source not in checked:
                            checked.append(source)
                if len(checked) > MAX_STREAM_SOURCES:
                    raise ValueError(f"Допустимо не более {MAX_STREAM_SOURCES} оснований.")
            intermediate = {**record, "body": body}
            body, _, brief_change, updated_entries = _apply_verified_changes(
                root, path, intermediate, actor=actor, sources=checked, date=date, text=event_text, desk_action="closed")
            if updated_entries is not None:
                if item.get("entryId"):
                    updated_entries.pop(item["entryId"], None)
                next_entries = updated_entries
        return _publish_stream_write(
            root, path, before, header, record, body, brief_change=brief_change,
            entries_state=(next_entries if next_entries != entries_state else None))
