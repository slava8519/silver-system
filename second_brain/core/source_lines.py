"""Classify citable Markdown lines without changing their positions in the file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Collection, Iterator, Mapping
import re

from . import archive_reader, project_layout
from .markdown_sections import headings, prose_lines


_ARCHIVE_LINK = re.compile(r"^\[(?:Открыть запись в архиве|[0-9]{4}-(?:Q[1-4]|[0-9]{2}))\]\([^)]*/Archive/(?:ProjectHistory|DirectionHistory)/")
_THEMATIC_BREAK = re.compile(r"[-*_](?:\s*[-*_]){2,}")
_HISTORY = re.compile(
    r"(?:история(?:\s+(?:статус\w*|изменени\w*|верси\w*|свод\w*|событи\w*|решени\w*|закрытых)\b.*)?"
    r"|журнал(?:\s+(?:изменений|событий|статусов|решений))?"
    r"|архив(?:\s+(?:истории|статус\w*|свод\w*|запис\w*|событи\w*|\d{4})\b.*)?"
    r"|(?:предыдущ\w*|прежн\w*|прошл\w*|архивн\w*)\s+(?:статус\w*|свод\w*|состоян\w*|сним\w*|верси\w*)\b.*"
    r"|сним(?:ок|ки)\s+(?:рабочего\s+)?(?:состояни\w*|статус\w*)\b.*"
    r"|history|(?:status|change|revision|event)\s+(?:history|log)|changelog|journal"
    r"|(?:previous|past|archived)\s+(?:status(?:es)?|states?|summaries|snapshots?)\b.*"
    r"|(?:archive|archives|snapshots?)(?:\s+\d{4}\b.*)?)", re.I)


def lines(
    record: Mapping[str, Any], *, hidden: Collection[int] | None = None, root: Path | None = None
) -> Iterator[tuple[int, str, bool]]:
    """Yield source number, searchable text and whether the line belongs to history."""
    body = record["body"].splitlines()
    visible = dict(prose_lines(body))
    if record["type"] in archive_reader.ARCHIVE_TYPES:
        for number, text in archive_reader.visible_lines(record).items():
            index = number - record["body_start"]
            if index in visible:
                yield number, visible[index], True
        return
    is_stream = record["type"] in ("project", "direction")
    if hidden is None:
        hidden = project_layout.projection(record, root=root)[1] if is_stream else ()
    section_heads = headings(body)
    history_level = 0
    summary_log = False
    for i, text in enumerate(body):
        number = record["body_start"] + i
        if _ARCHIVE_LINK.match(text):
            continue
        heading = section_heads.get(i)
        if heading:
            level, title, _ = heading
            if not history_level or level <= history_level:
                summary_log = is_stream and text == project_layout.HISTORY_TITLE
                journal = is_stream and title.casefold() == "последнее"
                history_level = level if journal or _HISTORY.fullmatch(title) else 0
            if is_stream and title.casefold() == "архив истории":
                continue
        if i in visible and number not in hidden:
            yield number, visible[i], bool(history_level)
        elif summary_log and text.startswith(project_layout.HISTORY_MARKER) and text.endswith(" -->"):
            try:
                change = json.loads(text[len(project_layout.HISTORY_MARKER):-4])
                previous = change["before"]
                if isinstance(previous, dict) and isinstance(previous.get("text"), str) and previous["text"]:
                    yield number, previous["text"], True
            except (ValueError, KeyError, TypeError):
                continue


def visible_body_lines(
    record: Mapping[str, Any], *, history: bool | None = None, root: Path | None = None
) -> Iterator[tuple[int, str]]:
    """All citable lines for source views, or just one search scope."""
    if "candidate_lines" in record:
        return iter(record["candidate_lines"])
    return ((number, text) for number, text, past in lines(record, root=root)
            if history is None or past == history)


def source_lines(
    path: Path, record: Mapping[str, Any], hidden: Collection[int], *, root: Path | None = None
) -> Iterator[tuple[int, str, bool]]:
    found_current = False
    for number, line, history in lines(record, hidden=hidden, root=root):
        stripped = line.strip()
        if stripped and stripped != "# " + record["title"] and not _THEMATIC_BREAK.fullmatch(stripped):
            if not history:
                found_current = True
            yield number, line, history
    if not found_current and record["type"] not in archive_reader.ARCHIVE_TYPES:
        # Empty cards still have a citable title in their Markdown source.
        raw = record.get("raw") or path.read_text(encoding="utf-8")
        for number, line in enumerate(raw.splitlines(), 1):
            if line.startswith("title:") or line.strip() == "# " + record["title"]:
                yield number, line, False
                return
