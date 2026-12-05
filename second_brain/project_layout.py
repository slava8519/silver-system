"""Read-only parser for direction/project brief, desk, and event sections in Markdown cards."""

from hashlib import sha256
import json
import re

from . import state_store, storage
from .markdown_sections import prose_lines
from .plan_core import validate_due


_HEADINGS = {"brief": "## Коротко", "desk": "## На столе", "event": "## Последнее"}
_COMPACT_ENTRY = "<!-- brain-entry: "
_COMPACT_ID = re.compile(r"[A-Za-z0-9_-]{3,64}")
_BULLET = re.compile(r"^[-*+]\s+(.*)$")
_ENTRY = "<!-- brain-project-entry: "
_LINKS = "<!-- brain-project-links -->"
_END = "<!-- /brain-project-entry -->"
_SECTION_END = "<!-- /brain-project-section -->"
_HISTORY = "<!-- brain-project-brief-change: "
_HISTORY_TITLE = "## История сводки проекта"


def _digest(text):
    return sha256(text.encode()).hexdigest()


def _row(text, field, line, end, **fields):
    return {"field": field, "text": text, "line": line, "end": end,
            "author": "manual", "manual": True, "date": None,
            "sources": [], "updated": None, **fields}


def validate_entry_meta(entry_id, meta):
    if (not isinstance(entry_id, str) or not _COMPACT_ID.fullmatch(entry_id)
            or not isinstance(meta, dict)
            or meta.get("field") not in _HEADINGS
            or meta.get("author") not in ("ai", "manual")
            or not isinstance(meta.get("updated"), str) or not meta["updated"].strip()
            or not isinstance(meta.get("sources"), list) or len(meta["sources"]) > 8
            or not isinstance(meta.get("footer", ""), str)
            or not isinstance(meta.get("digest"), str) or not meta["digest"]):
        raise ValueError("Проверьте метаданные записи в структурированном состоянии.")
    validate_due(meta.get("date"))
    if "acceptedByOwner" in meta and type(meta["acceptedByOwner"]) is not bool:
        raise ValueError("Проверьте отметку согласия владельца в метаданных записи.")
    for source in meta["sources"]:
        if (not isinstance(source, dict) or type(source.get("line")) is not int or source["line"] < 1
                or not all(isinstance(source.get(key), str) for key in ("quote", "path", "id", "ref"))):
            raise ValueError("Проверьте источники записи в структурированном состоянии.")
    return meta


def validate_entries(entries):
    if not isinstance(entries, dict):
        raise ValueError("Проверьте каталог записей в структурированном состоянии.")
    return {entry_id: validate_entry_meta(entry_id, meta) for entry_id, meta in entries.items()}


def _resolve_state_entries(record, root, state_entries):
    if state_entries is not None:
        return state_entries
    origin = record.get("archiveOrigin")
    if isinstance(origin, dict) and isinstance(origin.get("entries"), dict):
        return origin["entries"]
    body = record.get("body", "")
    if isinstance(body, str) and body.startswith("<!-- brain-history-origin: "):
        first = body.splitlines()[0]
        if first.endswith(" -->"):
            try:
                parsed_origin = json.loads(first[len("<!-- brain-history-origin: "):-4])
                if isinstance(parsed_origin, dict) and isinstance(parsed_origin.get("entries"), dict):
                    return parsed_origin["entries"]
            except ValueError:
                pass
    kind = record.get("type")
    entity_id = record.get("id")
    if root is not None and kind in ("project", "direction") and entity_id:
        present, raw = state_store.get_domain(root, kind, entity_id, "entries")
        if present:
            return validate_entries(raw)
    return {}


def _sections(lines):
    """Headings in examples and ambiguous legacy headings are ordinary Markdown."""
    headings = {title: field for field, title in _HEADINGS.items()}
    sections = {}
    visible = dict(prose_lines(
        lines, keep_markers=(_COMPACT_ENTRY, _ENTRY, _LINKS, _END, _SECTION_END, _HISTORY)
    ))
    code = set(range(len(lines))).difference(visible)
    for i, line in visible.items():
        if line in headings:
            field = headings[line]
            sections[field] = None if field in sections else i
    return sections, code, visible


