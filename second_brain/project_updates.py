"""Source-backed brief, desk, and event streams in direction and project Markdown cards."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import secrets

from . import archive_reader, entry_matcher, evidence, project_layout, state_store, storage
from .markdown_sections import FENCE, fenced_lines, prose_lines
from .plan_core import validate_due
from .project_layout import (
    _COMPACT_ENTRY,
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
    validate_entries,
    validate_entry_meta,
)

_STREAM_KINDS = ("project", "direction")
_ID_PREFIX = {"brief": "br", "desk": "dk", "event": "ev"}


def _new_entry_id(field, existing_entries):
    prefix = _ID_PREFIX[field]
    while True:
        candidate = f"{prefix}_{secrets.token_hex(6)}"
        if candidate not in existing_entries:
            return candidate


def _load_entries_state(root, record):
    present, raw = state_store.get_domain(root, record.get("type", ""), record.get("id"), "entries")
    if present:
        return dict(validate_entries(raw))
    return {}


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


def legacy_brief_history(record, *, lines=None, hidden=None, root=None):
    if lines is None:
        lines = record["body"].splitlines()
    if hidden is None:
        _, _, hidden = _layout(record, root=root)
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
    return legacy_brief_history(record, lines=lines, hidden=hidden, root=root)


def has_brief_history(root, record, *, lines=None, hidden=None):
    present, raw = state_store.get_domain(root, record.get("type", ""), record.get("id"), "briefHistory")
    if present:
        return bool(validate_brief_history(raw))
    if lines is None:
        lines = record["body"].splitlines()
    if hidden is None:
        _, _, hidden = _layout(record, root=root)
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


_FIELD_CHANGES_HEADING = "## Изменения полей"


def append_field_change(body, entry, newline):
    """Keep the Inbox field journal outside hand-written project sections and fenced examples."""
    lines = body.splitlines(keepends=True)
    _, insert = fenced_lines(lines, comments=True)
    plain_head = [s.rstrip("\r\n") for s in lines[:insert]]
    headings, code_head, visible = _sections(plain_head)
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
        elif line == _SECTION_END or line.startswith(_HISTORY):
            active = False
    prefix = ""
    if insert and not lines[insert - 1].endswith(("\r", "\n")):
        prefix = newline
    if active:
        lines.insert(insert, prefix + newline + _FIELD_CHANGES_HEADING + newline + newline + entry + newline)
    else:
        lines.insert(insert, prefix + newline + entry + newline)
    return "".join(lines)


def _archive_period_overlaps(filename, start, end):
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


def archived_events(root, path, record, *, warnings=None, start=None, end=None):
    for archived_path, part in archive_reader.parts(root, path, record, warnings=warnings):
        if not _archive_period_overlaps(archived_path.name, start, end):
            continue
        relative = archived_path.relative_to(root).as_posix()
        entries, _ = projection(part, root=root)
        for entry in entries:
            if entry["field"] == "event":
                yield {**entry, "path": relative, "archiveId": part["id"]}


def read_record_updates(root, path, record, limit=5, offset=0, *, start=None, end=None, include_archived=True,
                        accept_entry=None):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы от 1 до 100 и неотрицательное смещение.")
    start = validate_due(start)
    end = validate_due(end)
    if start and end and start > end:
        raise ValueError("Дата начала периода позже даты окончания.")
    warnings = []
    _, entries, _ = _layout(record, warnings=warnings, root=root)
    summary = _current(entries)
    desk_items = [entry for entry, _, _ in entries if entry["field"] == "desk" and entry["text"]]
    events = [entry for entry, _, _ in entries if entry["field"] == "event" and entry["text"]]
    if record["type"] == "direction":
        archives = [{"path": rel, "period": Path(rel).name[:7], "quarter": Path(rel).name[:7]}
                    for rel in archive_reader.pointers(record, root=root)]
    else:
        archives = [{"path": rel, "quarter": Path(rel).name[:7]} for rel in archive_reader.pointers(record, root=root)]
    if include_archived and archives:
        events.extend(archived_events(root, path, record, warnings=warnings, start=start, end=end))
    if start or end:
        events = [event for event in events if event["date"] and (not start or start <= event["date"])
                  and (not end or event["date"] <= end)]
    if accept_entry is not None:
        if summary and not accept_entry(summary):
            summary = None
        desk_items = [item for item in desk_items if accept_entry(item)]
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
    result = {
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


def _stream_card(root, identifier, *, kinds=_STREAM_KINDS):
    path = storage.find_record(root, identifier)
    before = path.read_bytes()
    record, header = storage._parse_record(path, before)
    if record["type"] not in kinds or record["id"] != identifier:
        raise ValueError("Укажите ID существующего проекта или направления.")
    state_store.apply_revision(root, record)
    return path, before, record, header


def _project(root, identifier):
    return _stream_card(root, identifier)


def read_updates(root, card_id, limit=5, offset=0, *, start=None, end=None, include_archived=True):
    root = Path(root).resolve()
    with storage._vault_lock(root, write=False):
        path, _, record, _ = _stream_card(root, card_id)
        return read_record_updates(root, path, record, limit, offset, start=start, end=end,
                                   include_archived=include_archived)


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


def _format_footer(root, path, field, date, sources):
    raw_footer = " · ".join(filter(None, [date, *(storage.markdown_link(
        f"Источник, строка {s['line']}", root / s["path"], path.parent) for s in sources)]))
    if field == "desk" and raw_footer:
        return "  " + raw_footer
    return raw_footer


def _update_source_labels(root, path, record, lines, moved, newline, *, entries_state=None):
    """Relocate same-card citations using the original lines retained by this edit."""
    _, entries, _ = _layout(
        {**record, "body": "".join(lines)}, strict=True, root=root, state_entries=entries_state
    )
    records = {}
    state_changed = False
    for entry, begin, end in reversed(entries):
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
            footer = _format_footer(root, path, entry["field"], entry["date"], entry["sources"])
            base_dir = path.parent.relative_to(root).as_posix()
            base_dir = "" if base_dir == "." else base_dir
            if entry.get("entryId") and entries_state is not None and entry["entryId"] in entries_state and not lines[begin].startswith(_ENTRY):
                entry_id = entry["entryId"]
                meta = dict(entries_state[entry_id])
                old_footer = meta.get("footer", "")
                meta.update(
                    sources=entry["sources"],
                    footer=footer,
                    footerLinks=entry_matcher.extract_footer_links(footer, base_dir=base_dir),
                    digest=_digest(entry["text"] + "\0" + footer),
                    textDigest=entry_matcher.text_digest(entry["text"], footer),
                    textSnapshot=entry["text"],
                )
                entries_state[entry_id] = meta
                min_lines_with_footer = 3 if entry.get("compact") else 2
                if old_footer and end - begin >= min_lines_with_footer:
                    lines[end - 1] = footer + newline
                elif footer:
                    lines.insert(end, footer + newline)
                state_changed = True
            else:
                meta = json.loads(lines[begin].rstrip("\r\n")[len(_ENTRY):-4])
                meta.update(sources=entry["sources"], footer=footer, digest=_digest(entry["text"] + "\0" + footer))
                lines[begin] = _ENTRY + storage.comment_json(meta) + " -->" + newline
                lines[end-2] = footer + newline
    return state_changed


def _apply_changes(root, path, record, *, actor, sources, date=None, text=None, summary=None,
                   desk=None, inbox=False, accepted=False):
    if actor not in ("ai", "manual") or (text is None and summary is None and desk is None):
        raise ValueError("Укажите событие, пункт «На столе» или сводку и автора записи.")
    sources = _sources(root, sources, actor)
    date = validate_due(date)
    if date and actor == "ai":
        evidence.require_event_date(date, sources)
    entries_state = _load_entries_state(root, record)
    sections, entries, hidden = _layout(record, strict=True, root=root, state_entries=entries_state)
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
    body = record["body"]
    newline = "\r\n" if "\r\n" in body or (not body and storage.header_newline(path.read_bytes()) == "\r\n") else "\n"
    lines = body.splitlines(keepends=True)
    plain_lines = body.splitlines()
    current = _current(entries)
    desk_entries = [entry for entry, _, _ in entries if entry["field"] == "desk"]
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
                raise storage.ConflictError("Сверьте ручную формулировку и единственный раздел «Коротко» в карточке.")
            status = "manual_preserved"
        elif inbox and current and newest and (date or "") < newest:
            status = "older_event"
        elif not current or not _same(root, current, summary, actor, date, sources):
            changes["brief"] = summary
            status = "updated"
    if desk is not None:
        desk = _text(desk)
        if "desk" in sections and sections["desk"] is None:
            raise storage.ConflictError("В карточке несколько разделов «На столе». Уточните заголовки в Markdown.")
        if not any(_same(root, entry, desk, actor, date, sources) for entry in desk_entries):
            changes["desk"] = desk
    if text is not None:
        text = _text(text)
        if "event" in sections and sections["event"] is None:
            raise storage.ConflictError("В карточке несколько разделов «Последнее». Уточните заголовки в Markdown.")
        if not any(_same(root, entry, text, actor, date, sources) for entry in events):
            changes["event"] = text
    if not changes:
        return body, status, None, None

    # Edit existing sections from bottom to top so the parsed line offsets stay valid.
    origins = list(range(record["body_start"], record["body_start"] + len(lines)))
    next_entries = dict(entries_state)
    state_touched = False

    def replace(start, end, rows):
        lines[start:end] = rows
        origins[start:end] = [None] * len(rows)

    missing = []
    section_order = {"brief": 0, "desk": 1, "event": 2}
    existing_fields = [f for f in changes if f in sections]
    missing_fields = [f for f in changes if f not in sections]

    base_dir = path.parent.relative_to(root).as_posix()
    base_dir = "" if base_dir == "." else base_dir

    def build_block(field, value):
        nonlocal state_touched
        entry_id = _new_entry_id(field, next_entries)
        footer = _format_footer(root, path, field, date, sources)
        meta = {
            "field": field,
            "author": actor,
            "updated": stamp,
            "date": date,
            "sources": sources,
            "footer": footer,
            "footerLinks": entry_matcher.extract_footer_links(footer, base_dir=base_dir),
            "digest": _digest(value + "\0" + footer),
            "textDigest": entry_matcher.text_digest(value, footer),
            "textSnapshot": value,
        }
        if accepted and field == "brief":
            meta["acceptedByOwner"] = True
        next_entries[entry_id] = meta
        state_touched = True
        visible_line = ("- " + value) if field == "desk" else value
        block = [visible_line]
        if footer:
            block.append(footer)
        return [line + newline for line in block]

    for field in sorted(existing_fields, key=lambda f: sections[f], reverse=True):
        block = build_block(field, changes[field])
        if field == "brief" and current:
            for e, _, _ in entries:
                if e["field"] == "brief" and e.get("entryId") and e["entryId"] in next_entries:
                    next_entries.pop(e["entryId"], None)
            spans = [(a, b) for e, a, b in entries if e["field"] == field]
            for a, b in reversed(spans[1:]):
                replace(a, b, [])
            a, b = spans[0]
            replace(a, b, block)
        else:
            pos = sections[field] + 1
            need_trailing_blank = pos < len(lines) and bool(lines[pos].strip()) and not lines[pos].startswith(("# ", "## "))
            insert_rows = [newline, *block, *([newline] if need_trailing_blank else [])]
            replace(pos, pos, insert_rows)

    for field in sorted(missing_fields, key=lambda f: section_order[f]):
        block = build_block(field, changes[field])
        missing.extend([newline, _HEADINGS[field] + newline, newline, *block])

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
    if _update_source_labels(root, path, record, lines, moved, newline, entries_state=next_entries):
        state_touched = True
    return "".join(lines), status, brief_change, (next_entries if state_touched else None)


def _apply(root, path, record, *, actor, sources, date=None, text=None, summary=None,
           desk=None, inbox=False, accepted=False):
    body, status, _, _ = _apply_changes(root, path, record, actor=actor, sources=sources, date=date,
                                        text=text, summary=summary, desk=desk, inbox=inbox, accepted=accepted)
    return body, status


def prepare_inbox_update(root, path, record, *, source, date=None, text=None, summary=None, desk=None):
    """Prepare body changes and structured state updates under the importer's lock."""
    return _apply_changes(root, path, record, actor="ai", sources=[source], date=date, text=text,
                          summary=summary, desk=desk, inbox=True)


