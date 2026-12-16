"""Move cold, dated project (quarterly) and direction (monthly) history into immutable Markdown files."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import hashlib
import json
from pathlib import Path
import re
from typing import Collection, Iterator, Mapping, Sequence, cast

from .history_types import (
    ArchivePart, ArchiveResult, ArchiveWrite, ArchivedRange, Entry, EntryState, FrozenEntry,
    HistoryEvent, Lineage, Origin, ReadCache, Rendered, RetainedRange,
)
from ..core.types import EvidenceRef, Record

from ..core import archive_reader, entry_matcher, evidence, state_store, storage
from ..projects import api as project_updates
from ..core.archive_reader import ORIGIN, POINTER, original_lines
from ..core.markdown_sections import fenced_lines, headings


ARCHIVE_SECTION = "## Архив истории"
_LEGACY = ("Журнал", "История статусов")
_NATIVE = "Последнее"
# Short dotted numbers can be software versions. Only an explicit date label
# (a separate heading or a separator before the entry) is safe to archive.
_DATE = re.compile(r"^[*_]*(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4}|"
                   r"\d{1,2}\.\d{1,2}\.\d{2}(?=[*_]*\s*(?:$|[—–:]|-(?=\s))))(?!\d)")
_BULLET = re.compile(r"^[-*+]\s+(.*)$")
_BLOCK_ID = re.compile(r"^\s*\^[\w-]+\s*$")
_TASK_MARKER = re.compile(r"^( {0,3}[-+*] {1,4})\[[ xX]\](?=[ \t]+\S)", re.M)
_WIKI = re.compile(r"!?\[\[([^\[\]\n]+)\]\]")
_EXTERNAL = re.compile(r"!?\[[^\[\]\n]*\]\(<?(?:https?://|mailto:)[^\n()]+>?\)", re.I)


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dated(label: str) -> date | None:
    match = _DATE.match(label)
    if match:
        try:
            value = match[1]
            if "." in value:
                day, month, year = map(int, value.split("."))
                return date(year + 2000 if year < 100 else year, month, day)
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _legacy_entries(lines: list[str], code: set[int], heading_at: Mapping[int, tuple[int, str, int]],
                    start: int, stop: int, section: str) -> Iterator[Entry]:
    """Only H3 snapshots and top-level bullets own their subordinate Markdown."""
    # Obsidian can name a whole list on a separate ^block-id line after it.
    # All items then contribute to one existing link, including items separated by blanks.
    linked_items = set()
    list_items: list[int] = []
    for j in range(start, stop):
        line = lines[j]
        if j in heading_at:
            list_items.clear()
        elif j not in code and _BLOCK_ID.fullmatch(line):
            linked_items.update(list_items)
            list_items.clear()
        elif j not in code and _BULLET.match(line):
            list_items.append(j)
        elif (line.strip() and not line.startswith((" ", "\t")) and j not in code
              and (j == start or not lines[j-1].strip())):
            list_items.clear()
    i = start
    while i < stop:
        if i in code:
            i += 1
            continue
        heading = heading_at.get(i)
        bullet = _BULLET.match(lines[i])
        if not (heading or bullet):
            i += 1
            continue
        begin = i
        i += 1
        if heading:
            # An undated H3 can also own dated bullets. Keep its whole subtree.
            level, title, i = heading
            while i < stop:
                child = heading_at.get(i)
                if child and child[0] <= level:
                    break
                i += 1
            day = _dated(title) if level == 3 else None
        else:
            assert bullet is not None
            day = _dated(bullet[1])
            while i < stop:
                if i not in code and (i in heading_at or _BULLET.match(lines[i])):
                    break
                # A separate unindented paragraph after a blank is not part of a list item.
                if (i not in code and i > begin + 1 and not lines[i-1].strip()
                        and lines[i].strip() and not lines[i].startswith((" ", "\t"))):
                    break
                i += 1
        end = i
        while end > begin + 1 and not lines[end-1].strip():
            end -= 1
        if day and not (heading and begin+1 < end and
                        lines[begin+1].startswith("[Открыть запись в архиве](") and
                        ("Archive/ProjectHistory/" in lines[begin+1] or "Archive/DirectionHistory/" in lines[begin+1])):
            yield Entry(section, begin, end, day, linked_block=begin in linked_items)


def _entries(record: Record, lines: list[str], *, root: Path | None = None,
             state_entries: EntryState | None = None) -> Iterator[Entry]:
    plain = [line.rstrip("\r\n") for line in lines]
    code, _ = fenced_lines(plain, comments=True)
    heading_at = headings(plain, start=record["body_start"]-1)
    heads = [(i, level, title, body) for i, (level, title, body) in heading_at.items() if level <= 2]
    duplicates = Counter(title for _, level, title, _ in heads if level == 2)
    native_section = None
    for pos, (begin, level, section, body) in enumerate(heads):
        end = heads[pos+1][0] if pos+1 < len(heads) else len(lines)
        if level != 2 or duplicates[section] != 1:
            continue
        if section in _LEGACY:
            yield from _legacy_entries(plain, code, heading_at, body, end, section)
        if section == _NATIVE:
            native_section = (body, end)
    if native_section is None:
        return
    _, rows, _ = project_updates.parse_layout(record, root=root, state_entries=state_entries)
    for row, begin, stop in rows:
        if row["field"] != "event" or not row["date"]:
            continue
        start = begin + record["body_start"] - 1
        finish = stop + record["body_start"] - 1
        if not (native_section[0] <= start < finish <= native_section[1]):
            continue
        if row.get("entryId") and not plain[start].startswith(project_updates.ENTRY_MARKER):
            if row.get("compact") and not plain[start].startswith(project_updates.COMPACT_ENTRY_MARKER):
                continue
            meta = (state_entries or {}).get(row["entryId"])
            # Hand-edited managed blocks remain in the working card.
            if not meta or (row.get("manual") and meta.get("author") != "manual"):
                continue
            if not row["updated"] or row["updated"] != meta.get("updated"):
                continue
        else:
            if not plain[start].startswith(project_updates.ENTRY_MARKER):
                continue
            meta = json.loads(plain[start][len(project_updates.ENTRY_MARKER):-4])
            # Hand-edited managed blocks remain in the working card.
            if not row["updated"] or row["updated"] != meta.get("updated"):
                continue
        after = finish
        while after < native_section[1] and not plain[after].strip():
            after += 1
        linked = after < native_section[1] and after not in code and _BLOCK_ID.fullmatch(plain[after])
        yield Entry(_NATIVE, start, finish, date.fromisoformat(row["date"]), cast(HistoryEvent, row), bool(linked))


def _has_fragment(path: Path, fragment: str, cache: ReadCache) -> bool:
    if path.suffix.lower() != ".md" or not fragment:
        return False
    if path not in cache.anchors:
        lines = path.read_text(encoding="utf-8").splitlines()
        start = 0
        if lines and lines[0] == "---":
            start = next((i+1 for i, line in enumerate(lines[1:], 1) if line in ("---", "...")), len(lines))
        code, _ = fenced_lines(lines, comments=True)
        targets: Counter[str] = Counter()
        for _, title, _ in headings(lines, start=start).values():
            # Markup inside a heading may display differently in Obsidian.
            if not re.search(r"[*_\x60\[\]<>\\~]|&[#\w]+;", title):
                targets[title] += 1
        for i in range(start, len(lines)):
            block = re.search(r"(?:^|\s)(\^[A-Za-z0-9-]+)\s*$", lines[i])
            if i not in code and block:
                targets[block[1]] += 1
        cache.anchors[path] = targets
    return cache.anchors[path][fragment] == 1


def _portable(root: Path, text: str, cache: ReadCache) -> bool:
    """Ambiguous Markdown stays in place. Absolute vault wikilinks keep their target."""
    if re.search(r"(?:^|\s)\^[\w-]+\s*$|<[a-z][^>]*\b(?:id|name)\s*=", text, re.I | re.M):
        return False  # A saved Obsidian block link or HTML fragment points here.
    lines = text.splitlines()
    _, open_fence = fenced_lines(lines, comments=True)
    if open_fence != len(lines):
        return False
    for match in _WIKI.finditer(text):
        target, marker, fragment = match[1].split("|", 1)[0].partition("#")
        parts = target.split("/")
        if (len(parts) < 2 or any(not p or p.startswith(".") or "\\" in p for p in parts)
                or storage.is_personalization_path(target)):
            return False
        try:
            path = storage.inside_vault(root, target)
            if not path.is_file():
                path = storage.inside_vault(root, target + ".md")
            if not path.is_file() or (marker and not _has_fragment(path, fragment, cache)):
                return False
        except (ValueError, OSError):
            return False
    # Only the leading task checkbox is literal. Inspect every link in its label.
    remaining = _TASK_MARKER.sub(r"\1", text)
    remaining = _EXTERNAL.sub("", _WIKI.sub("", remaining))
    # A reference-style link or local embed may resolve against another definition
    # or directory after moving. Keep such entries, including bare fragment links.
    return not re.search(r"\[|\]\(|\b(?:href|src)\s*=|^[ \t]*!include\b", remaining, re.I | re.M)


def _render_entry(root: Path, source: Path, parent: Path, entry: Entry, raw: list[str], cache: ReadCache,
                  *, state_entries: EntryState | None = None) -> tuple[list[str] | None, FrozenEntry | None]:
    if entry.linked_block:
        return None, None
    if entry.native is None:
        return (list(raw), None) if _portable(root, "".join(raw), cache) else (None, None)
    row = entry.native

    def source_footer(refs: Sequence[EvidenceRef], base: Path) -> str:
        links = [storage.markdown_link(f"Источник, строка {ref['line']}", root / ref["path"], base)
                 for ref in refs]
        return " · ".join(filter(None, [row["date"], *links]))

    if not _portable(root, row["text"], cache):
        return None, None
    if row.get("entryId") and not raw[0].rstrip("\r\n").startswith(project_updates.ENTRY_MARKER):
        entry_id = row["entryId"]
        meta = dict((state_entries or {}).get(entry_id) or {})
        if not meta:
            return None, None
        footer = meta.get("footer", "")
        if not isinstance(footer, str):
            return None, None
        if not row["sources"]:
            return list(raw), (entry_id, meta)
        try:
            references = [evidence.resolve_source(root, item, records=cache.sources, allow_originals=True)
                          for item in row["sources"]]
        except (ValueError, OSError):
            return None, None

        min_len = 3 if row.get("compact") else 2
        if footer != source_footer(row["sources"], source.parent) or len(raw) < min_len or footer != raw[-1].rstrip("\r\n"):
            return None, None
        new_footer = source_footer(references, parent)
        arc_base = parent.relative_to(root).as_posix()
        meta.update(
            sources=references,
            footer=new_footer,
            footerLinks=entry_matcher.extract_footer_links(new_footer, base_dir="" if arc_base == "." else arc_base),
            digest=project_updates.entry_digest(row["text"] + "\0" + new_footer),
            textDigest=entry_matcher.text_digest(row["text"], new_footer),
            textSnapshot=row["text"],
        )
        rendered = list(raw)
        rendered[-1] = new_footer + raw[-1][len(footer):]
        return rendered, (entry_id, meta)
    old_header = raw[0].rstrip("\r\n")
    meta = json.loads(old_header[len(project_updates.ENTRY_MARKER):-4])
    footer = meta.get("footer", "")
    if not row["sources"]:
        return list(raw), None
    try:
        references = [evidence.resolve_source(root, item, records=cache.sources, allow_originals=True)
                      for item in row["sources"]]
    except (ValueError, OSError):
        return None, None

    if footer != source_footer(row["sources"], source.parent) or footer != raw[-2].rstrip("\r\n"):
        return None, None
    new_footer = source_footer(references, parent)
    meta.update(footer=new_footer, digest=project_updates.entry_digest(row["text"] + "\0" + new_footer))
    rendered = list(raw)
    rendered[0] = project_updates.ENTRY_MARKER + storage.comment_json(meta) + " -->" + raw[0][len(old_header):]
    rendered[-2] = new_footer + raw[-2][len(footer):]
    return rendered, None


def _archive(path: Path, record: Record, relative: str, entries: list[Rendered], lines: list[str],
             lineage: Lineage | None) -> tuple[bytes, Origin]:
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    output = [f"# {record['title']} · {path.name[:7]}{newline}"]
    old_lines = {}
    spans: list[ArchivedRange] = []
    frozen_entries = {}
    for section in (*_LEGACY, _NATIVE):
        selected = [(entry, rendered, frozen) for entry, rendered, frozen in entries if entry.section == section]
        if not selected:
            continue
        output += [newline, f"## {section}{newline}"]
        for entry, rendered, frozen in selected:
            if frozen is not None:
                frozen_entries[frozen[0]] = frozen[1]
            output.append(newline)
            raw = lines[entry.start:entry.stop]
            # Isolate navigation anchors from the original byte spans. Old links
            # to the heading line (including its Markdown) still verify unchanged.
            anchors = {body: i for i, (_, _, body) in headings(raw).items()} if section != _NATIVE else {}
            begin = 0
            for end in sorted(set(anchors) | {len(raw)}):
                start = len(output) + 1
                for offset in range(begin, end):
                    old, new = raw[offset], rendered[offset]
                    if not new.endswith(("\n", "\r")):
                        new += newline
                    if old != new:
                        old_lines[str(len(output)+1)] = old
                    output.append(new)
                spans.append({"section": section, "start": entry.start+begin+1, "end": entry.start+end,
                              "archiveStart": start, "sha256": _hash("".join(raw[begin:end]).encode())})
                if end in anchors:
                    output.extend([newline, f"^sb-history-{entry.start+anchors[end]+1}" + newline, newline])
                begin = end
    meta: Origin = {"id": record["id"], "path": relative, "revision": record["revision"],
            "ranges": spans, "originalLines": old_lines}
    if frozen_entries:
        meta["entries"] = frozen_entries
    if lineage is not None:
        origin_lineage: Lineage = meta
        origin_lineage.update(lineage)
    return "".join(output).encode(), meta


def _verify(data: bytes, meta: Origin, record: Record, source_lines: list[str]) -> None:
    archived = data.decode().splitlines(keepends=True)
    if (meta["id"], meta["revision"]) != (record["id"], record["revision"]):
        raise storage.ConflictError("Архив относится к другой версии карточки.")
    original = original_lines(archived, meta)
    for span in meta["ranges"]:
        start, end, archived_start = span["start"] - 1, span["end"], span["archiveStart"] - 1
        moved = original[archived_start:archived_start + end-start]
        if moved != source_lines[start:end] or _hash("".join(moved).encode()) != span["sha256"]:
            raise storage.ConflictError("Строки архива отличаются от исходной карточки.")


def _receipt(root: Path, previous: Sequence[Mapping[str, object]], folder: Path, owner_type: str) -> list[ArchivePart]:
    archives: list[ArchivePart] = []
    pattern = archive_reader.part_pattern_for(owner_type)
    for item in previous:
        path_string, count = item["path"], item["entries"]
        if not isinstance(path_string, str) or not isinstance(count, int):
            raise storage.ConflictError("Некорректный путь подтверждённого архива.")
        rel = Path(path_string)
        if rel.parent != folder or not pattern.fullmatch(rel.name):
            raise storage.ConflictError("Некорректный путь подтверждённого архива.")
        path = storage.inside_vault(root, rel)
        if not path.is_file() or _hash(path.read_bytes()) != item["sha256"]:
            raise storage.ConflictError("Подтверждённый архив истории изменился.")
        if "originSha256" in item:
            arc_state = state_store.archive_state_path(root, "history", archive_reader.archive_state_key(rel.as_posix()))
            if not arc_state.is_file() or _hash(arc_state.read_bytes()) != item["originSha256"]:
                raise storage.ConflictError("Метаданные подтверждённого архива истории изменились.")
        bucket = rel.name[:7]
        row: ArchivePart = {"path": rel.as_posix(), "quarter": bucket, "entries": count}
        if owner_type == "direction":
            row["period"] = bucket
        archives.append(row)
    if len(previous) != previous[0]["parts"] or len({a["path"] for a in archives}) != len(archives):
        raise storage.ConflictError("В карточке сохранилась только часть ссылок на архив.")
    return archives


def _reviewed_entries(root: Path, source: Path, record: Record, lines: list[str], entries: list[Entry],
                      review: object) -> tuple[int, str, str] | None:
    """Bind an operator's link decisions to exact source bytes before moving anything."""
    if (not isinstance(review, dict) or not set(review) <= {"revision", "sourceFooter", "wikiLink"}
            or not set(review) & {"sourceFooter", "wikiLink"}):
        raise ValueError("Укажите ревизию и проверенную ссылку или источник карточки.")
    if review.get("revision") != record["revision"]:
        raise storage.ConflictError("Проверенные ссылки относятся к другой версии карточки.")
    replacement = None
    for name, fields in (("sourceFooter", {"line", "target"}), ("wikiLink", {"line", "old", "new"})):
        if name not in review:
            continue
        item = review[name]
        if not isinstance(item, dict) or set(item) != fields or type(item["line"]) is not int:
            raise ValueError("Некорректные поля проверенной ссылки.")
        number = item["line"]
        entry = next((e for e in entries if e.native is None and e.start < number <= e.stop), None)
        if entry is None:
            raise ValueError("Проверенная строка находится вне датированной записи истории.")
        line = lines[number-1].rstrip("\r\n")
        if name == "sourceFooter":
            target = item["target"]
            if (not isinstance(target, str) or not target or "\\" in target or Path(target).is_absolute()
                    or storage.is_personalization_path(target)
                    or any(not p or p.startswith(".") for p in target.split("/"))):
                raise ValueError("Укажите путь к источнику внутри хранилища.")
            path = storage.inside_vault(root, target)
            label = re.fullmatch(r"\[([^\[\]]+)\]\([^()]+\)", line)
            following = next((i for i in range(number, len(lines)) if lines[i].strip()), None)
            if following is not None and headings(lines, start=record["body_start"]-1).get(following, (7,))[0] > 2:
                raise ValueError("Источник всей карточки должен завершать раздел истории.")
            if (not label or not path.is_file() or line != storage.markdown_link(label[1], path, source.parent)
                    or number != entry.stop or number < entry.start + 3 or lines[number-2].strip()
                    or not lines[entry.start].startswith("### ")):
                raise ValueError("Конец снимка не совпадает с отдельной ссылкой на источник карточки.")
            entry.footer_line = number
            entry.stop = number - 1
            while entry.stop > entry.start+1 and not lines[entry.stop-1].strip():
                entry.stop -= 1
        else:
            old, new = item["old"], item["new"]
            if (not all(isinstance(value, str) and _WIKI.fullmatch(value) for value in (old, new))
                    or old == new or [m[0] for m in _WIKI.finditer(line)].count(old) != 1
                    or not _portable(root, new, ReadCache())):
                raise ValueError("Проверьте исходную вики-ссылку и точный адрес назначения.")
            replacement = (number, old, new)
    return replacement


