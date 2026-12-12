"""Shared Markdown roles, sections and source rows of environment and analysis notes."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping

from .markdown_sections import headings, prose_lines


_TITLES = {
    "environment": {
        "purpose": ("Назначение", "Purpose"),
        "scope": ("Границы", "Scope"),
        "objects": ("Объекты", "Objects"),
        "sources": ("Источники", "Sources"),
        "matching": ("Сопоставление", "Matching"),
        "verification": ("Связи и проверка", "Links and verification"),
    },
    "analysis": {
        "question": ("Вопрос", "Question"),
        "conclusion": ("Вывод", "Conclusion"),
        "evidence": ("Основания", "Evidence"),
        "limitations": ("Ограничения", "Limitations"),
        "next": ("Следующая проверка", "Next check"),
        "links": ("Связи", "Links"),
    },
}
NOTE_MARKERS = ("environment/v1", "analysis/v1")
_LINK = re.compile(r"- (project|environment):[ \t]+([^\s\[\]]+)(?:[ \t]+\[[^\]]+\]\([^\s()]+\))?[ \t]*")
# The original shop example predates the editable form.
_SHOP_LINK = re.compile(r"Проект «[^»]+» \[[^\]]+\]\([^\s]+\), ID ([^\s\[\]]+)\.[ \t]*")


def note_role(record: Mapping[str, Any]) -> str | None:
    if record.get("type") != "note":
        return None
    aliases = record.get("aliases", ())
    names = [marker.split("/")[0] for marker in NOTE_MARKERS if marker in aliases]
    return names[0] if len(names) == 1 else None


@dataclass
class NoteDetails:
    sections: dict[str, str]
    references: dict[str, int]
    warnings: list[str]


def parse_note(kind: str, body: str) -> NoteDetails:
    """Only direct, visible rows of the designated section declare relationships."""
    titles = _TITLES[kind]
    keys = {title.casefold(): key for key, names in titles.items() for title in names}
    sections = dict.fromkeys(titles, "")
    warnings = []
    links = "verification" if kind == "environment" else "links"
    target = "project" if kind == "environment" else "environment"
    lines = body.splitlines(keepends=True)
    outline = headings(lines)
    bounds = [i for i, (level, _, _) in outline.items() if level <= 2] + [len(lines)]
    seen: set[str] = set()
    link_rows = range(0)
    for pos, end in zip(bounds, bounds[1:]):
        level, title, start = outline[pos]
        key = keys.get(title.casefold())
        if level != 2 or not key:
            continue
        if key in seen:
            warnings.append(f"Раздел «{title}» повторяется. Проверьте Markdown.")
            if key == links:
                link_rows = range(0)
            continue
        seen.add(key)
        sections[key] = "".join(lines[start:end]).strip("\r\n")
        if key == links:
            link_rows = range(start, next((i for i in outline if i >= start), end))

    references: dict[str, int] = {}
    invalid = False
    for i, text in prose_lines(body.splitlines()):
        if i not in link_rows:
            continue
        match = _LINK.fullmatch(text)
        if match and match[1] == target:
            if kind == "analysis" and references:
                invalid = True
            references.setdefault(match[2], i)
        elif text.startswith("- " + target + ":"):
            invalid = True
        elif kind == "environment" and (old := _SHOP_LINK.fullmatch(text)):
            references.setdefault(old[1], i)
    if kind == "analysis" and (invalid or len(references) != 1):
        warnings.append("Для связи разбора укажите ровно одну строку «- environment: ID» в разделе связей.")
        references.clear()
    if kind == "environment":
        if invalid:
            warnings.append("Проверьте строки «- project: ID» в разделе связей.")
        if any(not sections[key].strip() for key in ("purpose", "scope", "sources")):
            warnings.append("Заполните назначение, границы и источники окружения.")
    return NoteDetails(sections, references, warnings)


def note_references(record: Mapping[str, Any]) -> dict[str, int]:
    """Map each explicitly linked ID to its first zero-based row in the body."""
    kind = note_role(record)
    return parse_note(kind, record["body"]).references if kind else {}
