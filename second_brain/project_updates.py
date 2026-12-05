"""Project summaries and events in the project's own Markdown, with line-level evidence."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from . import archive_reader, evidence, project_layout, state_store, storage
from .markdown_sections import FENCE, fenced_lines, prose_lines
from .plan_core import validate_due
from .project_layout import (
    _END,
    _ENTRY,
    _HEADINGS,
    _HISTORY,
    _HISTORY_TITLE,
    _LINKS,
    _SECTION_END,
    _digest,
    _entry,
    _layout,
    _row,
    _sections,
    projection,
)


def validate_brief_history(entries):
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


def legacy_brief_history(record, *, lines=None, hidden=None):
    if lines is None:
        lines = record["body"].splitlines()
    if hidden is None:
        _, _, hidden = _layout(record)
    entries = []
    for i, line in enumerate(lines):
        if not line.startswith(_HISTORY) or record["body_start"] + i not in hidden:
            continue
        if not line.endswith(" -->"):
            raise ValueError(f"Проверьте разметку истории сводки в строке {record['body_start'] + i}.")
        try:
            change = json.loads(line[len(_HISTORY):-4])
        except ValueError as error:
            raise ValueError(f"Проверьте разметку истории сводки в строке {record['body_start'] + i}.") from error
        entries.append(change)
    return validate_brief_history(entries) if entries else []


def brief_history(root, record, *, lines=None, hidden=None):
    present, raw = state_store.get_domain(root, record.get("type", ""), record.get("id"), "briefHistory")
    if present:
        return validate_brief_history(raw)
    return legacy_brief_history(record, lines=lines, hidden=hidden)


def has_brief_history(root, record, *, lines=None, hidden=None):
    present, raw = state_store.get_domain(root, record.get("type", ""), record.get("id"), "briefHistory")
    if present:
        return bool(validate_brief_history(raw))
    if lines is None:
        lines = record["body"].splitlines()
    if hidden is None:
        _, _, hidden = _layout(record)
    return any(s.startswith(_HISTORY) and record["body_start"] + i in hidden for i, s in enumerate(lines))


def next_brief_history(root, record, change):
    existing = list(brief_history(root, record))
    existing.append(change)
    return existing


def _source(root, item, *, resolve=False):
    if not isinstance(item, dict) or not isinstance(item.get("path"), str):
        raise ValueError("Укажите путь, строку и цитату источника проекта.")
    if resolve:
        return evidence.resolve_source(root, item, allow_originals=True, bind_section=True)
    if not isinstance(item.get("quote"), str) or not item["quote"].strip():
        raise ValueError("Укажите точную цитату источника.")
    return evidence.verify_source_line(root, item, allow_originals=True, bind_section=True)[0]


def _sources(root, values, actor):
    if not isinstance(values, list) or len(values) > 8 or (actor == "ai" and not values):
        raise ValueError("Для записи ИИ укажите от одной до восьми цитат источников.")
    verified = []
    for value in values:
        source = _source(root, value)
        if source not in verified:
            verified.append(source)
    return verified


def _current(entries):
    summaries = [entry for entry, _, _ in entries if entry["field"] == "brief"]
    if len(summaries) > 1:
        # Several hand-written paragraphs are one owner-authored summary.
        first, last = summaries[0], summaries[-1]
        return _row("\n\n".join(s["text"] for s in summaries), "brief", first["line"], last["end"])
    return next(iter(summaries), None)


def append_field_change(body, entry, newline):
    """Keep the Inbox field journal outside hand-written project sections and fenced examples."""
    lines = body.splitlines(keepends=True)
    _, insert = fenced_lines(lines, comments=True)
    headings, _, visible = _sections([s.rstrip("\r\n") for s in lines[:insert]])
    active = False
    for i, line in visible.items():
        if line.startswith(("# ", "## ")):
            active = i in headings.values()
        elif line == _SECTION_END or line.startswith(_HISTORY):
            active = False
    boundary = _SECTION_END + newline if active else ""
    if insert and not lines[insert-1].endswith(("\r", "\n")):
        boundary = newline + boundary
    lines.insert(insert, boundary + newline + entry + newline)
    return "".join(lines)


def archived_events(root, path, record, *, warnings=None):
    for archived_path, part in archive_reader.parts(root, path, record, warnings=warnings):
        relative = archived_path.relative_to(root).as_posix()
        entries, _ = projection(part)
        for entry in entries:
            if entry["field"] == "event":
                yield {**entry, "path": relative, "archiveId": part["id"]}


def read_record_updates(root, path, record, limit=5, offset=0, *, start=None, end=None, include_archived=True,
                        accept_entry=None):
    if type(limit) is not int or not 1 <= limit <= 20 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 20 и неотрицательное смещение.")
    warnings = []
    _, entries, _ = _layout(record, warnings=warnings)
    summary = _current(entries)
    events = [entry for entry, _, _ in entries if entry["field"] == "event" and entry["text"]]
    archives = [{"path": rel, "quarter": Path(rel).name[:7]} for rel in archive_reader.pointers(record)]
    if include_archived and archives:
        events.extend(archived_events(root, path, record, warnings=warnings))
    if start or end:
        events = [event for event in events if event["date"] and (not start or start <= event["date"])
                  and (not end or event["date"] <= end)]
    if accept_entry is not None:
        if summary and not accept_entry(summary):
            summary = None
        events = [event for event in events if accept_entry(event)]
    # New entries are inserted at the start of the section. A stable sort keeps
    # entry order for two events on the same date, including two undated events.
    events.sort(key=lambda event: event["date"] or "", reverse=True)

    def resolved(entry):
        sources = []
        for item in entry["sources"]:
            try:
                sources.append({**_source(root, item, resolve=True), "available": True})
            except (ValueError, OSError) as error:
                unavailable = {k: item[k] for k in ("path", "line", "quote")}
                if item.get("section") and isinstance(error, storage.ConflictError):
                    unavailable["reviewRecordId"] = item["id"]
                sources.append({**unavailable, "available": False})
        return {**entry, "sources": sources}

    state_store.apply_revision(root, record)
    return {**({"archives": archives} if archives else {}),
            "id": record["id"], "path": path.relative_to(root).as_posix(), "revision": record["revision"],
            "brief": resolved(summary) if summary and summary["text"] else None,
            "events": [resolved(e) for e in events[offset:offset+limit]], "total": len(events),
            "offset": offset, "truncated": offset+limit < len(events), **({"warnings": warnings} if warnings else {})}


def _project(root, identifier):
    path = storage.find_record(root, identifier)
    before = path.read_bytes()
    record, header = storage._parse_record(path, before)
    if record["type"] != "project" or record["id"] != identifier:
        raise ValueError("Укажите ID существующего проекта.")
    state_store.apply_revision(root, record)
    return path, before, record, header


def read_updates(root, project_id, limit=5, offset=0, *, include_archived=True):
    root = Path(root).resolve()
    with storage._vault_lock(root, write=False):
        path, _, record, _ = _project(root, project_id)
        return read_record_updates(root, path, record, limit, offset, include_archived=include_archived)


def _text(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 2400
            or value.splitlines() != [value] or "\0" in value
            or value.strip().startswith(("# ", "## ")) or FENCE.match(value.strip()) or "<!--" in value):
        raise ValueError("Введите одну фразу до 2400 символов без служебной разметки.")
    return value.strip()


def _same(root, entry, text, actor, date, sources):
    def keys(items):
        return {(s["id"], s["ref"], s["quote"], s.get("section", "").partition(".")[0]) for s in items}
    if (entry["text"], entry["author"], entry["date"]) != (text, actor, date):
        return False
    wanted = keys(sources)
    if keys(entry["sources"]) == wanted:
        return True
    # Re-resolve the old citation before recording an apparent source change:
    # its heading may have been renamed, or its line moved into an archive.
    try:
        resolved = [_source(root, item, resolve=True) for item in entry["sources"]]
        return keys(_source(root, item) for item in resolved) == wanted
    except (OSError, ValueError):
        return False


def _update_source_labels(root, path, record, lines, moved, newline):
    """Relocate same-card citations using the original lines retained by this edit."""
    _, entries, _ = _layout({**record, "body": "".join(lines)}, strict=True)
    records = {}
    for entry, begin, end in entries:
        changed = False
        for index, source in enumerate(entry["sources"]):
            if source["id"] != record["id"]:
                continue
            try:
                # Check the section and any rotations against the pre-edit revision.
                # A line hash alone cannot distinguish the same wording in another section.
                resolved = evidence.resolve_source(root, source, records=records, bind_section=True)
            except (OSError, ValueError):
                continue
            if resolved["id"] != record["id"]:
                continue
            updated = {**source, "path": resolved["path"], "line": moved.get(resolved["line"], resolved["line"])}
            if resolved.get("archivePlan"):
                updated["archivePlan"] = resolved["archivePlan"]
            else:
                updated.pop("archivePlan", None)
            if "section" in source and "section" in resolved:
                updated["section"] = resolved["section"]
            if source != updated:
                entry["sources"][index] = updated
                changed = True
        if changed:
            meta = json.loads(lines[begin].rstrip("\r\n")[len(_ENTRY):-4])
            footer = " · ".join(filter(None, [entry["date"], *(storage.markdown_link(
                f"Источник, строка {s['line']}", root / s["path"], path.parent) for s in entry["sources"])]))
            meta.update(sources=entry["sources"], footer=footer, digest=_digest(entry["text"] + "\0" + footer))
            lines[begin] = _ENTRY + storage.comment_json(meta) + " -->" + newline
            lines[end-2] = footer + newline


def _apply_changes(root, path, record, *, actor, sources, date=None, text=None, summary=None,
                   inbox=False, accepted=False):
    if actor not in ("ai", "manual") or (text is None and summary is None):
        raise ValueError("Укажите событие или сводку и автора записи.")
    sources = _sources(root, sources, actor)
    date = validate_due(date)
    if date and actor == "ai":
        evidence.require_event_date(date, sources)
    sections, entries, hidden = _layout(record, strict=True)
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
            raise ValueError("Для проектной записи нужно независимое основание. Сошлитесь на исходное решение или заметку.")
    body = record["body"]
    newline = "\r\n" if "\r\n" in body or (not body and storage.header_newline(path.read_bytes()) == "\r\n") else "\n"
    lines = body.splitlines(keepends=True)
    plain_lines = body.splitlines()
    current = _current(entries)
    events = [entry for entry, _, _ in entries if entry["field"] == "event"]
    events.extend(archived_events(root, path, record))
    status = "unchanged"
    stamp = datetime.now(timezone.utc).isoformat()
    changes = {}
    if summary is not None:
        summary = _text(summary)
        protected = (current["manual"] if current else has_brief_history(root, record, lines=plain_lines, hidden=hidden))
        ambiguous = "brief" in sections and sections["brief"] is None
        newest = max((e["date"] for e in events if e["date"]), default=None)
        if accepted and not protected:
            raise storage.ConflictError("У этой сводки нет ручной правки для согласования.")
        if ambiguous or (actor == "ai" and protected and not accepted):
            if not inbox:
                raise storage.ConflictError("Сверьте ручную формулировку и единственный раздел «Коротко» в проекте.")
            status = "manual_preserved"
        elif inbox and current and newest and (date or "") < newest:
            status = "older_event"
        elif not current or not _same(root, current, summary, actor, date, sources):
            changes["brief"] = summary
            status = "updated"
    if text is not None:
        text = _text(text)
        if "event" in sections and sections["event"] is None:
            raise storage.ConflictError("В проекте несколько разделов «Последнее». Уточните заголовки в Markdown.")
        if not any(_same(root, entry, text, actor, date, sources) for entry in events):
            changes["event"] = text
    if not changes:
        return body, status, None

    # Edit existing sections from bottom to top so the parsed line offsets stay valid.
    origins = list(range(record["body_start"], record["body_start"] + len(lines)))

    def replace(start, end, rows):
        lines[start:end] = rows
        origins[start:end] = [None] * len(rows)

    missing = []
    for field in sorted(changes, key=lambda f: sections.get(f, -1), reverse=True):
        value = changes[field]
        footer = " · ".join(filter(None, [date, *(storage.markdown_link(
            f"Источник, строка {s['line']}", root / s["path"], path.parent) for s in sources)]))
        meta = {"author": actor, "updated": stamp, "date": date, "sources": sources,
                "footer": footer, "digest": _digest(value + "\0" + footer)}
        if accepted and field == "brief":
            meta["acceptedByOwner"] = True
        block = [_ENTRY + storage.comment_json(meta) + " -->", value, _LINKS]
        if footer:
            block.append(footer)
        block.append(_END)
        block = [line + newline for line in block]
        if field not in sections:
            missing.extend([newline, _HEADINGS[field] + newline, newline, *block, _SECTION_END + newline])
        elif field == "brief" and current:
            spans = [(a, b) for e, a, b in entries if e["field"] == field]
            for a, b in reversed(spans[1:]):
                replace(a, b, [])
            a, b = spans[0]
            replace(a, b, block)
        else:
            pos = sections[field] + 1
            replace(pos, pos, [newline, *block])
    brief_change = None
    if "brief" in changes:
        previous = None if not current else {k: current[k] for k in ("text", "author", "sources", "date")}
        brief_change = {"before": previous, "after": summary, "actor": actor, "updated": stamp}
        if accepted:
            brief_change.update(acceptedByOwner=True, acceptedManualRevision=record["revision"])
    if missing:
        _, append_at = fenced_lines(lines, comments=True)
        if append_at and not lines[append_at-1].endswith(("\n", "\r")):
            lines[append_at-1] += newline
        replace(append_at, append_at, missing)
    first = record["body_start"]
    moved = {old: first + i for i, old in enumerate(origins) if old is not None and old != first + i}
    _update_source_labels(root, path, record, lines, moved, newline)
    return "".join(lines), status, brief_change


def _apply(root, path, record, *, actor, sources, date=None, text=None, summary=None,
           inbox=False, accepted=False):
    body, status, _ = _apply_changes(root, path, record, actor=actor, sources=sources, date=date,
                                     text=text, summary=summary, inbox=inbox, accepted=accepted)
    return body, status


def prepare_inbox_update(root, path, record, *, source, date=None, text=None, summary=None):
    """Prepare both body changes and structured briefHistory update under the importer's lock."""
    return _apply_changes(root, path, record, actor="ai", sources=[source], date=date, text=text,
                          summary=summary, inbox=True)