def rotate(root: Path | str, card_id: str | None, *, as_of: date | str | None = None,
           keep_days: int | None = None, min_kept: int = 5, max_live: int | None = None,
           apply: str | None = None, reviewed_links: object = None, auto_archive: bool = False) -> dict[str, object]:
    """Preview one project/direction or publish exactly the preview revision under an exclusive lock."""
    if not card_id:
        raise ValueError("Укажите ID записи.")
    if keep_days is not None and (type(keep_days) is not int or keep_days < 0):
        raise ValueError("Возраст записей должен быть неотрицательным целым.")
    if type(min_kept) is not int or min_kept < 0:
        raise ValueError("Число сохраняемых записей должно быть неотрицательным целым.")
    if max_live is not None and (type(max_live) is not int or max_live < 0):
        raise ValueError("Лимит живых записей должен быть неотрицательным целым.")
    if type(auto_archive) is not bool:
        raise ValueError("Параметр auto_archive должен быть логическим.")
    if apply is not None and (not isinstance(apply, str) or not re.fullmatch(r"[0-9a-f]{64}", apply)):
        raise ValueError("Для применения укажите ревизию предпросмотра.")
    if isinstance(as_of, str):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of):
            raise ValueError("Укажите дату проверки в формате ГГГГ-ММ-ДД.")
        as_of = date.fromisoformat(as_of)
    day = date.today() if as_of is None else as_of
    if type(day) is not date:
        raise ValueError("Укажите дату проверки в формате ГГГГ-ММ-ДД.")
    root = Path(root).resolve()
    writing = apply is not None or auto_archive
    with storage.write_lock(root) if writing else storage.vault_lock(root, write=False):
        source, original, record, _ = project_updates.load_stream_card(root, card_id)
        is_direction = record["type"] == "direction"
        eff_keep_days = (14 if is_direction else 60) if keep_days is None else keep_days
        eff_max_live = (12 if is_direction else None) if max_live is None else max_live
        relative = source.relative_to(root).as_posix()
        folder = archive_reader.base_for(record["type"]) / archive_reader.owner_folder(card_id)
        lines = original.decode().splitlines(keepends=True)
        active = archive_reader.pointers(record, root=root)
        for pointer in active:
            # Also reject a new rotation if an older referenced part was edited or lost.
            archive_reader.read_path(root, pointer, owner=(source, record))
        previous = [item for item in active.values() if apply and item.get("plan") == apply]
        result: ArchiveResult = {"id": card_id, "type": record["type"], "path": relative, "asOf": day.isoformat(),
                  "applied": False, "archives": [], "moved": 0, "skippedLinks": 0}
        if previous:
            confirmed = _receipt(root, previous, folder, record["type"])
            return {**result, "applied": True, "alreadyApplied": True, "revision": apply,
                    "moved": sum(item["entries"] for item in confirmed), "archives": confirmed}

        entries_state = project_updates.load_entries_state(root, record)
        sections: defaultdict[str, list[Entry]] = defaultdict(list)
        candidates = list(_entries(record, lines, root=root, state_entries=entries_state))
        replacement = None
        if reviewed_links is not None:
            replacement = _reviewed_entries(root, source, record, lines, candidates, reviewed_links)
        for entry in candidates:
            sections[entry.section].append(entry)
        buckets: defaultdict[str, list[Rendered]] = defaultdict(list)
        archived_compact_ids = set()
        cache = ReadCache()
        parent = storage.inside_vault(root, folder)
        for entries in sections.values():
            dated = sorted(entries, key=lambda item: item.day, reverse=True)
            for idx, entry in enumerate(dated):
                if idx < min_kept:
                    continue
                too_old = (day - entry.day).days > eff_keep_days
                over_cap = eff_max_live is not None and idx >= eff_max_live
                if not (too_old or over_cap):
                    continue
                raw = lines[entry.start:entry.stop]
                if replacement and entry.start < replacement[0] <= entry.stop:
                    number, old, new = replacement
                    index = number - entry.start - 1
                    raw[index] = _WIKI.sub(lambda m: new if m[0] == old else m[0], raw[index])
                rendered, frozen = _render_entry(root, source, parent, entry, raw, cache, state_entries=entries_state)
                if rendered is None:
                    result["skippedLinks"] += 1
                    continue
                if frozen is not None:
                    archived_compact_ids.add(frozen[0])
                bucket = (f"{entry.day.year:04d}-{entry.day.month:02d}" if is_direction
                          else f"{entry.day.year:04d}-Q{(entry.day.month-1)//3+1}")
                buckets[bucket].append((entry, rendered, frozen))
        for bucket, batch in sorted(buckets.items()):
            batch.sort(key=lambda item: item[0].start)
            rel = folder / f"{bucket}-{record['revision']}.md"
            row: ArchivePart = {"path": rel.as_posix(), "quarter": bucket, "entries": len(batch)}
            if is_direction:
                row["period"] = bucket
            result["archives"].append(row)
            result["moved"] += len(batch)
        archives: list[ArchiveWrite] = []
        body: list[str] = []
        if buckets:
            body, retained = _project_layout(root, source, lines, buckets, result["archives"])
            lineage: Lineage | None = {"retained": retained, "beforeContent": archive_reader.content_revision("".join(lines)),
                       "afterContent": archive_reader.content_revision("".join(body))}
            for item in result["archives"]:
                rel = Path(item["path"])
                data, meta = _archive(rel, record, relative, buckets[item["quarter"]], lines, lineage)
                _verify(data, meta, record, lines)
                state_key = archive_reader.archive_state_key(rel.as_posix())
                arc_state_path, _, arc_state_after = state_store.prepare_archive_state(
                    root, "history", state_key, {"archivePath": rel.as_posix(), "origin": meta}
                )
                archives.append((rel, data, meta, arc_state_path, arc_state_after))
                lineage = None  # One shared map per original card revision.
        verdict = [record["revision"], relative, day.isoformat(), eff_keep_days, min_kept,
                   [(rel.as_posix(), _hash(data), _hash(arc_state_after))
                    for rel, data, _, _, arc_state_after in archives]]
        if eff_max_live is not None:
            verdict.append(eff_max_live)
        token = _hash(storage.comment_json(verdict).encode())
        result["revision"] = token
        if apply is None and not auto_archive:
            return dict(result)
        if apply is not None and token != apply:
            raise storage.ConflictError("План архивации изменился. Получите новый предпросмотр.")
        if archives:
            _publish(root, source, record, original, lines, archives, result, body,
                     entries_state=entries_state, archived_compact_ids=archived_compact_ids)
        return {**result, "applied": True}


