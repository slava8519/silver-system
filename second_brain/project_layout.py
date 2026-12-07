"""Read-only parser for direction/project brief, desk, and event sections in Markdown cards."""

from hashlib import sha256
import json
from pathlib import Path
import re

from . import entry_matcher, state_store, storage
from .markdown_sections import prose_lines
from .plan_core import validate_due


SECTION_HEADINGS = {"brief": "## Коротко", "desk": "## На столе", "event": "## Последнее"}
COMPACT_ENTRY_MARKER = "<!-- brain-entry: "
_COMPACT_ID = re.compile(r"[A-Za-z0-9_-]{3,64}")
_BULLET = re.compile(r"^[-*+]\s+(.*)$")
_FOOTER_LINK = r"\[(?:\\.|[^\]\\])*\]\([^)]+\)"
_FOOTER_RE = re.compile(
    rf"^(?:\d{{4}}-\d{{2}}-\d{{2}}|(?:\d{{4}}-\d{{2}}-\d{{2}}\s*·\s*)?{_FOOTER_LINK}(?:\s*·\s*{_FOOTER_LINK})*)$"
)
ENTRY_MARKER = "<!-- brain-project-entry: "
LINKS_MARKER = "<!-- brain-project-links -->"
ENTRY_END_MARKER = "<!-- /brain-project-entry -->"
SECTION_END_MARKER = "<!-- /brain-project-section -->"
HISTORY_MARKER = "<!-- brain-project-brief-change: "
HISTORY_TITLE = "## История сводки проекта"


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


def entry_digest(text):
    return sha256(text.encode()).hexdigest()


def make_entry_row(text, field, line, end, **fields):
    return {"field": field, "text": text, "line": line, "end": end,
            "author": "manual", "manual": True, "date": None,
            "sources": [], "updated": None, **fields}


def validate_entry_meta(entry_id, meta):
    if (not isinstance(entry_id, str) or not _COMPACT_ID.fullmatch(entry_id)
            or not isinstance(meta, dict)
            or meta.get("field") not in SECTION_HEADINGS
            or meta.get("author") not in ("ai", "manual")
            or not isinstance(meta.get("updated"), str) or not meta["updated"].strip()
            or not isinstance(meta.get("sources"), list) or len(meta["sources"]) > 8
            or not isinstance(meta.get("footer", ""), str)
            or not isinstance(meta.get("digest"), str) or not meta["digest"]):
        raise ValueError("Проверьте метаданные записи в структурированном состоянии.")
    validate_due(meta.get("date"))
    if "acceptedByOwner" in meta and type(meta["acceptedByOwner"]) is not bool:
        raise ValueError("Проверьте отметку согласия владельца в метаданных записи.")
    if "footerLinks" in meta and (not isinstance(meta["footerLinks"], list) or not all(isinstance(x, str) for x in meta["footerLinks"])):
        raise ValueError("Проверьте ссылки оснований в метаданных записи.")
    if "textDigest" in meta and not isinstance(meta["textDigest"], str):
        raise ValueError("Проверьте digest текста в метаданных записи.")
    if "textSnapshot" in meta and not isinstance(meta["textSnapshot"], str):
        raise ValueError("Проверьте снимок текста в метаданных записи.")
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


def scan_sections(lines):
    """Headings in examples and ambiguous legacy headings are ordinary Markdown."""
    headings = {title: field for field, title in SECTION_HEADINGS.items()}
    sections = {}
    visible = dict(prose_lines(
        lines, keep_markers=(COMPACT_ENTRY_MARKER, ENTRY_MARKER, LINKS_MARKER, ENTRY_END_MARKER, SECTION_END_MARKER, HISTORY_MARKER)
    ))
    code = set(range(len(lines))).difference(visible)
    for i, line in visible.items():
        if line in headings:
            field = headings[line]
            sections[field] = None if field in sections else i
    return sections, code, visible


