"""Entry parsing and Settings/State matching helpers for Gantt card brief and latest sections."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping, Sequence, cast

from ..core import entry_matcher, state_store, storage
from ..core.evidence import linked_source
from .plan_core import validate_due

_FOOTER_LINK = r"\[(?:\\.|[^\]\\])*\]\([^)]+\)"
_FOOTER_RE = re.compile(
    rf"^(?:\d{{4}}-\d{{2}}-\d{{2}}|(?:\d{{4}}-\d{{2}}-\d{{2}}\s*·\s*)?{_FOOTER_LINK}(?:\s*·\s*{_FOOTER_LINK})*)$"
)


def is_footer_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or not _FOOTER_RE.fullmatch(stripped):
        return False
    if len(stripped) == 10 and stripped[4] == "-" and stripped[7] == "-":
        try:
            return validate_due(stripped) is not None
        except ValueError:
            return False
    return True


def footer_date(footer: str | None) -> str | None:
    if not footer:
        return None
    stripped = footer.strip()
    if len(stripped) >= 10 and stripped[4] == "-" and stripped[7] == "-":
        candidate = stripped[:10]
        if len(stripped) == 10 or stripped[10:].lstrip().startswith("·"):
            try:
                return cast("str | None", validate_due(candidate))
            except ValueError:
                return None
    return None


def gantt_entries_state(root: Path | str | None, record: Mapping[str, Any] | None) -> dict[str, Any]:
    if root is None or not isinstance(record, Mapping) or not record.get("id"):
        return {}
    kind = record.get("type")
    if not kind:
        return {}
    root_path = Path(root)
    present, raw = state_store.get_domain(root_path, kind, record["id"], "ganttEntries")
    if present:
        if not isinstance(raw, dict):
            location = state_store.relative_path(root_path, kind, record["id"])
            raise storage.ConflictError(f"Повреждены записи Ганта в файле состояния {location}.")
        return dict(raw)
    if kind == "task":
        arc = state_store.read_archive_state(root_path, "task", record["id"])
        if isinstance(arc, dict) and isinstance(arc.get("ganttEntries"), dict):
            return dict(arc["ganttEntries"])
    return {}


def card_base_dir(root: Path | str | None, record: Mapping[str, Any] | None) -> str:
    raw_path = record.get("_path") if isinstance(record, Mapping) else None
    if root is not None and raw_path:
        try:
            rel = Path(raw_path).resolve().parent.relative_to(Path(root).resolve()).as_posix()
            return "" if rel == "." else rel
        except ValueError:
            pass
    kind = record.get("type") if isinstance(record, Mapping) else None
    return {
        "task": "Tasks",
        "plan": "Plans",
        "objective": "Plans/OKR/Objectives",
        "key_result": "Plans/OKR",
        "gantt_group": "Plans/Groups",
    }.get(str(kind or ""), "")


def parse_payload(line: str, prefix: str, number: int) -> dict[str, Any]:
    try:
        if not line.endswith(" -->"):
            raise ValueError
        value = json.loads(line[len(prefix):-4])
        if not isinstance(value, dict):
            raise ValueError
        return cast("dict[str, Any]", value)
    except ValueError as error:
        raise storage.ConflictError(f"Повреждена служебная отметка Ганта, строка {number}.") from error


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def normalize_lines(lines: Iterable[str]) -> str:
    # Older cards can contain a pasted vertical tab. splitlines(keepends=True)
    # preserves it; only physical Markdown newlines were used for the digest.
    return "".join(lines).replace("\r\n", "\n").replace("\r", "\n").strip()


def empty_brief() -> dict[str, Any]:
    return {"text": "", "author": None, "manual": False, "updated": None, "sources": []}


def parse_gantt_comment_block(
    lines: Sequence[str],
    field: str,
    pos: int,
    end: int,
    code: set[int],
    base: int,
    *,
    headings: Mapping[str, str],
    gantt_open: str,
    refs_marker: str,
    gantt_end: str,
    is_initial_empty_fn: Callable[[dict[str, Any]], bool],
) -> tuple[dict[str, Any], int]:
    line = lines[pos].rstrip("\r\n")
    meta = parse_payload(line, gantt_open, base + pos)
    refs = next((n for n in range(pos + 1, end) if n not in code and lines[n].rstrip() == refs_marker), end)
    close = next((n for n in range(refs + 1, end) if n not in code and lines[n].rstrip() == gantt_end), end)
    if close == end or any(
        n not in code and (lines[n].startswith(gantt_open) or (n != refs and lines[n].rstrip() in (refs_marker, gantt_end)))
        for n in range(pos + 1, close)
    ):
        raise storage.ConflictError(f"Проверьте границы текста в разделе «{headings[field]}», строка {base + pos}.")
    text = normalize_lines(lines[pos + 1:refs])
    footer = normalize_lines(lines[refs + 1:close])
    modified = text_digest(text + "\0" + footer) != meta.get("digest")
    references_edited = meta.get("footerDigest") is not None and text_digest(footer) != meta["footerDigest"]
    if modified and code:
        text = normalize_lines(lines[n] for n in range(pos + 1, refs) if n not in code)
        footer = normalize_lines(lines[n] for n in range(refs + 1, close) if n not in code)
    try:
        author = "manual" if modified else meta["author"]
        if author not in ("manual", "ai"):
            raise ValueError
        entry: dict[str, Any] = {
            "text": text,
            "author": author,
            "manual": author == "manual",
            "updated": None if modified else meta["updated"],
            "sources": [] if modified else [linked_source(s, allow_originals=True) for s in meta["sources"]],
        }
        if not modified and author == "ai" and meta.get("acceptedByOwner") is True:
            entry.update(manual=True, acceptedByOwner=True)
        if field == "latest":
            entry.update(id=meta["id"], date=validate_due(meta.get("date")))
            if not isinstance(entry["id"], str) or not entry["id"]:
                raise ValueError
        if references_edited:
            # The footer is visible in Obsidian. Preserve hand-edited references as prose.
            date_part, _, refs_part = footer.partition(" · ")
            if field == "latest":
                try:
                    entry["date"] = validate_due(date_part or None)
                except ValueError:
                    entry["date"], refs_part = None, footer
            else:
                refs_part = footer
            if refs_part:
                entry["text"] = "\n\n".join(filter(None, (text, refs_part)))
    except (KeyError, TypeError, ValueError) as error:
        raise storage.ConflictError(f"Проверьте служебные поля Ганта, строка {base + pos}.") from error
    if field == "brief" and is_initial_empty_fn(entry):
        entry = empty_brief()
    return entry, close + 1


def scan_clean_gantt_block(
    lines: Sequence[str],
    field: str,
    begin: int,
    end: int,
    code: set[int],
    base: int,
    *,
    gantt_open: str,
    refs_marker: str,
    gantt_end: str,
) -> tuple[dict[str, Any], str, str, str, int]:
    pos = begin
    footer = ""
    if field == "brief":
        while pos < end and (pos in code or not lines[pos].startswith(gantt_open)):
            if pos not in code and lines[pos].strip() in (gantt_end, refs_marker):
                raise storage.ConflictError(f"Проверьте границы полей Ганта, строка {base + pos}.")
            pos += 1
        while pos > begin and not lines[pos - 1].strip():
            pos -= 1
        non_code = [n for n in range(begin, pos) if n not in code]
        if len(non_code) > 1 and is_footer_line(lines[non_code[-1]]):
            footer_pos = non_code[-1]
            footer = lines[footer_pos].strip()
            text = normalize_lines(lines[n] for n in non_code[:-1])
            raw_for_digest = normalize_lines(lines[begin:footer_pos])
        else:
            text = normalize_lines(lines[n] for n in non_code)
            raw_for_digest = normalize_lines(lines[begin:pos])
    else:
        # In ## Последнее, split clean CommonMark entries by blank lines or trailing footer lines.
        footer_idx: int | None = None
        while pos < end:
            if pos not in code:
                stripped = lines[pos].strip()
                if stripped in (gantt_end, refs_marker):
                    raise storage.ConflictError(f"Проверьте границы полей Ганта, строка {base + pos}.")
                if lines[pos].startswith(gantt_open) or not stripped:
                    break
                if pos > begin and is_footer_line(lines[pos]):
                    footer = stripped
                    footer_idx = pos
                    pos += 1
                    break
            pos += 1
        text_end = footer_idx if footer_idx is not None else pos
        non_code = [n for n in range(begin, text_end) if n not in code]
        text = normalize_lines(lines[n] for n in non_code)
        raw_for_digest = normalize_lines(lines[begin:text_end])
        if not text and footer:
            text, footer = footer, ""
            raw_for_digest = text
        while pos > begin and not lines[pos - 1].strip():
            pos -= 1
    entry: dict[str, Any] = {**empty_brief(), "text": text, "author": "manual", "manual": True}
    if field == "latest":
        entry["date"] = footer_date(footer)
    return entry, text, footer, raw_for_digest, pos


def match_clean_brief_entry(
    entries: list[tuple[dict[str, Any], int, int]],
    clean_item: tuple[int, str, str, str],
    unclaimed: Mapping[str, Any],
) -> None:
    entries_idx, c_text, c_footer, c_raw = clean_item
    sto = unclaimed.get("brief")
    if sto is None:
        return
    if sto.get("textSnapshot") == "" and not c_footer and is_footer_line(c_text):
        c_footer, c_text, c_raw = c_text, "", ""
    digests = {text_digest(c_raw + "\0" + c_footer), entry_matcher.text_digest(c_raw, c_footer)}
    expected = {d for d in (sto.get("digest"), sto.get("textDigest")) if isinstance(d, str) and d}
    if not (digests & expected):
        return
    author = sto.get("author")
    if author not in ("manual", "ai"):
        raise storage.ConflictError("Проверьте служебные поля Ганта в файле состояния.")
    row: dict[str, Any] = {
        "text": c_text,
        "author": author,
        "manual": author == "manual",
        "updated": sto.get("updated"),
        "sources": [linked_source(s, allow_originals=True) for s in sto.get("sources", [])],
    }
    if author == "ai" and sto.get("acceptedByOwner") is True:
        row.update(manual=True, acceptedByOwner=True)
    entries[entries_idx] = (row, entries[entries_idx][1], entries[entries_idx][2])


def match_clean_latest_entries(
    entries: list[tuple[dict[str, Any], int, int]],
    clean_items: Sequence[tuple[int, str, str, str]],
    unclaimed: Mapping[str, Any],
    base_dir: str,
    saved_ids: set[str],
) -> list[dict[str, Any]]:
    native: list[dict[str, Any]] = []
    if not unclaimed:
        for entries_idx, _, _, _ in clean_items:
            native.append(entries[entries_idx][0])
        return native
    visible_payload: list[dict[str, Any]] = []
    for _, c_text, c_footer, c_raw in clean_items:
        f_date = footer_date(c_footer)
        visible_payload.append({
            "field": "latest",
            "text": c_raw,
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
            f_date = footer_date(c_footer)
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
    return native
