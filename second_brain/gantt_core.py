"""Pure Gantt card brief/event parser and entry writer shared across Gantt modules."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import uuid

from . import entry_matcher, state_store, storage
from .evidence import linked_source, require_event_date, verify_sources
from .markdown_sections import fenced_lines, has_marker
from .plan_core import validate_due


_HEADINGS = {"brief": "Коротко", "latest": "Последнее"}
_OPEN, _END = "<!-- brain-gantt: ", "<!-- /brain-gantt -->"
_REFS = "<!-- brain-gantt-references -->"
_CHANGE = "<!-- brain-gantt-change: "
_MAX_LATEST, _MAX_HISTORY = 12, 5
_STRUCTURAL_ROW = re.compile(r"( <!-- (?:brain-plan-parent|okr-edge-weight|task-readiness): )\{.*\} -->\s*$")
_FOOTER_LINK = r"\[(?:\\.|[^\]\\])*\]\([^)]+\)"
_FOOTER_RE = re.compile(
    rf"^(?:\d{{4}}-\d{{2}}-\d{{2}}|(?:\d{{4}}-\d{{2}}-\d{{2}}\s*·\s*)?{_FOOTER_LINK}(?:\s*·\s*{_FOOTER_LINK})*)$"
)


def _is_footer_line(line):
    stripped = line.strip()
    if not stripped or not _FOOTER_RE.fullmatch(stripped):
        return False
    if len(stripped) == 10 and stripped[4] == "-" and stripped[7] == "-":
        try:
            return validate_due(stripped) is not None
        except ValueError:
            return False
    return True


def _footer_date(footer):
    if not footer:
        return None
    stripped = footer.strip()
    if len(stripped) >= 10 and stripped[4] == "-" and stripped[7] == "-":
        candidate = stripped[:10]
        if len(stripped) == 10 or stripped[10:].lstrip().startswith("·"):
            try:
                return validate_due(candidate)
            except ValueError:
                return None
    return None


def _gantt_entries_state(root, record):
    if root is None or not isinstance(record, dict) or not record.get("id"):
        return {}
    kind = record.get("type")
    if not kind:
        return {}
    present, raw = state_store.get_domain(root, kind, record["id"], "ganttEntries")
    if present:
        if not isinstance(raw, dict):
            location = state_store.relative_path(root, kind, record["id"])
            raise storage.ConflictError(f"Повреждены записи Ганта в файле состояния {location}.")
        return dict(raw)
    if kind == "task":
        arc = state_store.read_archive_state(root, "task", record["id"])
        if isinstance(arc, dict) and isinstance(arc.get("ganttEntries"), dict):
            return dict(arc["ganttEntries"])
    return {}


def _card_base_dir(root, record):
    raw_path = record.get("_path") if isinstance(record, dict) else None
    if root is not None and raw_path:
        try:
            rel = Path(raw_path).resolve().parent.relative_to(Path(root).resolve()).as_posix()
            return "" if rel == "." else rel
        except ValueError:
            pass
    kind = record.get("type") if isinstance(record, dict) else None
    return {
        "task": "Tasks",
        "plan": "Plans",
        "objective": "Plans/OKR/Objectives",
        "key_result": "Plans/OKR",
        "gantt_group": "Plans/Groups",
    }.get(kind, "")


def _payload(line, prefix, number):
    try:
        if not line.endswith(" -->"):
            raise ValueError
        value = json.loads(line[len(prefix):-4])
        if not isinstance(value, dict):
            raise ValueError
        return value
    except ValueError as error:
        raise storage.ConflictError(f"Повреждена служебная отметка Ганта, строка {number}.") from error


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _text(lines):
    # Older cards can contain a pasted vertical tab. splitlines(keepends=True)
    # preserves it; only physical Markdown newlines were used for the digest.
    return "".join(lines).replace("\r\n", "\n").replace("\r", "\n").strip()


def _source_keys(sources):
    # A file rename or inserted lines leave the cited passage and its stable ID intact.
    return {(s["id"], s["ref"], s["quote"]) for s in sources}


def _window(lines, field, code, base):
    title = "## " + _HEADINGS[field]
    starts = [n for n, line in enumerate(lines) if n not in code and line.rstrip() == title]
    if len(starts) > 1:
        raise storage.ConflictError(f"Повтор раздела «{_HEADINGS[field]}», строка {base + starts[1]}.")
    if not starts:
        return None
    begin = starts[0] + 1
    end = next((n for n in range(begin, len(lines)) if n not in code and re.match(r"^#{1,2}\s", lines[n])), len(lines))
    return begin, end


def _empty():
    return {"text": "", "author": None, "manual": False, "updated": None, "sources": []}


def _initial_empty_brief(entry, lines, code, *, record=None, root=None):
    """Recognize only the exact empty first save written by earlier editors."""
    if entry["author"] != "manual" or entry["text"] or entry["sources"] or not entry["updated"]:
        return False
    expected = {"field": "brief", "actor": "manual", "updated": entry["updated"], "entryId": None,
                "before": "", "after": "", "beforeAuthor": None, "beforeManual": False,
                "beforeSources": [], "sources": [], "beforeDate": None, "date": None}
    return [c for c in _changes_for(record, lines, code, root=root) if c.get("field") == "brief"] == [expected]


def _journal_regions(lines):
    protected, append_at = fenced_lines(lines)
    # Older writers could append a structural row inside the final journal
    # section. It still belongs to the plan or KR, even before its next edit.
    for i, line in enumerate(lines):
        found = _STRUCTURAL_ROW.search(line) if line.startswith("- ") else None
        if found and has_marker(line, found[1]):
            protected.add(i)
    return protected, append_at


def _entries(lines, field, *, code=None, base=1, bounds=None, record=None, root=None):
    """Read managed text (legacy comments OR pure CommonMark + Settings/State/) and owner prose."""
    if code is None:
        code, _ = _journal_regions(lines)
    if bounds is None:
        bounds = _window(lines, field, code, base)
    if bounds is None:
        return []
    pos, end = bounds
    entries = []
    clean_items = []  # (entries_idx, text, footer)
    claimed_ids = set()
    native = []
    saved_ids = set()
    while pos < end:
        if pos in code or not lines[pos].strip():
            pos += 1
            continue
        begin = pos
        line = lines[pos].rstrip("\r\n")
        if line.startswith(_OPEN):
            meta = _payload(line, _OPEN, base + pos)
            refs = next((n for n in range(pos + 1, end) if n not in code and lines[n].rstrip() == _REFS), end)
            close = next((n for n in range(refs + 1, end) if n not in code and lines[n].rstrip() == _END), end)
            if close == end or any(n not in code and (lines[n].startswith(_OPEN) or
                                   (n != refs and lines[n].rstrip() in (_REFS, _END))) for n in range(pos + 1, close)):
                raise storage.ConflictError(f"Проверьте границы текста в разделе «{_HEADINGS[field]}», строка {base + pos}.")
            text = _text(lines[pos + 1:refs])
            footer = _text(lines[refs + 1:close])
            modified = _digest(text + "\0" + footer) != meta.get("digest")
            references_edited = meta.get("footerDigest") is not None and _digest(footer) != meta["footerDigest"]
            if modified and code:
                text = _text(lines[n] for n in range(pos + 1, refs) if n not in code)
                footer = _text(lines[n] for n in range(refs + 1, close) if n not in code)
            try:
                author = "manual" if modified else meta["author"]
                if author not in ("manual", "ai"):
                    raise ValueError
                entry = {"text": text, "author": author, "manual": author == "manual",
                         "updated": None if modified else meta["updated"],
                         "sources": [] if modified else [linked_source(s, allow_originals=True) for s in meta["sources"]]}
                if not modified and author == "ai" and meta.get("acceptedByOwner") is True:
                    entry.update(manual=True, acceptedByOwner=True)
                if field == "latest":
                    entry.update(id=meta["id"], date=validate_due(meta.get("date")))
                    if not isinstance(entry["id"], str) or not entry["id"]:
                        raise ValueError
                if references_edited:
                    # The footer is visible in Obsidian. Preserve hand-edited references as prose.
                    date_part, _, refs = footer.partition(" · ")
                    if field == "latest":
                        try:
                            entry["date"] = validate_due(date_part or None)
                        except ValueError:
                            entry["date"], refs = None, footer
                    else:
                        refs = footer
                    if refs:
                        entry["text"] = "\n\n".join(filter(None, (text, refs)))
            except (KeyError, TypeError, ValueError) as error:
                raise storage.ConflictError(f"Проверьте служебные поля Ганта, строка {base + pos}.") from error
            if field == "brief" and _initial_empty_brief(entry, lines, code, record=record, root=root):
                entry = _empty()
            if field == "brief":
                claimed_ids.add("brief")
            elif field == "latest":
                if entry["id"] in saved_ids:
                    raise storage.ConflictError("В разделе «Последнее» повторяется ID записи.")
                saved_ids.add(entry["id"])
                claimed_ids.add(entry["id"])
            pos = close + 1
            entries.append((entry, begin, pos))
        else:
            footer = ""
            raw_for_digest = None
            if field == "brief":
                while pos < end and (pos in code or not lines[pos].startswith(_OPEN)):
                    if pos not in code and lines[pos].strip() in (_END, _REFS):
                        raise storage.ConflictError(f"Проверьте границы полей Ганта, строка {base + pos}.")
                    pos += 1
                while pos > begin and not lines[pos - 1].strip():
                    pos -= 1
                non_code = [n for n in range(begin, pos) if n not in code]
                if len(non_code) > 1 and _is_footer_line(lines[non_code[-1]]):
                    footer_pos = non_code[-1]
                    footer = lines[footer_pos].strip()
                    text = _text(lines[n] for n in non_code[:-1])
                    raw_for_digest = _text(lines[begin:footer_pos])
                else:
                    text = _text(lines[n] for n in non_code)
                    raw_for_digest = _text(lines[begin:pos])
            else:
                # In ## Последнее, split clean CommonMark entries by blank lines or trailing footer lines.
                footer_idx = None
                while pos < end:
                    if pos not in code:
                        stripped = lines[pos].strip()
                        if stripped in (_END, _REFS):
                            raise storage.ConflictError(f"Проверьте границы полей Ганта, строка {base + pos}.")
                        if lines[pos].startswith(_OPEN):
                            break
                        if not stripped:
                            break
                        if pos > begin and _is_footer_line(lines[pos]):
                            footer = stripped
                            footer_idx = pos
                            pos += 1
                            break
                    pos += 1
                text_end = footer_idx if footer_idx is not None else pos
                non_code = [n for n in range(begin, text_end) if n not in code]
                text = _text(lines[n] for n in non_code)
                raw_for_digest = _text(lines[begin:text_end])
                if not text and footer:
                    text, footer = footer, ""
                    raw_for_digest = text
                while pos > begin and not lines[pos - 1].strip():
                    pos -= 1
            entry = {**_empty(), "text": text, "author": "manual", "manual": True}
            if field == "latest":
                entry["date"] = _footer_date(footer)
            clean_items.append((len(entries), text, footer, raw_for_digest))
            entries.append((entry, begin, pos))
    if field == "brief" and len(entries) > 1:
        raise storage.ConflictError("Проверьте отдельные фрагменты в разделе «Коротко».")

    # Match clean CommonMark items against Settings/State/<kind>/<id>.json["ganttEntries"] (§9.2.В).
    if clean_items:
        gantt_state = _gantt_entries_state(root, record)
        unclaimed = {
            eid: meta for eid, meta in gantt_state.items()
            if eid not in claimed_ids and isinstance(meta, dict) and meta.get("field") == field and not meta.get("deleted")
        }
        base_dir = _card_base_dir(root, record)
        if field == "brief":
            entries_idx, c_text, c_footer, c_raw = clean_items[0]
            sto = unclaimed.get("brief")
            if sto is not None:
                if sto.get("textSnapshot") == "" and not c_footer and _is_footer_line(c_text):
                    c_footer, c_text, c_raw = c_text, "", ""
                digests = {_digest(c_raw + "\0" + c_footer), entry_matcher.text_digest(c_raw, c_footer)}
                expected = {d for d in (sto.get("digest"), sto.get("textDigest")) if isinstance(d, str) and d}
                if digests & expected:
                    author = sto.get("author")
                    if author not in ("manual", "ai"):
                        raise storage.ConflictError("Проверьте служебные поля Ганта в файле состояния.")
                    row = {
                        "text": c_text,
                        "author": author,
                        "manual": author == "manual",
                        "updated": sto.get("updated"),
                        "sources": [linked_source(s, allow_originals=True) for s in sto.get("sources", [])],
                    }
                    if author == "ai" and sto.get("acceptedByOwner") is True:
                        row.update(manual=True, acceptedByOwner=True)
                    entries[entries_idx] = (row, entries[entries_idx][1], entries[entries_idx][2])
        else:
            if unclaimed:
                visible_payload = []
                for _, c_text, c_footer, c_raw in clean_items:
                    f_date = _footer_date(c_footer)
                    visible_payload.append({
                        "field": "latest",
                        "text": c_raw,
                        "footer": c_footer,
                        "date": f_date if f_date is not None else entry_matcher.extract_date_prefix(c_text),
                        "footerLinks": entry_matcher.extract_footer_links(f"{c_text}\n{c_footer}", base_dir=base_dir),
                    })
                stored_payload = []
                for eid, meta in unclaimed.items():
                    meta_links = meta.get("footerLinks")
                    if not isinstance(meta_links, list):
                        meta_links = entry_matcher.extract_footer_links(meta.get("footer", ""), base_dir=base_dir)
                    stored_payload.append({
                        "_entryId": eid,
                        "_meta": meta,
                        "field": "latest",
                        "date": meta.get("date"),
                        "digest": meta.get("digest"),
                        "textDigest": meta.get("textDigest"),
                        "textSnapshot": meta.get("textSnapshot", ""),
                        "footer": meta.get("footer", ""),
                        "footerLinks": meta_links,
                    })
                matches, _ = entry_matcher.match_visible_entries(visible_payload, stored_payload)
                for v_idx, sto, edited in matches:
                    entries_idx, c_text, c_footer, _ = clean_items[v_idx]
                    row, b_idx, e_idx = entries[entries_idx]
                    if sto is None:
                        native.append(row)
                        continue
                    eid = sto["_entryId"]
                    meta = sto["_meta"]
                    if eid in saved_ids:
                        raise storage.ConflictError("В разделе «Последнее» повторяется ID записи.")
                    saved_ids.add(eid)
                    if not edited:
                        author = meta.get("author")
                        if author not in ("manual", "ai"):
                            raise storage.ConflictError("Проверьте служебные поля Ганта в файле состояния.")
                        row = {
                            "id": eid,
                            "text": c_text,
                            "author": author,
                            "manual": author == "manual",
                            "updated": meta.get("updated"),
                            "date": validate_due(meta.get("date")),
                            "sources": [linked_source(s, allow_originals=True) for s in meta.get("sources", [])],
                        }
                        if author == "ai" and meta.get("acceptedByOwner") is True:
                            row.update(manual=True, acceptedByOwner=True)
                    else:
                        f_date = _footer_date(c_footer)
                        row = {
                            "id": eid,
                            "text": c_text,
                            "author": "manual",
                            "manual": True,
                            "updated": None,
                            "date": f_date if f_date is not None else validate_due(meta.get("date")),
                            "sources": [linked_source(s, allow_originals=True) for s in meta.get("sources", [])],
                        }
                    entries[entries_idx] = (row, b_idx, e_idx)
            else:
                for entries_idx, _, _, _ in clean_items:
                    native.append(entries[entries_idx][0])

    if native:
        for change in _changes_for(record, lines, code, root=root):
            if change.get("field") == "latest" and isinstance(change.get("entryId"), str):
                saved_ids.add(change["entryId"])
        number = 1
        for entry in native:
            while f"markdown-{number}" in saved_ids:
                number += 1
            entry["id"] = f"markdown-{number}"
            number += 1
    return entries


def _clean_block_and_meta(entry, field, root, task_path, newline):
    meta = {key: value for key, value in entry.items() if key not in ("text", "manual")}
    meta["field"] = field
    meta["sources"] = [{k: v for k, v in source.items() if k != "href"} for source in meta["sources"]]
    refs = [storage.markdown_link(f"{PurePosixPath(s['path']).stem} · {s['line']}", root / s["path"], task_path.parent)
            for s in meta["sources"]]
    footer = " · ".join(filter(None, [meta.get("date"), *refs]))
    base_dir = task_path.parent.relative_to(root).as_posix()
    meta["footer"] = footer
    meta["footerLinks"] = entry_matcher.extract_footer_links(footer, base_dir="" if base_dir == "." else base_dir)
    meta["digest"] = _digest(entry["text"] + "\0" + footer)
    meta["footerDigest"] = _digest(footer)
    meta["textDigest"] = entry_matcher.text_digest(entry["text"], footer)
    meta["textSnapshot"] = entry["text"]
    if not entry["text"] and not footer:
        return "", meta
    out = entry["text"].split("\n") if entry["text"] else []
    if footer:
        out.append(footer)
    return newline.join([*out, ""]), meta


def _block(entry, root, task_path, newline):
    field = "latest" if "id" in entry else "brief"
    rendered, _ = _clean_block_and_meta(entry, field, root, task_path, newline)
    return rendered


def _changes(lines, code=None, base=1, *, with_lines=False):
    if code is None:
        code, _ = fenced_lines(lines)
    changes = []
    for n, line in enumerate(lines):
        if n not in code and line.startswith(_CHANGE):
            change = _payload(line.strip(), _CHANGE, base + n)
            if with_lines:
                change["line"] = base + n
            changes.append(change)
    return changes


def _changes_for(record, lines, code=None, base=1, *, root=None, with_lines=False):
    if root is not None and record is not None:
        present, raw = state_store.get_domain(root, record["type"], record["id"], "ganttHistory")
        if present:
            location = state_store.relative_path(root, record["type"], record["id"])
            if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
                raise storage.ConflictError(f"Повреждена служебная история Ганта в файле состояния {location}.")
            return [dict(item) for item in raw]
    return _changes(lines, code, base, with_lines=with_lines)


def _prepare_history(root, record, lines, change, *, gantt_entries=None):
    existing = _changes_for(record, lines, root=root)
    updates = {"ganttHistory": [*existing, change]}
    if gantt_entries is not None:
        updates["ganttEntries"] = gantt_entries
    return state_store.prepare_domains(root, record["type"], record["id"], updates)


def _deleted():
    return {**_empty(), "author": "manual", "manual": True, "deleted": True}


def _row_fields(record, *, all_entries=False, with_lines=False, all_history=False, root=None):
    lines = record["body"].splitlines(keepends=True)
    base = record["body_start"]
    code, _ = _journal_regions(lines)
    changes = _changes_for(record, lines, code, base, root=root, with_lines=with_lines)
    brief = _entries(lines, "brief", code=code, base=base, record=record, root=root)
    if brief:
        summary = brief[0][0]
        if with_lines:
            summary["line"] = base + brief[0][1] + int(lines[brief[0][1]].startswith(_OPEN))
    elif any(c.get("field") == "brief" for c in changes):
        summary = _deleted()
    else:
        summary = _empty()
    latest = []
    for entry, start, _ in _entries(lines, "latest", code=code, base=base, record=record, root=root):
        if with_lines:
            entry["line"] = base + start + int(lines[start].startswith(_OPEN))
        latest.append(entry)
    latest.sort(key=lambda entry: entry["date"] or "", reverse=True)
    total = len(latest)
    if all_entries:
        known = {e["id"] for e in latest}
        for change in reversed(changes):
            identifier = change.get("entryId")
            if change.get("field") == "latest" and identifier and identifier not in known:
                latest.append({**_deleted(), "id": identifier, "date": None})
                known.add(identifier)
    else:
        latest = latest[:_MAX_LATEST]
    return {"brief": summary, "latest": latest, "latestTotal": total,
            "history": (changes if all_history else changes[-_MAX_HISTORY:])[::-1], "historyTotal": len(changes)}


def _write_history(lines, change, newline):
    entry = _CHANGE + storage.comment_json(change) + " -->" + newline
    code, append_at = fenced_lines(lines)
    last = next((n for n in reversed(range(len(lines))) if n not in code and lines[n].startswith(_CHANGE)), None)
    if last is None:
        lines.insert(append_at, newline + "## История Ганта" + newline + newline + entry)
    else:
        if not lines[last].endswith(("\r", "\n")):
            entry = newline + entry
        lines.insert(last + 1, entry)


def write_entry(root, path, data, lines, newline, updated, accepted_manual_revision, *, record=None, state_out=None):
    field, actor, entry_id = data["field"], data["actor"], data.get("entryId")
    text = data.get("text")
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
    code, append_at = _journal_regions(lines)
    bounds = _window(lines, field, code, 1)
    entries = _entries(lines, field, bounds=bounds, code=code, record=record, root=root) if bounds else []
    gantt_state = _gantt_entries_state(root, record)
    old = None
    previous = _empty()
    if field == "brief":
        if entry_id is not None:
            raise ValueError("ID события допустим только для поля latest.")
        old = entries[0] if entries else None
        if not old and any(c.get("field") == "brief" for c in _changes_for(record, lines, code, root=root)):
            previous = _deleted()
    elif entry_id is not None:
        old = next((row for row in entries if row[0]["id"] == entry_id), None)
        if not old:
            if not any(c.get("field") == "latest" and c.get("entryId") == entry_id for c in _changes_for(record, lines, code, root=root)):
                raise storage.ConflictError("Событие не найдено. Перечитайте карточку.")
            previous = _deleted()
    if old:
        previous = old[0]
    accepted = accepted_manual_revision is not None
    if accepted and not previous["manual"]:
        raise storage.ConflictError("У этой записи нет защищённой правки для согласования.")
    if actor == "ai" and previous["manual"] and not accepted:
        raise storage.ConflictError("Поле защищено решением владельца. Согласуйте новую формулировку.")
    if actor == "manual" and "sources" not in data:
        sources = [{k: v for k, v in src.items() if k != "href"} for src in previous["sources"]]
    else:
        sources = verify_sources(root, data.get("sources", []), allow_originals=True)
    if actor == "ai" and not sources:
        raise ValueError("Для записи ИИ требуется ссылка на строку источника.")
    if field == "brief" and not text and not sources and previous["author"] is None:
        return None
    entry = {"text": text, "author": actor, "manual": actor == "manual", "sources": sources, "updated": updated}
    if accepted:
        entry.update(manual=True, acceptedByOwner=True)
    if field == "latest":
        is_managed_old = old is not None and (lines[old[1]].startswith(_OPEN) or (entry_id in gantt_state))
        existing_id = entry_id if (old is None or is_managed_old) else None
        entry.update(id=existing_id or str(uuid.uuid4()), date=validate_due(data.get("date", previous.get("date"))))

    def same_as(candidate):
        return (candidate["text"] == text and candidate["author"] == actor
                and candidate.get("date") == entry.get("date") and _source_keys(candidate["sources"]) == _source_keys(sources))

    candidates = [previous] if old or entry_id is not None else [e for e, _, _ in entries]
    if any(same_as(candidate) for candidate in candidates):
        return None
    if actor == "ai" and field == "latest" and entry["date"]:
        if not (accepted and previous.get("date") == entry["date"]):
            require_event_date(entry["date"], sources)
    if actor == "ai" and field == "latest" and entry_id is None:
        protected = {e["id"] for e, _, _ in entries if e["manual"]}
        live = {e["id"] for e, _, _ in entries}
        for change in _changes_for(record, lines, code, root=root):
            if (change.get("field") == "latest" and (change["entryId"] in protected or change["entryId"] not in live)
                    and change["after"] == text and change.get("date") == entry.get("date")
                    and _source_keys(change.get("sources", [])) == _source_keys(sources)):
                raise storage.ConflictError("Владелец исправил или удалил это событие.")
    block, meta = _clean_block_and_meta(entry, field, root, path, newline)
    next_gantt_state = dict(gantt_state)
    state_key = "brief" if field == "brief" else entry["id"]
    if field == "brief" and not block:
        next_gantt_state.pop("brief", None)
    else:
        next_gantt_state[state_key] = meta
    if state_out is not None:
        state_out["ganttEntries"] = next_gantt_state

    block_lines = block.splitlines(keepends=True) if block else []
    if old:
        protected = [lines[n] for n in range(old[1], old[2]) if n in code] if previous["updated"] is None else []
        need_sep = (
            field == "latest" and bool(block_lines) and old[2] < len(lines)
            and bool(lines[old[2]].strip()) and not lines[old[2]].startswith(("# ", "## "))
        )
        lines[old[1]:old[2]] = [*block_lines, *([newline] if need_sep else []), *protected]
    elif bounds:
        if block_lines:
            need_sep = (
                bounds[0] < len(lines) and bool(lines[bounds[0]].strip())
                and not lines[bounds[0]].startswith(("# ", "## "))
            )
            lines[bounds[0]:bounds[0]] = [newline, *block_lines, *([newline] if need_sep else [])]
    else:
        if block_lines:
            section = newline + "## " + _HEADINGS[field] + newline + newline + block
            lines[append_at:append_at] = section.splitlines(keepends=True)
    change = {"entryId": entry.get("id"), "before": previous["text"], "after": text,
              "beforeAuthor": previous["author"], "beforeManual": previous["manual"],
              "beforeSources": previous["sources"], "sources": sources,
              "beforeDate": previous.get("date"), "date": entry.get("date")}
    if accepted:
        change.update(acceptedByOwner=True, acceptedManualRevision=accepted_manual_revision)
    return change