def _publish(root: Path, source: Path, record: Record, original: bytes, lines: list[str], archives: list[ArchiveWrite],
             result: ArchiveResult, body: list[str], *, entries_state: EntryState | None = None,
             archived_compact_ids: Collection[str] = ()) -> None:
    # Archives and their Archive/State/history/ files are inert until the owner card's
    # state points at them. An interrupted publisher reuses exact matches.
    new_pointers = []
    for rel, data, _, arc_state_path, arc_state_after in archives:
        target = storage.inside_vault(root, rel)
        if target.exists() and (not target.is_file() or target.read_bytes() != data):
            raise storage.ConflictError(f"Архив {rel} уже существует с другим содержимым.")
        if arc_state_path.exists() and (not arc_state_path.is_file() or arc_state_path.read_bytes() != arc_state_after):
            raise storage.ConflictError(f"Метаданные архива {rel} уже существуют с другим содержимым.")
    for item, (rel, data, meta, arc_state_path, arc_state_after) in zip(result["archives"], archives):
        target = storage.inside_vault(root, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            storage.replace_bytes(target, None, data)
        stored = target.read_bytes()
        if stored != data:
            raise storage.ConflictError(f"Архив {rel} уже существует с другим содержимым.")
        _verify(stored, meta, record, lines)
        arc_state_path.parent.mkdir(parents=True, exist_ok=True)
        if not arc_state_path.exists():
            storage.replace_bytes(arc_state_path, None, arc_state_after)
        if arc_state_path.read_bytes() != arc_state_after:
            raise storage.ConflictError(f"Метаданные архива {rel} уже существуют с другим содержимым.")
        new_pointers.append({
            "path": rel.as_posix(),
            "sha256": _hash(data),
            "originSha256": _hash(arc_state_after),
            "plan": result["revision"],
            "entries": item["entries"],
            "parts": len(archives),
        })

    present_hist, existing_hist = state_store.get_domain(root, record["type"], record["id"], "historyArchives")
    prior_pointers = list(existing_hist) if present_hist and isinstance(existing_hist, list) else []
    updates: dict[str, object] = {"historyArchives": [*new_pointers, *prior_pointers]}
    if archived_compact_ids and entries_state is not None:
        updates["entries"] = {k: v for k, v in entries_state.items() if k not in archived_compact_ids}
    s_path, s_before, s_after = state_store.prepare_domains(root, record["type"], record["id"], updates)
    after_md = "".join(body).encode()
    storage.publish_transaction(root, [(source, original, after_md), (s_path, s_before, s_after, source)])


def _project_layout(root: Path, source: Path, lines: list[str], quarters: Mapping[str, list[Rendered]],
                    archives: list[ArchivePart]) -> tuple[list[str], list[RetainedRange]]:
    """Build the clean working file with Markdown archive links and retained line maps."""
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    remaining: list[tuple[int | None, str]] = list(enumerate(lines, 1))
    destinations = {item["quarter"]: root / item["path"] for item in archives}
    moved = [(entry, destinations[quarter]) for quarter, entries in quarters.items() for entry, _, _ in entries]
    for entry, dest in sorted(moved, key=lambda item: item[0].start, reverse=True):
        if entry.footer_line:
            at = entry.footer_line - 1
            titles = {title.casefold() for _, title, _ in headings(lines).values()}
            label = "Источник карточки"
            suffix = 2
            while label.casefold() in titles:
                label = f"Источник карточки ({suffix})"
                suffix += 1
            remaining[at:at] = [(None, "## " + label + newline), (None, newline)]
        # Keep original Obsidian heading anchors next to their precise archive links.
        stubs: list[tuple[int | None, str]] = []
        raw = lines[entry.start:entry.stop]
        for i, (_, _, body) in headings(raw).items():
            link = storage.markdown_link("Открыть запись в архиве", dest, source.parent)
            stubs.extend((None, line.rstrip("\r\n") + newline) for line in raw[i:body])
            stubs.append((None, link[:-1] + f"#^sb-history-{entry.start+i+1})" + newline))
        remaining[entry.start:entry.stop] = stubs
    plain = [text.rstrip("\r\n") for _, text in remaining]
    code, append_at = fenced_lines(plain, comments=True)
    heading = next((i for i, line in enumerate(plain) if i not in code and line == ARCHIVE_SECTION), None)
    if heading is not None:
        append_at = heading + 1
    if append_at and not remaining[append_at-1][1].endswith(("\r", "\n")):
        # Terminate the preceding physical line before inserting the new section or link.
        _, text = remaining[append_at-1]
        remaining[append_at-1] = (None, text + newline)
    if heading is None:
        remaining[append_at:append_at] = [(None, newline), (None, ARCHIVE_SECTION + newline), (None, newline)]
        append_at += 3
    pointer_lines = []
    for item in archives:
        link = storage.markdown_link(item["quarter"], root / item["path"], source.parent)
        pointer_lines.append((None, link + newline))
    remaining[append_at:append_at] = pointer_lines

    retained: list[RetainedRange] = []
    for position, (original, _) in enumerate(remaining, 1):
        if original is None:
            continue
        if (retained and original == retained[-1]["end"] + 1
                and position == retained[-1]["currentStart"] + original - retained[-1]["start"]):
            retained[-1]["end"] = original
        else:
            retained.append({"start": original, "end": original, "currentStart": position})
    for span in retained:
        span["sha256"] = _hash("".join(lines[span["start"]-1:span["end"]]).encode())
    return [text for _, text in remaining], retained
