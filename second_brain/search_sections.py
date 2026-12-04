"""Classify citable Markdown lines without changing their positions in the file."""

import json
import re

from . import archive_reader, project_layout
from .markdown_sections import headings, prose_lines


_ARCHIVE_LINK = re.compile(r"^\[(?:Открыть запись в архиве|[0-9]{4}-Q[1-4])\]\([^)]*/Archive/ProjectHistory/")
_HISTORY = re.compile(
    r"(?:история(?:\s+(?:статус\w*|изменени\w*|верси\w*|свод\w*|событи\w*|решени\w*|закрытых)\b.*)?"
    r"|журнал(?:\s+(?:изменений|событий|статусов|решений))?"
    r"|архив(?:\s+(?:истории|статус\w*|свод\w*|запис\w*|событи\w*|\d{4})\b.*)?"
    r"|(?:предыдущ\w*|прежн\w*|прошл\w*|архивн\w*)\s+(?:статус\w*|свод\w*|состоян\w*|сним\w*|верси\w*)\b.*"
    r"|сним(?:ок|ки)\s+(?:рабочего\s+)?(?:состояни\w*|статус\w*)\b.*"
    r"|history|(?:status|change|revision|event)\s+(?:history|log)|changelog|journal"
    r"|(?:previous|past|archived)\s+(?:status(?:es)?|states?|summaries|snapshots?)\b.*"
    r"|(?:archive|archives|snapshots?)(?:\s+\d{4}\b.*)?)", re.I)


def lines(record, *, hidden=None):
    """Yield source number, searchable text and whether the line belongs to history."""
    body = record["body"].splitlines()
    visible = dict(prose_lines(body))
    if record["type"] == "project_history":
        for number, text in archive_reader.visible_lines(record).items():
            index = number - record["body_start"]
            if index in visible:
                yield number, visible[index], True
        return
    if hidden is None:
        hidden = project_layout.projection(record)[1] if record["type"] == "project" else ()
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
                summary_log = record["type"] == "project" and text == project_layout._HISTORY_TITLE
                journal = record["type"] == "project" and title.casefold() == "последнее"
                history_level = level if journal or _HISTORY.fullmatch(title) else 0
            if record["type"] == "project" and title.casefold() == "архив истории":
                continue
        if i in visible and number not in hidden:
            yield number, visible[i], bool(history_level)
        elif summary_log and text.startswith(project_layout._HISTORY) and text.endswith(" -->"):
            try:
                change = json.loads(text[len(project_layout._HISTORY):-4])
                previous = change["before"]
                if isinstance(previous, dict) and isinstance(previous.get("text"), str) and previous["text"]:
                    yield number, previous["text"], True
            except (ValueError, KeyError, TypeError):
                continue


def visible_body_lines(record, *, history=None):
    """All citable lines for source views, or just one search scope."""
    if "candidate_lines" in record:
        return iter(record["candidate_lines"])
    return ((number, text) for number, text, past in lines(record)
            if history is None or past == history)


def source_lines(path, record, hidden):
    found_current = False
    for number, line, history in lines(record, hidden=hidden):
        if line.strip() and line.strip() != "# " + record["title"]:
            if not history:
                found_current = True
            yield number, line, history
    if not found_current and record["type"] != "project_history":
        # Empty cards still have a citable title in their Markdown source.
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.startswith("title:") or line.strip() == "# " + record["title"]:
                yield number, line, False
                return