def parse_legacy_entry(lines, begin, field, base, code):
    line = lines[begin]
    meta = json.loads(line[len(ENTRY_MARKER):-4])
    refs = lines.index(LINKS_MARKER, begin + 1)
    close = lines.index(ENTRY_END_MARKER, refs + 1)
    if (not line.endswith(" -->") or meta["author"] not in ("ai", "manual")
            or not isinstance(meta["sources"], list) or len(meta["sources"]) > 8
            or close in code or any(n in code or lines[n].startswith((COMPACT_ENTRY_MARKER, ENTRY_MARKER, ENTRY_END_MARKER, SECTION_END_MARKER, "## ", "# "))
                                    for n in range(begin+1, close))):
        raise ValueError
    for source in meta["sources"]:
        if (not isinstance(source, dict) or type(source["line"]) is not int or source["line"] < 1
                or not all(isinstance(source[key], str) for key in ("quote", "path", "id", "ref"))):
            raise ValueError
    text = "\n".join(lines[begin+1:refs]).strip()
    footer = "\n".join(lines[refs+1:close])
    modified = meta["digest"] != entry_digest(text + "\0" + footer)
    attribution = {}
    if not modified:
        attribution = {"author": meta["author"], "manual": meta["author"] == "manual",
                       "updated": meta["updated"], "sources": meta["sources"]}
        if meta.get("acceptedByOwner") is True:
            attribution.update(manual=True, acceptedByOwner=True)
    date = None if modified and footer != meta.get("footer") else validate_due(meta.get("date"))
    row = make_entry_row(text, field, base+begin+1, base+max(begin+1, refs-1), date=date, **attribution)
    return row, refs, close


def _compact_entry(lines, begin, field, base, code, state_entries):
    line = lines[begin]
    if not line.endswith(" -->"):
        raise ValueError
    entry_id = line[len(COMPACT_ENTRY_MARKER):-4].strip()
    if not _COMPACT_ID.fullmatch(entry_id) or entry_id not in state_entries:
        raise ValueError
    meta = validate_entry_meta(entry_id, state_entries[entry_id])
    if meta["field"] != field:
        raise ValueError
    text_idx = begin + 1
    if (text_idx >= len(lines) or text_idx in code or not lines[text_idx].strip()
            or lines[text_idx].startswith((COMPACT_ENTRY_MARKER, ENTRY_MARKER, ENTRY_END_MARKER, SECTION_END_MARKER, "## ", "# "))):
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
    modified = meta["digest"] != entry_digest(text + "\0" + footer)
    attribution = {}
    if not modified:
        attribution = {"author": meta["author"], "manual": meta["author"] == "manual",
                       "updated": meta["updated"], "sources": [dict(s) for s in meta["sources"]]}
        if meta.get("acceptedByOwner") is True:
            attribution.update(manual=True, acceptedByOwner=True)
    date = None if modified and footer != expected_footer else validate_due(meta.get("date"))
    row = make_entry_row(text, field, base + text_idx, base + text_idx, date=date,
               entryId=entry_id, compact=True, **attribution)
    return row, close


def _card_base_dir(record, root):
    raw_path = record.get("_path") if isinstance(record, dict) else None
    if root is not None and raw_path:
        try:
            rel = Path(raw_path).resolve().parent.relative_to(Path(root).resolve()).as_posix()
            return "" if rel == "." else rel
        except ValueError:
            pass
    kind = record.get("type") if isinstance(record, dict) else None
    return storage.KINDS.get(kind, "")


