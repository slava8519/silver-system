"""Pure Gantt card brief/event parser and entry writer shared across Gantt modules."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
import re
from typing import Any, Callable, Mapping, Sequence
import uuid

from ..people.visibility_api import require_shared_sources
from ..core import entry_matcher, plan_transaction, state_store, storage
from ..core.types import Record
from ..core.event_calendar import remap_event_basis
from ..core.evidence import SourceIdentity, require_event_date, source_identity, verify_sources
from ..core.markdown_sections import fenced_lines
from ..work.api import (
    CHANGE_MARKER as CHANGE_MARKER,
    ENTRY_KINDS as ENTRY_KINDS,
    GANTT_END as GANTT_END,
    GANTT_OPEN as GANTT_OPEN,
    HEADINGS as HEADINGS,
    REFS_MARKER as REFS_MARKER,
    STRUCTURAL_ROW as STRUCTURAL_ROW,
    card_base_dir as card_base_dir,
    changes_for as changes_for,
    empty_brief as empty_brief,
    gantt_entries_state as gantt_entries_state,
    initial_empty_brief as initial_empty_brief,
    journal_regions as journal_regions,
    match_clean_brief_entry as match_clean_brief_entry,
    match_clean_latest_entries as match_clean_latest_entries,
    normalize_lines as normalize_lines,
    parse_changes as parse_changes,
    parse_gantt_comment_block as parse_gantt_comment_block,
    parse_payload as parse_payload,
    read_entries as read_entries,
    scan_clean_gantt_block as scan_clean_gantt_block,
    section_window as section_window,
    text_digest as text_digest,
    validate_due as validate_due,
)


MAX_LATEST, MAX_HISTORY = 12, 5


def source_keys(sources: Sequence[Mapping[str, Any]]) -> set[SourceIdentity]:
    return {source_identity(s) for s in sources}


def _clean_block_and_meta(
    entry: Mapping[str, Any],
    field: str,
    root: Path,
    task_path: Path,
    newline: str,
) -> tuple[str, dict[str, Any]]:
    meta: dict[str, Any] = {key: value for key, value in entry.items() if key not in ("text", "manual")}
    meta["field"] = field
    meta["sources"] = [{k: v for k, v in source.items() if k != "href"} for source in meta["sources"]]
    refs = [
        storage.markdown_link(f"{PurePosixPath(s['path']).stem} · {s['line']}", root / s["path"], task_path.parent)
        for s in meta["sources"]
    ]
    footer = " · ".join(filter(None, [meta.get("date"), *refs]))
    base_dir = task_path.parent.relative_to(root).as_posix()
    meta["footer"] = footer
    meta["footerLinks"] = entry_matcher.extract_footer_links(footer, base_dir="" if base_dir == "." else base_dir)
    meta["digest"] = text_digest(entry["text"] + "\0" + footer)
    meta["footerDigest"] = text_digest(footer)
    meta["textDigest"] = entry_matcher.text_digest(entry["text"], footer)
    meta["textSnapshot"] = entry["text"]
    if not entry["text"] and not footer:
        return "", meta
    out = entry["text"].split("\n") if entry["text"] else []
    if footer:
        out.append(footer)
    return newline.join([*out, ""]), meta


def render_block(entry: Mapping[str, Any], root: Path, task_path: Path, newline: str) -> str:
    field = "latest" if "id" in entry else "brief"
    rendered, _ = _clean_block_and_meta(entry, field, root, task_path, newline)
    return rendered


def prepare_history(
    root: Path | str,
    record: Mapping[str, Any],
    lines: Sequence[str],
    change: dict[str, Any],
    *,
    gantt_entries: dict[str, Any] | None = None,
) -> tuple[Path, bytes | None, bytes]:
    existing = changes_for(record, lines, root=root)
    updates: dict[str, Any] = {"ganttHistory": [*existing, change]}
    if gantt_entries is not None:
        updates["ganttEntries"] = gantt_entries
    return state_store.prepare_domains(Path(root), record["type"], record["id"], updates)


def commit_gantt_entry_edit(
    root: Path,
    path: Path,
    before: bytes | None,
    record: Mapping[str, Any],
    header: bytes,
    lines: Sequence[str],
    change: Mapping[str, Any],
    *,
    field: str,
    actor: str,
    updated: str,
    gantt_entries: dict[str, Any] | None = None,
    optional_scalars: Sequence[str] = (),
    pre_publish: Callable[[], None] | None = None,
) -> Record:
    """Persist a Gantt brief/latest/start edit atomically with its Settings/State history."""
    history_entry = {**change, "field": field, "actor": actor, "updated": updated}
    s_path, s_before, s_after = prepare_history(
        root, record, lines, history_entry, gantt_entries=gantt_entries,
    )
    after = header + "".join(lines).encode()
    saved, _ = storage.parse_record(
        path, after, kinds=(record["type"],), optional_scalars=tuple(optional_scalars),
    )
    if pre_publish is not None:
        pre_publish()
    plan_transaction.publish(root, [(path, before, after), (s_path, s_before, s_after, path)])
    state_store.apply_revision(root, saved, state_bytes=s_after)
    return saved


def deleted_brief() -> dict[str, Any]:
    return {**empty_brief(), "author": "manual", "manual": True, "deleted": True}


def row_fields(
    record: Mapping[str, Any],
    *,
    all_entries: bool = False,
    with_lines: bool = False,
    all_history: bool = False,
    root: Path | str | None = None,
) -> dict[str, Any]:
    lines = record["body"].splitlines(keepends=True)
    base = int(record["body_start"])
    code, _ = journal_regions(lines)
    changes = changes_for(record, lines, code, base, root=root, with_lines=with_lines)
    brief = read_entries(lines, "brief", code=code, base=base, record=record, root=root)
    if brief:
        summary = brief[0][0]
        if with_lines:
            summary["line"] = base + brief[0][1] + int(lines[brief[0][1]].startswith(GANTT_OPEN))
    elif any(c.get("field") == "brief" for c in changes):
        summary = deleted_brief()
    else:
        summary = empty_brief()
    latest: list[dict[str, Any]] = []
    for entry, start, _ in read_entries(lines, "latest", code=code, base=base, record=record, root=root):
        if with_lines:
            entry["line"] = base + start + int(lines[start].startswith(GANTT_OPEN))
        latest.append(entry)
    latest.sort(key=lambda entry: entry["date"] or "", reverse=True)
    total = len(latest)
    if all_entries:
        known = {e["id"] for e in latest}
        for change in reversed(changes):
            identifier = change.get("entryId")
            if change.get("field") == "latest" and identifier and identifier not in known:
                latest.append({**deleted_brief(), "id": identifier, "date": None, "entryKind": "update"})
                known.add(identifier)
    else:
        latest = latest[:MAX_LATEST]
    return {
        "brief": summary,
        "latest": latest,
        "latestTotal": total,
        "history": [{k: v for k, v in entry.items() if k != "requestHash"}
                    for entry in reversed(changes if all_history else changes[-MAX_HISTORY:])],
        "historyTotal": len(changes),
    }


_EntrySpan = tuple[dict[str, Any], int, int]


def _entry_text(text: object, field: str, actor: str) -> str:
    if not isinstance(text, str):
        raise ValueError("Введите текст правки.")
    text = text.replace("\r\n", "\n").strip()
    if text and text.split("\n") != text.splitlines():
        raise ValueError("Используйте обычный перенос строки в тексте записи.")
    if (len(text) > 2400 or "\0" in text or re.search(r"^#{1,2}\s|<!--\s*/?brain-", text, re.M)
            or (not text and (field == "latest" or actor == "ai"))):
        raise ValueError("Введите до 2400 символов без служебных меток или заголовков верхнего уровня.")
    text_lines = text.splitlines()
    if fenced_lines(text_lines)[1] != len(text_lines):
        raise ValueError("Закройте блок кода в тексте записи.")
    return text


def _prior_entry(
    root: Path, record: Mapping[str, Any] | None, lines: Sequence[str], code: set[int],
    field: str, entry_id: str | None, entries: Sequence[_EntrySpan],
) -> tuple[_EntrySpan | None, dict[str, Any]]:
    """An owner deletion is still a protected edit even if the body contains no block."""
    old: _EntrySpan | None = None
    previous = empty_brief()
    if field == "brief":
        if entry_id is not None:
            raise ValueError("ID события допустим только для поля latest.")
        old = entries[0] if entries else None
        if not old and any(c.get("field") == "brief" for c in changes_for(record, lines, code, root=root)):
            previous = deleted_brief()
    elif entry_id is not None:
        old = next((row for row in entries if row[0]["id"] == entry_id), None)
        if not old:
            if not any(c.get("field") == "latest" and c.get("entryId") == entry_id for c in changes_for(record, lines, code, root=root)):
                raise storage.ConflictError("Событие не найдено. Перечитайте карточку.")
            previous = deleted_brief()
    if old:
        previous = old[0]
    return old, previous


def _entry_sources(
    root: Path, data: Mapping[str, Any], previous: Mapping[str, Any], accepted: bool,
) -> list[dict[str, Any]]:
    actor = data["actor"]
    if accepted and not previous["manual"]:
        raise storage.ConflictError("У этой записи нет защищённой правки для согласования.")
    if actor == "ai" and previous["manual"] and not accepted:
        raise storage.ConflictError("Поле защищено решением владельца. Согласуйте новую формулировку.")
    if actor == "manual" and "sources" not in data:
        sources: list[dict[str, Any]] = [{k: v for k, v in src.items() if k != "href"} for src in previous["sources"]]
    else:
        sources = [dict(src) for src in verify_sources(root, data.get("sources", []), allow_originals=True)]
        require_shared_sources(root, sources)
    if actor == "ai" and not sources:
        raise ValueError("Для записи ИИ требуется ссылка на строку источника.")
    return sources


def _check_ai_event(
    root: Path, record: Mapping[str, Any] | None, lines: Sequence[str], code: set[int],
    entry: Mapping[str, Any], entry_id: str | None, entries: Sequence[_EntrySpan],
    previous: Mapping[str, Any], accepted: bool,
) -> None:
    sources = entry["sources"]
    if entry["date"]:
        if not (accepted and previous.get("date") == entry["date"]):
            require_event_date(entry["date"], sources, entry.get("dateEvidence"), root=root)
    if entry.get("reportedOn"):
        require_event_date(entry["reportedOn"], sources, entry.get("reportedEvidence"), root=root)
    if entry_id is None:
        protected = {e["id"] for e, _, _ in entries if e["manual"]}
        live = {e["id"] for e, _, _ in entries}
        for change in changes_for(record, lines, code, root=root):
            if (change.get("field") == "latest" and (change["entryId"] in protected or change["entryId"] not in live)
                    and change["after"] == entry["text"] and change.get("date") == entry.get("date")
                    and source_keys(change.get("sources", [])) == source_keys(sources)):
                raise storage.ConflictError("Владелец исправил или удалил это событие.")


def _message_date(entry: dict[str, Any], data: Mapping[str, Any], previous: Mapping[str, Any]) -> None:
    """Keep the original report's date separate from the event footer on edits."""
    incoming = validate_due(data.get("reported_on"))
    basis = data.get("reported_basis")
    if incoming and entry["manual"]:
        raise ValueError("Привязывайте дату сообщения при разборе входящих.")
    if not incoming and basis is not None:
        raise ValueError("Для основания сообщения нужна дата сообщения.")
    if incoming and previous.get("reportedOn") not in (None, incoming):
        raise storage.ConflictError("У сообщения уже есть другая дата.")
    day = incoming or previous.get("reportedOn")
    if not day:
        return
    if previous.get("reportedEvidence"):
        try:
            original = remap_event_basis(previous["reportedEvidence"], previous["sources"], entry["sources"])
        except ValueError:
            if entry["manual"]:
                # When the owner replaces the sources, the old proof belongs to the revision log.
                return
            raise
        if basis is not None and basis != original:
            raise storage.ConflictError("Сохраните прежнее основание даты сообщения.")
        basis = original
    entry["reportedOn"] = day
    if basis is not None:
        entry["reportedEvidence"] = basis