def inbox_update(root, path, record, *, source, date=None, text=None, summary=None, desk=None):
    """Prepare changes as one body under the importer's revision and write lock."""
    body, status, _, _ = prepare_inbox_update(root, path, record, source=source, date=date,
                                              text=text, summary=summary, desk=desk)
    return body, status


def _publish_stream_write(root, path, before, header, record, body, *, brief_change=None, entries_state=None):
    if not header.endswith((b"\n", b"\r")):
        header += b"\n"
    after = header + body.encode("utf-8")
    saved, _ = storage._parse_record(path, after)
    _layout(saved, strict=True, root=root, state_entries=entries_state)
    state_updates = {}
    if entries_state is not None:
        state_updates["entries"] = entries_state
    if brief_change is not None:
        state_updates["briefHistory"] = next_brief_history(root, record, brief_change)
    if state_updates:
        s_path, s_before, s_after = state_store.prepare_domains(
            root, record["type"], record["id"], state_updates
        )
        storage.publish_transaction(root, [(path, before, after), (s_path, s_before, s_after, path)])
        state_store.apply_revision(root, saved, state_bytes=s_after)
    else:
        storage.replace_bytes(path, before, after)
        state_store.apply_revision(root, saved)
    return read_record_updates(root, path, saved)


def write_update(root, card_id, *, field, text, revision, actor="ai", sources=None, date=None,
                 accepted_manual_revision=None):
    if field not in _HEADINGS or (field == "brief" and date is not None):
        raise ValueError("Выберите brief, desk или event. Дата указывается для события или пункта «На столе».")
    root = Path(root).resolve()
    with storage._write_lock(root):
        path, before, record, header = _stream_card(root, card_id)
        accepted = accepted_manual_revision is not None
        if accepted and (field != "brief" or actor != "ai" or accepted_manual_revision != revision
                         or record["revision"] != revision):
            raise storage.ConflictError("Согласие владельца должно относиться к актуальной версии ручной сводки.")
        kw = {"summary" if field == "brief" else ("desk" if field == "desk" else "text"): text}
        body, _, brief_change, entries_state = _apply_changes(
            root, path, record, actor=actor, sources=[] if sources is None else sources,
            date=date, accepted=accepted, **kw,
        )
        if body == record["body"] and brief_change is None and entries_state is None:
            return read_record_updates(root, path, record)
        if record["revision"] != revision:
            raise storage.ConflictError("Карточка изменилась. Перечитайте её и сверьте правку.")
        return _publish_stream_write(
            root, path, before, header, record, body,
            brief_change=brief_change, entries_state=entries_state,
        )