def inbox_update(root, path, record, *, source, date=None, text=None, summary=None):
    """Prepare both changes as one body under the importer's revision and write lock."""
    body, status, _ = prepare_inbox_update(root, path, record, source=source, date=date, text=text, summary=summary)
    return body, status


def write_update(root, project_id, *, field, text, revision, actor="ai", sources=None, date=None,
                 accepted_manual_revision=None):
    if field not in _HEADINGS or (field == "brief" and date is not None):
        raise ValueError("Выберите brief или event. Дата указывается для события.")
    root = Path(root).resolve()
    with storage._write_lock(root):
        path, before, record, header = _project(root, project_id)
        accepted = accepted_manual_revision is not None
        if accepted and (field != "brief" or actor != "ai" or accepted_manual_revision != revision
                         or record["revision"] != revision):
            raise storage.ConflictError("Согласие владельца должно относиться к актуальной версии ручной сводки.")
        body, _, brief_change = _apply_changes(
            root, path, record, actor=actor, sources=[] if sources is None else sources,
            date=date, accepted=accepted, **{"summary" if field == "brief" else "text": text},
        )
        if body == record["body"] and brief_change is None:
            return read_record_updates(root, path, record)
        if record["revision"] != revision:
            raise storage.ConflictError("Проект изменился. Перечитайте карточку и сверьте правку.")
        if not header.endswith((b"\n", b"\r")):
            header += b"\n"
        after = header + body.encode()
        saved, _ = storage._parse_record(path, after)
        _layout(saved, strict=True)
        if brief_change is not None:
            history_entries = next_brief_history(root, record, brief_change)
            s_path, s_before, s_after = state_store.prepare_domains(
                root, record["type"], record["id"], {"briefHistory": history_entries}
            )
            storage.publish_transaction(root, [(path, before, after), (s_path, s_before, s_after, path)])
            state_store.apply_revision(root, saved, state_bytes=s_after)
        else:
            storage.replace_bytes(path, before, after)
            state_store.apply_revision(root, saved)
        return read_record_updates(root, path, saved)