def _entry(lines, begin, field, base, code):
    line = lines[begin]
    meta = json.loads(line[len(_ENTRY):-4])
    refs = lines.index(_LINKS, begin + 1)
    close = lines.index(_END, refs + 1)
    if (not line.endswith(" -->") or meta["author"] not in ("ai", "manual")
            or not isinstance(meta["sources"], list) or len(meta["sources"]) > 8
            or close in code or any(n in code or lines[n].startswith((_COMPACT_ENTRY, _ENTRY, _END, _SECTION_END, "## ", "# "))
                                    for n in range(begin+1, close))):
        raise ValueError
    for source in meta["sources"]:
        if (not isinstance(source, dict) or type(source["line"]) is not int or source["line"] < 1
                or not all(isinstance(source[key], str) for key in ("quote", "path", "id", "ref"))):
            raise ValueError
    text = "\n".join(lines[begin+1:refs]).strip()
    footer = "\n".join(lines[refs+1:close])
    modified = meta["digest"] != _digest(text + "\0" + footer)
    attribution = {}
    if not modified:
        attribution = {"author": meta["author"], "manual": meta["author"] == "manual",
                       "updated": meta["updated"], "sources": meta["sources"]}
        if meta.get("acceptedByOwner") is True:
            attribution.update(manual=True, acceptedByOwner=True)
    date = None if modified and footer != meta.get("footer") else validate_due(meta.get("date"))
    row = _row(text, field, base+begin+1, base+max(begin+1, refs-1), date=date, **attribution)
    return row, refs, close


def _compact_entry(lines, begin, field, base, code, state_entries):
    line = lines[begin]
    if not line.endswith(" -->"):
        raise ValueError
    entry_id = line[len(_COMPACT_ENTRY):-4].strip()
    if not _COMPACT_ID.fullmatch(entry_id) or entry_id not in state_entries:
        raise ValueError
    meta = validate_entry_meta(entry_id, state_entries[entry_id])
    if meta["field"] != field:
        raise ValueError
    text_idx = begin + 1
    if (text_idx >= len(lines) or text_idx in code or not lines[text_idx].strip()
            or lines[text_idx].startswith((_COMPACT_ENTRY, _ENTRY, _END, _SECTION_END, "## ", "# "))):
        raise ValueError
    raw_text = lines[text_idx]
    if field == "desk":
        match = _BULLET.match(raw_text)
        text = match[1].strip() if match else raw_text.strip()
    else:
        text = raw_text.strip()
    expected_footer = meta.get("footer", "")
    close = text_idx
    footer = ""
    if expected_footer and text_idx + 1 < len(lines) and (text_idx + 1) not in code:
        if lines[text_idx + 1] == expected_footer:
            footer = lines[text_idx + 1]
            close = text_idx + 1
    modified = meta["digest"] != _digest(text + "\0" + footer)
    attribution = {}
    if not modified:
        attribution = {"author": meta["author"], "manual": meta["author"] == "manual",
                       "updated": meta["updated"], "sources": [dict(s) for s in meta["sources"]]}
        if meta.get("acceptedByOwner") is True:
            attribution.update(manual=True, acceptedByOwner=True)
    date = None if modified and footer != expected_footer else validate_due(meta.get("date"))
    row = _row(text, field, base + text_idx, base + text_idx, date=date,
               entryId=entry_id, compact=True, **attribution)
    return row, close