def _place_block(
    lines: list[str], field: str, block: str, newline: str, code: set[int], append_at: int,
    bounds: tuple[int, int] | None, old: _EntrySpan | None,
) -> None:
    block_lines = block.splitlines(keepends=True) if block else []
    if old:
        protected_lines = [lines[n] for n in range(old[1], old[2]) if n in code] if old[0]["updated"] is None else []
        need_sep = (
            field == "latest" and bool(block_lines) and old[2] < len(lines)
            and bool(lines[old[2]].strip()) and not lines[old[2]].startswith(("# ", "## "))
        )
        lines[old[1]:old[2]] = [*block_lines, *([newline] if need_sep else []), *protected_lines]
    elif bounds:
        if block_lines:
            need_sep = (
                bounds[0] < len(lines) and bool(lines[bounds[0]].strip())
                and not lines[bounds[0]].startswith(("# ", "## "))
            )
            lines[bounds[0]:bounds[0]] = [newline, *block_lines, *([newline] if need_sep else [])]
    elif block_lines:
        section = newline + "## " + HEADINGS[field] + newline + newline + block
        lines[append_at:append_at] = section.splitlines(keepends=True)


def write_entry(
    root: Path,
    path: Path,
    data: Mapping[str, Any],
    lines: list[str],
    newline: str,
    updated: str,
    accepted_manual_revision: str | None,
    *,
    record: Mapping[str, Any] | None = None,
    state_out: dict[str, Any] | None = None,
    distinct: bool = False,
) -> dict[str, Any] | None:
    field, actor, entry_id = data["field"], data["actor"], data.get("entryId")
    raw_entry_kind = data.get("entryKind")
    if raw_entry_kind is not None:
        if field != "latest":
            raise ValueError("Тип события entryKind допустим только для поля latest.")
        if not isinstance(raw_entry_kind, str) or raw_entry_kind not in ENTRY_KINDS:
            raise ValueError("Укажите тип события entryKind: update, outcome или maintenance.")
    text = _entry_text(data.get("text"), field, actor)
    code, append_at = journal_regions(lines)
    bounds = section_window(lines, field, code, 1)
    entries = read_entries(lines, field, bounds=bounds, code=code, record=record, root=root) if bounds else []
    gantt_state = gantt_entries_state(root, record)
    old, previous = _prior_entry(root, record, lines, code, field, entry_id, entries)
    accepted = accepted_manual_revision is not None
    sources = _entry_sources(root, data, previous, accepted)
    if field == "brief" and not text and not sources and previous["author"] is None:
        return None
    entry: dict[str, Any] = {"text": text, "author": actor, "manual": actor == "manual", "sources": sources, "updated": updated}
    if accepted:
        entry.update(manual=True, acceptedByOwner=True)
    if field == "latest":
        is_managed_old = old is not None and (lines[old[1]].startswith(GANTT_OPEN) or (entry_id in gantt_state))
        existing_id = entry_id if (old is None or is_managed_old) else None
        entry_kind = (
            raw_entry_kind
            if raw_entry_kind is not None
            else (
                previous["entryKind"]
                if (old or entry_id is not None) and previous.get("entryKind") in ENTRY_KINDS
                else "update"
            )
        )
        entry.update(
            id=existing_id or str(uuid.uuid4()),
            date=validate_due(data.get("date", previous.get("date"))),
            entryKind=entry_kind,
        )
        _message_date(entry, data, previous)

        if actor == "ai" and data.get("date_basis") is not None:
            if not entry["date"]:
                raise ValueError("Укажите подтверждённую дату вместе с основанием.")
            entry["dateEvidence"] = (
                dict(data["date_basis"]) if isinstance(data["date_basis"], Mapping) else data["date_basis"]
            )
        elif actor == "ai" and previous.get("dateEvidence") and entry["date"] == previous.get("date"):
            entry["dateEvidence"] = remap_event_basis(previous["dateEvidence"], previous["sources"], sources)

    def same_as(candidate: Mapping[str, Any]) -> bool:
        return (candidate["text"] == text and candidate["author"] == actor
                and (not entry.get("reportedOn") or candidate.get("reportedOn") == entry["reportedOn"])
                and (field != "latest" or candidate.get("entryKind", "update") == entry.get("entryKind", "update"))
                and candidate.get("date") == entry.get("date") and source_keys(candidate["sources"]) == source_keys(sources))

    candidates = [previous] if old or entry_id is not None else [e for e, _, _ in entries]
    if not distinct and any(same_as(candidate) for candidate in candidates):
        return None
    if actor == "ai" and field == "latest":
        _check_ai_event(root, record, lines, code, entry, entry_id, entries, previous, accepted)
    block, meta = _clean_block_and_meta(entry, field, root, path, newline)
    next_gantt_state = dict(gantt_state)
    state_key = "brief" if field == "brief" else entry["id"]
    if field == "brief" and not block:
        next_gantt_state.pop("brief", None)
    else:
        next_gantt_state[state_key] = meta
    if state_out is not None:
        state_out["ganttEntries"] = next_gantt_state

    _place_block(lines, field, block, newline, code, append_at, bounds, old)
    change_out: dict[str, Any] = {
        "entryId": entry.get("id"),
        "before": previous["text"],
        "after": text,
        "beforeAuthor": previous["author"],
        "beforeManual": previous["manual"],
        "beforeSources": previous["sources"],
        "sources": sources,
        "beforeDate": previous.get("date"),
        "date": entry.get("date"),
    }
    if field == "latest":
        change_out["entryKind"] = entry["entryKind"]
        if previous.get("entryKind") in ENTRY_KINDS and previous["entryKind"] != entry["entryKind"]:
            change_out["beforeEntryKind"] = previous["entryKind"]
    for key in ("reportedOn", "reportedEvidence"):
        if key in previous:
            change_out["before" + key[0].upper() + key[1:]] = previous[key]
        if key in entry:
            change_out[key] = entry[key]
    if accepted:
        change_out.update(acceptedByOwner=True, acceptedManualRevision=accepted_manual_revision)
    return change_out