def close_desk(root, card_id, *, revision, entry_id=None, text=None, actor="ai",
               resolution=None, date=None, sources=None, record_event=True):
    """Remove an item from «## На столе» and optionally log its completion in «## Последнее»."""
    if not entry_id and not (isinstance(text, str) and text.strip()):
        raise ValueError("Укажите entry_id или точный текст пункта «На столе».")
    if actor not in ("ai", "manual"):
        raise ValueError("Укажите автора: ai или manual.")
    if type(record_event) is not bool:
        raise ValueError("Параметр record_event должен быть логическим.")
    root = Path(root).resolve()
    with storage._write_lock(root):
        path, before, record, header = _stream_card(root, card_id)
        if record["revision"] != revision:
            raise storage.ConflictError("Карточка изменилась. Перечитайте её и сверьте правку.")
        entries_state = _load_entries_state(root, record)
        _, entries, _ = _layout(record, strict=True, root=root, state_entries=entries_state)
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
        newline = "\r\n" if "\r\n" in record["body"] else "\n"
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
            event_text = _text(resolution) if resolution is not None else _text(f"Закрыто со стола: {item['text']}")
            ev_sources = sources
            if ev_sources is None:
                ev_sources = [
                    {k: s[k] for k in ("path", "line", "quote") if k in s}
                    for s in item.get("sources", [])
                ] if actor == "ai" else []
            intermediate = {**record, "body": body}
            # Persist pruned entries map so _apply_changes sees the exact updated state.
            body, _, brief_change, updated_entries = _apply_changes(
                root, path, intermediate, actor=actor, sources=ev_sources, date=date, text=event_text,
            )
            if updated_entries is not None:
                if item.get("entryId"):
                    updated_entries.pop(item["entryId"], None)
                next_entries = updated_entries
        return _publish_stream_write(
            root, path, before, header, record, body,
            brief_change=brief_change, entries_state=(next_entries if next_entries != entries_state else None),
        )