def _layout(record, *, strict=False, warnings=None, root=None, state_entries=None):
    """Ranges are zero-based; public citation coordinates are absolute, one-based."""
    lines = record["body"].splitlines()
    base = record["body_start"]
    headings = {title: field for field, title in _HEADINGS.items()}
    sections, code, visible = _sections(lines)
    entries, hidden = [], set()
    loaded_state = None
    field = None
    i = 0
    while i < len(lines):
        if i in code:
            i += 1
            continue
        line = visible[i]
        if line in headings:
            candidate = headings[line]
            field = candidate if sections[candidate] == i else None
            if field:
                hidden.add(base + i)
        elif line.startswith(_HISTORY) or line == _HISTORY_TITLE:
            hidden.add(base + i)
            field = None
        elif line == _SECTION_END:
            hidden.add(base + i)
            field = None
        elif line.startswith(("# ", "## ")):
            field = None
        elif (not field and line.startswith((_COMPACT_ENTRY, _ENTRY))) or line == _END:
            hidden.add(base + i)
        elif line == _LINKS:
            # The owner may have renamed the enclosing section. Its ordinary
            # prose is still visible; service metadata and link footers are not.
            hidden.add(base + i)
            if i+2 < len(lines) and lines[i+2] == _END:
                i += 1
                hidden.add(base + i)
        elif field and line.startswith(_COMPACT_ENTRY):
            begin = i
            try:
                if loaded_state is None:
                    loaded_state = _resolve_state_entries(record, root, state_entries)
                entry, close = _compact_entry(lines, begin, field, base, code, loaded_state)
            except (IndexError, KeyError, TypeError, ValueError, storage.ConflictError) as error:
                message = f"Проверьте разметку истории в строке {base+begin}."
                if strict:
                    raise storage.ConflictError(message) from error
                if warnings is not None and len(warnings) < 5:
                    warnings.append(message)
                hidden.add(base + begin)
                if begin + 1 < len(lines) and (begin + 1) not in code and lines[begin + 1].strip() and not lines[begin + 1].startswith(
                        (_COMPACT_ENTRY, _ENTRY, _SECTION_END, "# ", "## ")):
                    hidden.add(base + begin + 1)
                    i = begin + 1
                    if (begin + 2 < len(lines) and (begin + 2) not in code and lines[begin + 2].strip()
                            and not lines[begin + 2].lstrip().startswith(
                                (_COMPACT_ENTRY, _ENTRY, _SECTION_END, "# ", "## ", "- "))):
                        hidden.add(base + begin + 2)
                        i = begin + 2
                i += 1
                continue
            entries.append((entry, begin, close + 1))
            hidden.add(base + begin)
            if close > begin + 1:
                hidden.add(base + close)
            i = close
        elif field and line.startswith(_ENTRY):
            begin = i
            try:
                entry, refs, close = _entry(lines, begin, field, base, code)
            except (IndexError, KeyError, TypeError, ValueError) as error:
                message = f"Проверьте разметку истории проекта в строке {base+begin}."
                if strict:
                    raise storage.ConflictError(message) from error
                if warnings is not None and len(warnings) < 5:
                    warnings.append(message)
                # Leave an unverified block out of search and continue with the
                # next independent entry or heading. Keep its original bytes.
                i += 1
                while i < len(lines) and not lines[i].startswith((_COMPACT_ENTRY, _ENTRY, _SECTION_END, "# ", "## ")):
                    i += 1
                    if lines[i-1] == _END:
                        break
                hidden.update(range(base + begin, base + i))
                continue
            entries.append((entry, begin, close+1))
            hidden.add(base + begin)
            hidden.update(range(base+refs, base+close+1))
            i = close
        elif field and line.strip():
            begin = i
            if field == "desk":
                bullet = _BULLET.match(line)
                if bullet:
                    while (i + 1 < len(lines) and i + 1 not in code and lines[i + 1].strip()
                           and lines[i + 1].startswith(("  ", "\t"))
                           and not lines[i + 1].startswith(("# ", "## ", _COMPACT_ENTRY, "<!-- brain-project", _END, _SECTION_END))):
                        i += 1
                    first_text = bullet[1].strip()
                    rest = [visible[n].strip() for n in range(begin + 1, i + 1)]
                    text = "\n".join([first_text, *rest]).strip()
                    entries.append((_row(text, field, base + begin, base + i), begin, i + 1))
                else:
                    while (i + 1 < len(lines) and i + 1 not in code and lines[i + 1].strip()
                           and not _BULLET.match(lines[i + 1])
                           and not lines[i + 1].startswith(("# ", "## ", _COMPACT_ENTRY, "<!-- brain-project", _END, _SECTION_END))):
                        i += 1
                    text = "\n".join(visible[n] for n in range(begin, i + 1)).strip()
                    entries.append((_row(text, field, base + begin, base + i), begin, i + 1))
            else:
                while i + 1 < len(lines) and i+1 not in code and lines[i+1].strip() and not lines[i+1].startswith(
                        ("# ", "## ", _COMPACT_ENTRY, "<!-- brain-project", _END, _SECTION_END)):
                    i += 1
                text = "\n".join(visible[n] for n in range(begin, i+1)).strip()
                entries.append((_row(text, field, base+begin, base+i), begin, i+1))
        i += 1
    return sections, entries, hidden


def projection(record, *, root=None, state_entries=None):
    _, entries, hidden = _layout(record, root=root, state_entries=state_entries)
    return [row for row, _, _ in entries if row["text"]], hidden
