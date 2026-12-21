"""Shared Markdown roles, sections and source rows of environment and analysis notes."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping

from .markdown_sections import headings, prose_lines
from .storage import iso_date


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
# str.splitlines() counts these for read_lines, but Markdown does not start a new row there.
_SOFT_BREAK = re.compile(r"[\v\f\x1c-\x1e\x85\u2028\u2029]")
SOURCE_KEY_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}"
# Match sourceKeys in the web editor. A copied label can be separated from
# its ASCII key by a tab or any Unicode space separator, including NBSP.
_KEY_SPACE = r"[\t \u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]"
_SOURCE = re.compile(
    rf"[-*][ \t]+(?:mcp:[ \t]+({SOURCE_KEY_PATTERN})(?={_KEY_SPACE}|$)"
    rf"|({SOURCE_KEY_PATTERN}-lab){_KEY_SPACE}+—{_KEY_SPACE}+)",
    re.IGNORECASE | re.ASCII,
)


def validate_source_key(key: object) -> str:
    if not isinstance(key, str) or not (1 <= len(key) <= 64) or re.fullmatch(SOURCE_KEY_PATTERN, key) is None:
        raise ValueError("Проверьте ключ источника MCP.")
    return key


def note_role(record: Mapping[str, Any]) -> str | None:
    if record.get("type") != "note":
        return None
    aliases = record.get("aliases", ())
    names = [marker.split("/")[0] for marker in NOTE_MARKERS if marker in aliases]
    return names[0] if len(names) == 1 else None


@dataclass
class NoteSources:
    keys: list[str]
    contexts: list[dict[str, Any]]
    warnings: list[str]


def _valid_context(parts: list[str]) -> bool:
    if len(parts) != 6 or any(not part or "|" in part or "\0" in part for part in parts):
        return False
    source, instance, resource, status, checked, purpose = parts
    return (
        re.fullmatch(SOURCE_KEY_PATTERN, source) is not None
        and len(instance) <= 100 and len(resource) <= 160 and len(purpose) <= 320
        and status in ("current", "candidate", "retired")
        and (iso_date(checked) is not None or (checked == "-" and status != "current"))
    )


def _sources(rows: list[tuple[int, str]]) -> NoteSources:
    """Resolve visible declarations before their uses, preserving document order."""
    declared: dict[str, None] = {}
    for _, text in rows:
        if _SOFT_BREAK.search(text):
            continue
        if match := _SOURCE.match(text):
            key = match[1] or match[2]
            if len(key) <= 96:
                declared[key] = None

    warnings = []
    contexts: dict[tuple[str, str, str], dict[str, Any] | None] = {}
    for line, text in rows:
        if not text.startswith("- context:"):
            continue
        parts = [part.strip() for part in text[len("- context:"):].split(" | ")]
        if len(parts) < 3:
            warnings.append(f"Строка {line}. Проверьте формат и поля context.")
            continue
        source, instance, resource = parts[:3]
        identity = (source, instance, resource)
        # A conflicting edit with an invalid status or date must not leave the
        # older row looking current. Never pick a winner by date or position.
        if identity in contexts:
            contexts[identity] = None
            warnings.append(f"Строка {line}. Повторяется сочетание источника, экземпляра и ресурса. "
                            "Все его варианты пропущены.")
            continue
        contexts[identity] = None
        if not text.startswith("- context: ") or _SOFT_BREAK.search(text) or not _valid_context(parts):
            warnings.append(f"Строка {line}. Проверьте формат и поля context.")
            continue
        if source not in declared:
            warnings.append(f"Строка {line}. Для context не объявлен источник MCP.")
            continue
        status, checked, purpose = parts[3:]
        contexts[identity] = dict(source=source, instance=instance, resource=resource, status=status,
                                  checked=checked, purpose=purpose, line=line)
    return NoteSources(list(declared), [row for row in contexts.values() if row is not None], warnings)


@dataclass
class NoteDetails:
    sections: dict[str, str]
    references: dict[str, int]
    warnings: list[str]
    sources: NoteSources


def _scan_note_body(
    kind: str, body: str, *, body_start: int = 1,
) -> tuple[dict[str, str], dict[str, int], list[str], list[tuple[int, str]], bool]:
    titles = _TITLES[kind]
    keys = {title.casefold(): key for key, names in titles.items() for title in names}
    sections = dict.fromkeys(titles, "")
    warnings: list[str] = []
    links = "verification" if kind == "environment" else "links"
    target = "project" if kind == "environment" else "environment"
    lines = body.splitlines(keepends=True)
    offsets = list(range(len(lines)))
    if _SOFT_BREAK.search(body):
        lines = re.split(r"(?<=\n)|(?<=\r)(?!\n)", body)
        offset = 0
        offsets = []
        for line in lines:
            offsets.append(offset)
            offset += 1 + len(_SOFT_BREAK.findall(line))
    outline = headings(lines)
    bounds = [i for i, (level, _, _) in outline.items() if level <= 2] + [len(lines)]
    seen: set[str] = set()
    direct = {links: range(0), "sources": range(0)}
    for pos, end in zip(bounds, bounds[1:]):
        level, title, start = outline[pos]
        key = keys.get(title.casefold())
        if level != 2 or not key:
            continue
        if key in seen:
            warnings.append(f"Раздел «{title}» повторяется. Проверьте Markdown.")
            if key in direct:
                direct[key] = range(0)
            continue
        seen.add(key)
        sections[key] = "".join(lines[start:end]).strip("\r\n")
        if key in direct:
            direct[key] = range(start, next((i for i in outline if i >= start), end))

    references: dict[str, int] = {}
    source_rows: list[tuple[int, str]] = []
    invalid = False
    for i, text in prose_lines([line.rstrip("\r\n") for line in lines]):
        if i in direct["sources"]:
            source_rows.append((body_start + offsets[i], text))
        if i not in direct[links]:
            continue
        match = _LINK.fullmatch(text)
        if match and match[1] == target:
            if kind == "analysis" and references:
                invalid = True
            references.setdefault(match[2], offsets[i])
        elif text.startswith("- " + target + ":"):
            invalid = True
        elif kind == "environment" and (old := _SHOP_LINK.fullmatch(text)):
            references.setdefault(old[1], offsets[i])
    return sections, references, warnings, source_rows, invalid


def declared_source_lines(body: str, *, body_start: int = 1) -> dict[str, tuple[str, ...]]:
    """Return exact `- mcp: <key> ...` declaration lines from the single Sources section."""
    _, _, _, source_rows, _ = _scan_note_body("environment", body, body_start=body_start)
    declared: dict[str, list[str]] = {}
    for _, text in source_rows:
        if _SOFT_BREAK.search(text):
            continue
        match = _SOURCE.match(text)
        if match is None or match[1] is None:
            continue
        key = match[1]
        if not (1 <= len(key) <= 64):
            continue
        declared.setdefault(key, []).append(text.strip())
    return {key: tuple(rows) for key, rows in declared.items()}


def parse_note(kind: str, body: str, *, body_start: int = 1) -> NoteDetails:
    """Only direct, visible rows of the designated section declare relationships."""
    sections, references, warnings, source_rows, invalid = _scan_note_body(kind, body, body_start=body_start)
    if kind == "analysis" and (invalid or len(references) != 1):
        warnings.append("Для связи разбора укажите ровно одну строку «- environment: ID» в разделе связей.")
        references.clear()
    if kind == "environment":
        if invalid:
            warnings.append("Проверьте строки «- project: ID» в разделе связей.")
        if any(not sections[key].strip() for key in ("purpose", "scope", "sources")):
            warnings.append("Заполните назначение, границы и источники окружения.")
    sources = _sources(source_rows)
    warnings.extend(sources.warnings)
    return NoteDetails(sections, references, warnings, sources)


def note_references(record: Mapping[str, Any]) -> dict[str, int]:
    """Map each explicitly linked ID to its first zero-based row in the body."""
    kind = note_role(record)
    return parse_note(kind, record["body"]).references if kind else {}
