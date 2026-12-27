"""Read-only parser for direction/project brief, desk, and event sections in Markdown cards."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence, cast

from . import entry_matcher, state_store, storage
from .markdown_sections import prose_lines
from .entry_dates import footer_date, is_footer_line, validate_due


SECTION_HEADINGS: dict[str, str] = {"brief": "## Коротко", "desk": "## На столе", "event": "## Последнее"}
# A stored item can combine eight original citations with eight corroborating ones.
MAX_STREAM_SOURCES = 16
COMPACT_ENTRY_MARKER = "<!-- brain-entry: "
_COMPACT_ID = re.compile(r"[A-Za-z0-9_-]{3,64}")
_BULLET = re.compile(r"^[-*+]\s+(.*)$")
ENTRY_MARKER = "<!-- brain-project-entry: "
LINKS_MARKER = "<!-- brain-project-links -->"
ENTRY_END_MARKER = "<!-- /brain-project-entry -->"
SECTION_END_MARKER = "<!-- /brain-project-section -->"
HISTORY_MARKER = "<!-- brain-project-brief-change: "
HISTORY_TITLE = "## История сводки проекта"
_STOP_PREFIXES = ("# ", "## ", COMPACT_ENTRY_MARKER, "<!-- brain-project", ENTRY_END_MARKER, SECTION_END_MARKER)


def entry_digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()


def make_entry_row(text: str, field: str, line: int, end: int, **fields: Any) -> dict[str, Any]:
    return {"field": field, "text": text, "line": line, "end": end,
            "author": "manual", "manual": True, "date": None,
            "sources": [], "updated": None, **fields}


def validate_entry_meta(entry_id: Any, meta: Any) -> dict[str, Any]:
    if (not isinstance(entry_id, str) or not _COMPACT_ID.fullmatch(entry_id)
            or not isinstance(meta, dict)
            or meta.get("field") not in SECTION_HEADINGS
            or meta.get("author") not in ("ai", "manual", "system")
            or not isinstance(meta.get("updated"), str) or not meta["updated"].strip()
            or not isinstance(meta.get("sources"), list)
            or len(meta["sources"]) > (MAX_STREAM_SOURCES if meta["field"] in ("desk", "event") else 8)
            or not isinstance(meta.get("footer", ""), str)
            or not isinstance(meta.get("digest"), str) or not meta["digest"]):
        raise ValueError("Проверьте метаданные записи в структурированном состоянии.")
    validate_due(meta.get("date"))
    validate_due(meta.get("reportedOn"))
    if "reportedEvidence" in meta and (not meta.get("reportedOn") or not isinstance(meta["reportedEvidence"], dict)):
        raise ValueError("Проверьте основание даты сообщения.")
    if "splitParts" in meta:
        children = meta["splitParts"]
        if (meta["field"] != "event" or not isinstance(children, list) or len(children) < 2
                or any(not isinstance(child, str) or not _COMPACT_ID.fullmatch(child) for child in children)
                or len(children) != len(set(children)) or entry_id in children):
            raise ValueError("Проверьте список частей исходного события.")
    if "splitFrom" in meta and (meta["field"] != "event" or not isinstance(meta["splitFrom"], str)
                               or not _COMPACT_ID.fullmatch(meta["splitFrom"]) or meta["splitFrom"] == entry_id):
        raise ValueError("Проверьте ссылку части на исходное событие.")
    if "acceptedByOwner" in meta and type(meta["acceptedByOwner"]) is not bool:
        raise ValueError("Проверьте отметку согласия владельца в метаданных записи.")
    if "protected" in meta and type(meta["protected"]) is not bool:
        raise ValueError("Проверьте защиту записи от автоматической замены.")
    if "deskAction" in meta and (meta["field"] != "event" or meta["deskAction"] != "closed"):
        raise ValueError("Проверьте отметку закрытия пункта «На столе» в метаданных записи.")
    if "provenance" in meta or meta["author"] == "system":
        origin = meta.get("provenance")
        if (not isinstance(origin, dict) or origin.get("operation") != "promote_to_project"
                or origin.get("executedBy") != "system"
                or ("copiedFrom" in origin and not isinstance(origin["copiedFrom"], dict))
                or not all(isinstance(origin.get(k), str) and origin[k] for k in ("projectId", "directionId"))
                or (meta["author"] == "system" and meta["field"] != "event")):
            raise ValueError("Проверьте основание выделения проекта.")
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
    return cast("dict[str, Any]", meta)


def validate_entries(entries: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(entries, dict):
        raise ValueError("Проверьте каталог записей в структурированном состоянии.")
    return {entry_id: validate_entry_meta(entry_id, meta) for entry_id, meta in entries.items()}


def _origin(meta: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("protected", "provenance", "deskAction", "dateEvidence", "reportedOn", "reportedEvidence",
            "splitParts", "splitFrom", "splitKey")
    return {key: meta[key] for key in keys if key in meta}


def _resolve_state_entries(
    record: Mapping[str, Any],
    root: Path | str | None,
    state_entries: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    if state_entries is not None:
        return dict(state_entries)
    origin = record.get("archiveOrigin")
    if isinstance(origin, dict) and isinstance(origin.get("entries"), dict):
        return dict(origin["entries"])
    body = record.get("body", "")
    if isinstance(body, str) and body.startswith("<!-- brain-history-origin: "):
        first = body.splitlines()[0]
        if first.endswith(" -->"):
            try:
                parsed_origin = json.loads(first[len("<!-- brain-history-origin: "):-4])
                if isinstance(parsed_origin, dict) and isinstance(parsed_origin.get("entries"), dict):
                    return dict(parsed_origin["entries"])
            except ValueError:
                pass
    kind = record.get("type")
    entity_id = record.get("id")
    if root is not None and kind in ("project", "direction") and entity_id:
        present, raw = state_store.get_domain(Path(root), kind, entity_id, "entries")
        if present:
            return validate_entries(raw)
    return {}


def scan_sections(lines: Sequence[str]) -> tuple[dict[str, int | None], set[int], dict[int, str]]:
    """Headings in examples and ambiguous legacy headings are ordinary Markdown."""
    headings = {title: field for field, title in SECTION_HEADINGS.items()}
    sections: dict[str, int | None] = {}
    visible = dict(prose_lines(
        lines, keep_markers=(COMPACT_ENTRY_MARKER, ENTRY_MARKER, LINKS_MARKER, ENTRY_END_MARKER, SECTION_END_MARKER, HISTORY_MARKER)
    ))
    code = set(range(len(lines))).difference(visible)
    for i, line in visible.items():
        if line in headings:
            field = headings[line]
            sections[field] = None if field in sections else i
    return sections, code, visible


def parse_legacy_entry(
    lines: Sequence[str],
    begin: int,
    field: str,
    base: int,
    code: set[int],
) -> tuple[dict[str, Any], int, int]:
    line = lines[begin]
    meta = json.loads(line[len(ENTRY_MARKER):-4])
    refs = lines.index(LINKS_MARKER, begin + 1)
    close = lines.index(ENTRY_END_MARKER, refs + 1)
    if (not line.endswith(" -->") or meta["author"] not in ("ai", "manual")
            or not isinstance(meta["sources"], list)
            or len(meta["sources"]) > (MAX_STREAM_SOURCES if field in ("desk", "event") else 8)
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
    attribution: dict[str, Any] = {}
    if not modified:
        attribution = {"author": meta["author"], "manual": meta["author"] == "manual",
                       "updated": meta["updated"], "sources": meta["sources"]}
        if meta.get("acceptedByOwner") is True:
            attribution.update(manual=True, acceptedByOwner=True)
    date = None if modified and footer != meta.get("footer") else validate_due(meta.get("date"))
    row = make_entry_row(text, field, base+begin+1, base+max(begin+1, refs-1), date=date, **attribution)
    return row, refs, close


def _compact_entry(
    lines: Sequence[str],
    begin: int,
    field: str,
    base: int,
    code: set[int],
    state_entries: Mapping[str, Any],
) -> tuple[dict[str, Any], int]:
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
    attribution: dict[str, Any] = {}
    if not modified:
        attribution = {"author": meta["author"], "manual": meta["author"] == "manual",
                       "updated": meta["updated"], "sources": [dict(s) for s in meta["sources"]]}
        if meta.get("acceptedByOwner") is True:
            attribution.update(manual=True, acceptedByOwner=True)
        attribution.update(_origin(meta))
    date = None if modified and footer != expected_footer else validate_due(meta.get("date"))
    row = make_entry_row(text, field, base + text_idx, base + text_idx, date=date,
                         entryId=entry_id, compact=True, **attribution)
    return row, close


def _card_base_dir(record: Mapping[str, Any] | None, root: Path | str | None) -> str:
    raw_path = record.get("_path") if isinstance(record, Mapping) else None
    if root is not None and raw_path:
        try:
            rel = Path(raw_path).resolve().parent.relative_to(Path(root).resolve()).as_posix()
            return "" if rel == "." else rel
        except ValueError:
            pass
    kind = record.get("type") if isinstance(record, Mapping) else None
    return storage.KINDS.get(str(kind), "") if isinstance(kind, str) else ""


def _handle_compact_block(
    lines: list[str],
    begin: int,
    field: str,
    base: int,
    code: set[int],
    record: Mapping[str, Any],
    root: Path | str | None,
    state_entries: Mapping[str, Any] | None,
    loaded_state: dict[str, dict[str, Any]] | None,
    *,
    strict: bool,
    warnings: list[str] | None,
    entries: list[tuple[dict[str, Any], int, int]],
    hidden: set[int],
    claimed_ids: set[str],
) -> tuple[int, dict[str, dict[str, Any]] | None]:
    try:
        if loaded_state is None:
            loaded_state = _resolve_state_entries(record, root, state_entries)
        entry, close = _compact_entry(lines, begin, field, base, code, loaded_state)
    except (IndexError, KeyError, TypeError, ValueError, storage.ConflictError) as error:
        message = f"Проверьте разметку истории в строке {base + begin}."
        if strict:
            raise storage.ConflictError(message) from error
        if warnings is not None and len(warnings) < 5:
            warnings.append(message)
        hidden.add(base + begin)
        nxt = begin
        if begin + 1 < len(lines) and (begin + 1) not in code and lines[begin + 1].strip() and not lines[begin + 1].startswith(
                (COMPACT_ENTRY_MARKER, ENTRY_MARKER, SECTION_END_MARKER, "# ", "## ")):
            hidden.add(base + begin + 1)
            nxt = begin + 1
            if (begin + 2 < len(lines) and (begin + 2) not in code and lines[begin + 2].strip()
                    and not lines[begin + 2].lstrip().startswith(
                        (COMPACT_ENTRY_MARKER, ENTRY_MARKER, SECTION_END_MARKER, "# ", "## ", "- "))):
                hidden.add(base + begin + 2)
                nxt = begin + 2
        return nxt + 1, loaded_state
    if entry.get("entryId"):
        claimed_ids.add(entry["entryId"])
    entries.append((entry, begin, close + 1))
    hidden.add(base + begin)
    if close > begin + 1:
        hidden.add(base + close)
    return close + 1, loaded_state


def _handle_legacy_block(
    lines: list[str],
    begin: int,
    field: str,
    base: int,
    code: set[int],
    *,
    strict: bool,
    warnings: list[str] | None,
    entries: list[tuple[dict[str, Any], int, int]],
    hidden: set[int],
) -> int:
    try:
        entry, refs, close = parse_legacy_entry(lines, begin, field, base, code)
    except (IndexError, KeyError, TypeError, ValueError) as error:
        message = f"Проверьте разметку истории проекта в строке {base + begin}."
        if strict:
            raise storage.ConflictError(message) from error
        if warnings is not None and len(warnings) < 5:
            warnings.append(message)
        # Leave an unverified block out of search and continue with the
        # next independent entry or heading. Keep its original bytes.
        i = begin + 1
        while i < len(lines) and not lines[i].startswith((COMPACT_ENTRY_MARKER, ENTRY_MARKER, SECTION_END_MARKER, "# ", "## ")):
            i += 1
            if lines[i - 1] == ENTRY_END_MARKER:
                break
        hidden.update(range(base + begin, base + i))
        return i
    entries.append((entry, begin, close + 1))
    hidden.add(base + begin)
    hidden.update(range(base + refs, base + close + 1))
    return close + 1


def _scan_clean_block(
    lines: list[str],
    visible: Mapping[int, str],
    begin: int,
    field: str,
    base: int,
    code: set[int],
    entries: list[tuple[dict[str, Any], int, int]],
    clean_items: list[tuple[int, str, str, str, int | None]],
    hidden: set[int],
) -> int:
    i = begin
    line = visible[begin]
    footer = ""
    footer_idx: int | None = None
    bullet = _BULLET.match(line)
    if field == "desk" or (field == "event" and bullet):
        if bullet:
            while (i + 1 < len(lines) and i + 1 not in code and lines[i + 1].strip()
                   and (lines[i + 1].startswith(("  ", "\t")) or is_footer_line(visible[i + 1]))
                   and not lines[i + 1].startswith(_STOP_PREFIXES)):
                i += 1
                if is_footer_line(visible[i]):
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
                   and not lines[i + 1].startswith(_STOP_PREFIXES)):
                i += 1
                if is_footer_line(visible[i]):
                    footer = visible[i]
                    footer_idx = i
                    break
            text_end = (footer_idx - 1) if footer_idx is not None else i
            text = "\n".join(visible[n] for n in range(begin, text_end + 1)).strip()
    else:
        while (i + 1 < len(lines) and i + 1 not in code and lines[i + 1].strip()
               and not lines[i + 1].startswith(_STOP_PREFIXES)
               and not (field == "event" and _BULLET.match(lines[i + 1]))):
            i += 1
            if is_footer_line(visible[i]):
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
    return i + 1


def _match_clean_entries(
    record: Mapping[str, Any],
    root: Path | str | None,
    state_entries: Mapping[str, Any] | None,
    loaded_state: dict[str, dict[str, Any]] | None,
    strict: bool,
    warnings: list[str] | None,
    claimed_ids: set[str],
    clean_items: list[tuple[int, str, str, str, int | None]],
    entries: list[tuple[dict[str, Any], int, int]],
) -> None:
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
    if not unclaimed:
        return
    base_dir = _card_base_dir(record, root)
    visible_payload: list[dict[str, Any]] = []
    for _, c_field, c_text, c_footer, _ in clean_items:
        f_date = footer_date(c_footer)
        visible_payload.append({
            "field": c_field,
            "text": c_text,
            "footer": c_footer,
            "date": f_date if f_date is not None else entry_matcher.extract_date_prefix(c_text),
            "footerLinks": entry_matcher.extract_footer_links(f"{c_text}\n{c_footer}", base_dir=base_dir),
        })
    stored_payload: list[dict[str, Any]] = []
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
    diagnostics: list[dict[str, Any]] = []
    matches, _ = entry_matcher.match_visible_entries(visible_payload, stored_payload, diagnostics=diagnostics)
    if diagnostics and warnings is not None and len(warnings) < 5:
        warnings.append("Не удалось однозначно сопоставить изменённые записи в карточке по ссылкам.")
    for v_idx, sto, edited in matches:
        if sto is None:
            continue
        entries_idx, c_field, _, _, _ = clean_items[v_idx]
        eid = sto["_entryId"]
        meta = sto["_meta"]
        row, b_idx, e_idx = entries[entries_idx]
        if not edited:
            attribution: dict[str, Any] = {
                "author": meta["author"],
                "manual": meta["author"] == "manual",
                "updated": meta["updated"],
                "sources": [dict(s) for s in meta["sources"]],
                "date": validate_due(meta.get("date")),
                "entryId": eid,
            }
            attribution.update(_origin(meta))
            if meta.get("acceptedByOwner") is True:
                attribution.update(manual=True, acceptedByOwner=True)
            row.update(attribution)
        elif c_field == "brief":
            # Manually edited brief keeps manual protection without carrying stale AI proof.
            row.update(author="manual", manual=True, sources=[], entryId=eid)
        else:
            # Pass 2 match on desk/event preserves sources & date and marks manual=True.
            row.update(
                author="manual",
                manual=True,
                updated=meta["updated"],
                sources=[dict(s) for s in meta["sources"]],
                date=validate_due(meta.get("date")),
                entryId=eid,
            )
        entries[entries_idx] = (row, b_idx, e_idx)


def parse_layout(
    record: Mapping[str, Any],
    *,
    strict: bool = False,
    warnings: list[str] | None = None,
    root: Path | str | None = None,
    state_entries: Mapping[str, Any] | None = None,
) -> tuple[dict[str, int | None], list[tuple[dict[str, Any], int, int]], set[int]]:
    """Ranges are zero-based; public citation coordinates are absolute, one-based."""
    lines = record["body"].splitlines()
    base = int(record["body_start"])
    headings = {title: field for field, title in SECTION_HEADINGS.items()}
    sections, code, visible = scan_sections(lines)
    entries: list[tuple[dict[str, Any], int, int]] = []
    hidden: set[int] = set()
    clean_items: list[tuple[int, str, str, str, int | None]] = []
    claimed_ids: set[str] = set()
    loaded_state: dict[str, dict[str, Any]] | None = None
    field: str | None = None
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
            if i + 2 < len(lines) and lines[i + 2] == ENTRY_END_MARKER:
                i += 1
                hidden.add(base + i)
        elif field and line.startswith(COMPACT_ENTRY_MARKER):
            i, loaded_state = _handle_compact_block(
                lines, i, field, base, code, record, root, state_entries, loaded_state,
                strict=strict, warnings=warnings, entries=entries, hidden=hidden, claimed_ids=claimed_ids,
            )
            continue
        elif field and line.startswith(ENTRY_MARKER):
            i = _handle_legacy_block(
                lines, i, field, base, code, strict=strict, warnings=warnings, entries=entries, hidden=hidden,
            )
            continue
        elif field and line.strip():
            i = _scan_clean_block(lines, visible, i, field, base, code, entries, clean_items, hidden)
            continue
        i += 1

    # Pure-CommonMark 2-pass matching against Settings/State/<kind>/<id>.json["entries"].
    if clean_items:
        _match_clean_entries(
            record, root, state_entries, loaded_state, strict, warnings, claimed_ids, clean_items, entries
        )
    return sections, entries, hidden


def projection(
    record: Mapping[str, Any],
    *,
    root: Path | str | None = None,
    state_entries: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], set[int]]:
    _, entries, hidden = parse_layout(record, root=root, state_entries=state_entries)
    return [row for row, _, _ in entries if row["text"]], hidden