def parse_layout(record, *, strict=False, warnings=None, root=None, state_entries=None):
    """Ranges are zero-based; public citation coordinates are absolute, one-based."""
    lines = record["body"].splitlines()
    base = record["body_start"]
    headings = {title: field for field, title in SECTION_HEADINGS.items()}
    sections, code, visible = scan_sections(lines)
    entries, hidden = [], set()
    clean_items = []  # (entries_idx, field, text, footer, footer_line_idx_or_None)
    claimed_ids = set()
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
        elif line.startswith(HISTORY_MARKER) or line == HISTORY_TITLE:
            hidden.add(base + i)
            field = None
        elif line == SECTION_END_MARKER:
            hidden.add(base + i)
            field = None
        elif line.startswith(("# ", "## ")):
            field = None
        elif (not field and line.startswith((COMPACT_ENTRY_MARKER, ENTRY_MARKER))) or line == ENTRY_END_MARKER:
            hidden.add(base + i)
        elif line == LINKS_MARKER:
            # The owner may have renamed the enclosing section. Its ordinary
            # prose is still visible; service metadata and link footers are not.
            hidden.add(base + i)
            if i+2 < len(lines) and lines[i+2] == ENTRY_END_MARKER:
                i += 1
                hidden.add(base + i)
        elif field and line.startswith(COMPACT_ENTRY_MARKER):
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
                        (COMPACT_ENTRY_MARKER, ENTRY_MARKER, SECTION_END_MARKER, "# ", "## ")):
                    hidden.add(base + begin + 1)
                    i = begin + 1
                    if (begin + 2 < len(lines) and (begin + 2) not in code and lines[begin + 2].strip()
                            and not lines[begin + 2].lstrip().startswith(
                                (COMPACT_ENTRY_MARKER, ENTRY_MARKER, SECTION_END_MARKER, "# ", "## ", "- "))):
                        hidden.add(base + begin + 2)
                        i = begin + 2
                i += 1
                continue
            if entry.get("entryId"):
                claimed_ids.add(entry["entryId"])
            entries.append((entry, begin, close + 1))
            hidden.add(base + begin)
            if close > begin + 1:
                hidden.add(base + close)
            i = close
        elif field and line.startswith(ENTRY_MARKER):
            begin = i
            try:
                entry, refs, close = parse_legacy_entry(lines, begin, field, base, code)
            except (IndexError, KeyError, TypeError, ValueError) as error:
                message = f"Проверьте разметку истории проекта в строке {base+begin}."
                if strict:
                    raise storage.ConflictError(message) from error
                if warnings is not None and len(warnings) < 5:
                    warnings.append(message)
                # Leave an unverified block out of search and continue with the
                # next independent entry or heading. Keep its original bytes.
                i += 1
                while i < len(lines) and not lines[i].startswith((COMPACT_ENTRY_MARKER, ENTRY_MARKER, SECTION_END_MARKER, "# ", "## ")):
                    i += 1
                    if lines[i-1] == ENTRY_END_MARKER:
                        break
                hidden.update(range(base + begin, base + i))
                continue
            entries.append((entry, begin, close+1))
            hidden.add(base + begin)
            hidden.update(range(base+refs, base+close+1))
            i = close
        elif field and line.strip():
            begin = i
            footer = ""
            footer_idx = None
            stop_prefixes = ("# ", "## ", COMPACT_ENTRY_MARKER, "<!-- brain-project", ENTRY_END_MARKER, SECTION_END_MARKER)
            bullet = _BULLET.match(line)
            if field == "desk" or (field == "event" and bullet):
                if bullet:
                    while (i + 1 < len(lines) and i + 1 not in code and lines[i + 1].strip()
                           and (lines[i + 1].startswith(("  ", "\t")) or _is_footer_line(visible[i + 1]))
                           and not lines[i + 1].startswith(stop_prefixes)):
                        i += 1
                        if _is_footer_line(visible[i]):
                            footer = visible[i]
                            footer_idx = i
                            break
                    first_text = bullet[1].strip()
                    text_end = (footer_idx - 1) if footer_idx is not None else i
                    rest = [visible[n].strip() for n in range(begin + 1, text_end + 1)]
                    text = "\n".join([first_text, *rest]).strip()
                else:
                    while (i + 1 < len(lines) and i + 1 not in code and lines[i + 1].strip()
                           and not _BULLET.match(lines[i + 1])
                           and not lines[i + 1].startswith(stop_prefixes)):
                        i += 1
                        if _is_footer_line(visible[i]):
                            footer = visible[i]
                            footer_idx = i
                            break
                    text_end = (footer_idx - 1) if footer_idx is not None else i
                    text = "\n".join(visible[n] for n in range(begin, text_end + 1)).strip()
            else:
                while (i + 1 < len(lines) and i + 1 not in code and lines[i + 1].strip()
                       and not lines[i + 1].startswith(stop_prefixes)
                       and not (field == "event" and _BULLET.match(lines[i + 1]))):
                    i += 1
                    if _is_footer_line(visible[i]):
                        footer = visible[i]
                        footer_idx = i
                        break
                text_end = (footer_idx - 1) if footer_idx is not None else i
                text = "\n".join(visible[n] for n in range(begin, text_end + 1)).strip()
            if footer_idx is not None:
                hidden.add(base + footer_idx)
            row = make_entry_row(text, field, base + begin, base + text_end)
            clean_items.append((len(entries), field, text, footer, footer_idx))
            entries.append((row, begin, i + 1))
        i += 1

    # Pure-CommonMark 3-pass matching against Settings/State/<kind>/<id>.json["entries"] (§9.2.В).
    if clean_items:
        if loaded_state is None:
            try:
                loaded_state = _resolve_state_entries(record, root, state_entries)
            except ValueError as error:
                if strict:
                    raise storage.ConflictError(str(error)) from error
                if warnings is not None and len(warnings) < 5:
                    warnings.append(str(error))
                loaded_state = {}
        unclaimed = {
            eid: meta for eid, meta in loaded_state.items()
            if eid not in claimed_ids and not meta.get("deleted")
        }
        if unclaimed:
            base_dir = _card_base_dir(record, root)
            visible_payload = []
            for _, c_field, c_text, c_footer, _ in clean_items:
                f_date = _footer_date(c_footer)
                visible_payload.append({
                    "field": c_field,
                    "text": c_text,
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
                    "field": meta.get("field"),
                    "date": meta.get("date"),
                    "digest": meta.get("digest"),
                    "textDigest": meta.get("textDigest"),
                    "textSnapshot": meta.get("textSnapshot", ""),
                    "footer": meta.get("footer", ""),
                    "footerLinks": meta_links,
                })
            matches, _ = entry_matcher.match_visible_entries(visible_payload, stored_payload)
            for v_idx, sto, edited in matches:
                if sto is None:
                    continue
                entries_idx, c_field, _, _, _ = clean_items[v_idx]
                eid = sto["_entryId"]
                meta = sto["_meta"]
                row, b_idx, e_idx = entries[entries_idx]
                if not edited:
                    attribution = {
                        "author": meta["author"],
                        "manual": meta["author"] == "manual",
                        "updated": meta["updated"],
                        "sources": [dict(s) for s in meta["sources"]],
                        "date": validate_due(meta.get("date")),
                        "entryId": eid,
                    }
                    if meta.get("acceptedByOwner") is True:
                        attribution.update(manual=True, acceptedByOwner=True)
                    row.update(attribution)
                elif c_field == "brief":
                    # Manually edited brief keeps manual protection without carrying stale AI proof.
                    row.update(author="manual", manual=True, sources=[], entryId=eid)
                else:
                    # Pass 2 / Pass 3 match on desk/event preserves sources & date and marks manual=True (§9.2.В).
                    row.update(
                        author="manual",
                        manual=True,
                        updated=meta["updated"],
                        sources=[dict(s) for s in meta["sources"]],
                        date=validate_due(meta.get("date")),
                        entryId=eid,
                    )
                entries[entries_idx] = (row, b_idx, e_idx)
    return sections, entries, hidden


def projection(record, *, root=None, state_entries=None):
    _, entries, hidden = parse_layout(record, root=root, state_entries=state_entries)
    return [row for row, _, _ in entries if row["text"]], hidden
