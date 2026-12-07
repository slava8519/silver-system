"""Keep fenced Markdown examples outside the sections managed by card editors."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from hashlib import sha256
import re
from typing import Iterator, NamedTuple, Sequence


FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)")


def fenced_lines(lines: Sequence[str], *, comments: bool = False) -> tuple[set[int], int]:
    """Return the protected line indices and a safe position for appending new sections."""
    code = set()
    fence = ""
    opening = len(lines)
    comment = False
    for index, line in enumerate(lines):
        if comments and not fence and (comment or _COMMENT.match(line)):
            if not comment:
                opening = index
            code.add(index)
            comment = "-->" not in line
            if not comment:
                opening = len(lines)
            continue
        match = FENCE.match(line)
        if fence:
            code.add(index)
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = ""
                opening = len(lines)
        elif match and (match[1][0] != "`" or "`" not in match[2]):
            fence = match[1]
            opening = index
            code.add(index)
    return code, opening


def write_section_row(
    body: str, heading: str, marker: str, entry: str | None, newline: str, *, index: int | None = None
) -> str:
    """Keep marked list rows in their section, in their original journal order."""
    lines = body.splitlines(keepends=True)
    fenced, append_at = fenced_lines(lines, comments=True)
    sections = headings(lines)
    start = next((begin for level, title, begin in sections.values() if level == 2 and "## " + title == heading), None)
    rows = [i for i, line in enumerate(lines) if i not in fenced and line.startswith("- ") and has_marker(line, marker)]
    if index is not None:
        lines[index] = entry + newline if entry is not None else ""
        entry = None
    position = append_at
    inside = []
    if start is not None:
        end = next((i for i, (level, _, _) in sections.items() if i >= start and level <= 2), append_at)
        inside = [i for i in rows if start <= i < end]
        position = inside[-1] + 1 if inside else start
    insert = []
    if len(inside) != len(rows):
        # Older writers appended rows below later headings. Moving every marked
        # row together preserves the order of changes to the same parent link.
        insert = [lines[i].rstrip("\r\n") + newline for i in rows if lines[i]]
        for i in rows:
            lines[i] = ""
    if entry is not None:
        insert.append(entry + newline)
    if insert:
        if start is None:
            insert[:0] = [newline, heading + newline, newline]
        if position and lines[position - 1] and not lines[position - 1].endswith(("\r", "\n")):
            insert.insert(0, newline)
        lines[position:position] = insert
    return "".join(lines)


# Inline code and escaped delimiters are literal Markdown, including Obsidian's %% comments.
_INLINE_OR_COMMENT = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|\\[\\<%`]|(?P<opener><!--|%%)")


def has_marker(line: str, marker: str) -> bool:
    """Recognize a trailing metadata comment outside literal code and other comments."""
    at = line.rfind(marker)
    if at < 0:
        return False
    target = at + marker.index("<")
    offset = 0
    while offset <= target:
        match = next((m for m in _INLINE_OR_COMMENT.finditer(line, offset) if m["opener"]), None)
        if match is None or match.start() > target:
            return False
        if match.start() == target:
            return True
        closing = "-->" if match["opener"] == "<!--" else "%%"
        end = line.find(closing, match.end())
        if end < 0:
            return False
        offset = end + len(closing)
    return False


def prose_lines(lines: Sequence[str], *, keep_markers: tuple[str, ...] = ()) -> Iterator[tuple[int, str]]:
    """Yield visible prose with source line indices, omitting comments and fenced examples."""
    fence = ""
    closer = ""
    for index, line in enumerate(lines):
        if not closer:
            match = FENCE.match(line)
            if fence:
                if match and match[1].startswith(fence) and not match[2].strip():
                    fence = ""
                continue
            if match and (match[1][0] != "`" or "`" not in match[2]):
                fence = match[1]
                continue
        if not closer and line.startswith(keep_markers):
            yield index, line
            continue
        visible = []
        rest = line
        while rest:
            if closer:
                _, stop, rest = rest.partition(closer)
                if stop:
                    closer = ""
            else:
                opener = (next((m for m in _INLINE_OR_COMMENT.finditer(rest) if m["opener"]), None)
                          if "<!--" in rest or "%%" in rest else None)
                if opener is None:
                    visible.append(rest)
                    break
                visible.append(rest[:opener.start()])
                rest = rest[opener.end():]
                closer = "-->" if opener["opener"] == "<!--" else "%%"
        if visible or (not line and not closer):
            text = "".join(visible)
            if text.strip() or not line.strip():
                yield index, text


def _body_start(lines: Sequence[str]) -> int:
    if lines and lines[0] == "---":
        return next((i + 1 for i in range(1, len(lines)) if lines[i] in ("---", "...")), 0)
    return 0


def quote_is_visible(lines: Sequence[str], number: int, quote: str) -> bool:
    """Check a one-based citation against Markdown prose or an explicitly cited property."""
    body = _body_start(lines)
    if number <= body:
        return quote in lines[number - 1]
    index = number - body - 1
    return any(i == index and quote in text for i, text in prose_lines(lines[body:number]))


_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_NON_PARAGRAPH = re.compile(r"^(?: {4}| {0,3}(?:\t|>|[-+*]\s|\d+[.)]\s|<|\[[^\]]+\]:))")
_COMMENT = re.compile(r"^ {0,3}<!--")
_LIST_ITEM = re.compile(r"^\s*(?:[-+*]|\d+[.)])\s")
_TABLE_TOKEN = re.compile(r"\\.|\[\[[^\]]*\]\]|(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`)|\|")


def _table_starts(header: str, separator: str) -> bool:
    if "|" not in header or "|" not in separator or "-" not in separator:
        return False
    columns = separator.strip().strip("|").split("|")
    if not all(re.fullmatch(r"\s*:?-+:?\s*", cell) for cell in columns):
        return False
    content = re.sub(r"^\||(?<!\\)\|$", "", header.strip())
    width = 1 + sum(token[0] == "|" for token in _TABLE_TOKEN.finditer(content))
    return width == len(columns)


def headings(lines: Sequence[str], *, start: int = 0) -> dict[int, tuple[int, str, int]]:
    """Map an ATX/Setext heading's first line to (level, title, first body line).

    Coordinates are zero-based. Setext underlining can close a multi-line
    paragraph; its whole title belongs to the following section.
    """
    plain = [text.rstrip("\r\n") for text in lines]
    visible = {start + i: text for i, text in prose_lines(plain[start:])}
    found = {}
    paragraph = None
    in_table = in_list = False
    for i in range(start, len(plain)):
        line = visible.get(i)
        if line is None:
            paragraph = None
            in_table = in_list = False
            continue
        in_table = (in_table and "|" in line) or _table_starts(line, visible.get(i+1, ""))
        in_list = bool(_LIST_ITEM.match(line) or (in_list and (not line or line[0].isspace())))
        if in_table:
            paragraph = None
            continue
        atx = _ATX.match(line)
        if atx:
            title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", atx[2] or "").strip()
            found[i] = (len(atx[1]), title, i+1)
            paragraph = None
            in_list = False
            continue
        if in_list:
            paragraph = None
            continue
        underline = _SETEXT.match(line)
        if underline:
            if paragraph is not None:
                title = " ".join(visible[n].strip() for n in range(paragraph, i))
                found[paragraph] = (1 if underline[1].startswith("=") else 2, title, i+1)
            paragraph = None
        elif not line.strip() or _NON_PARAGRAPH.match(line):
            paragraph = None
        elif paragraph is None:
            paragraph = i
    return found


class SectionIndex(NamedTuple):
    numbers: list[int]
    locations: dict[int, tuple[str, str]]
    headings: dict[int, tuple[int, str, int]]
    lines: Sequence[str]


def section_index(lines: Sequence[str], *, start: int | None = None) -> SectionIndex:
    """Index heading paths and distinguish repeated sibling headings by occurrence."""
    if start is None:
        start = _body_start(lines)
    rows: list[tuple[int, int, str]] = []
    parents: list[tuple[int, int]] = []
    parsed = headings(lines, start=start)
    for index, (level, title, _) in parsed.items():
        while parents and parents[-1][0] >= level:
            parents.pop()
        parent = parents[-1][1] if parents else 0
        rows.append((index + 1, parent, title))
        parents.append((level, index + 1))
    totals = Counter((parent, title) for _, parent, title in rows)
    seen: Counter[tuple[int, str]] = Counter()
    numbers = [0]
    locations = {0: ("", "")}
    for number, parent, title in rows:
        key = (parent, title)
        seen[key] += 1
        ancestors, positions = locations[parent]
        slot = f"{seen[key]}/{totals[key]}"
        locations[number] = ((ancestors + "\n" if ancestors else "") + title,
                             (positions + "." if positions else "") + slot)
        numbers.append(number)
    return SectionIndex(numbers, locations, parsed, lines)


def section_at(index: SectionIndex, number: int) -> tuple[str, str]:
    return index.locations[index.numbers[bisect_right(index.numbers, number) - 1]]


def section_fingerprint(index: SectionIndex, number: int, *, unique: bool = False, project: bool = False) -> str:
    """Bind a quote to its heading; a unique line may follow an isolated heading rename."""
    title, position = section_at(index, number)
    primary = sha256((title + "\0" + position).encode()).hexdigest()
    if not unique or not title:
        return primary
    slot = bisect_right(index.numbers, number) - 1
    selected = index.numbers[slot]
    managed = {"Коротко", "На столе", "Последнее", "История сводки проекта"} if project else set()
    outline = []
    for line in index.numbers[1:]:
        path = index.locations[line][0].split("\n")
        if managed.intersection(path):
            if line == selected:
                return primary
            continue
        # Keep every other heading, its order and nesting. Project summary and event
        # sections can be created or moved by refresh without editing the source.
        label = "\0" if line == selected else path[-1]
        outline.append(str(len(path)) + ":" + label)
    if len(outline) == 1:
        # Without another heading, verify the section body as well as the unique
        # cited line. Generated project history starts at a separate heading.
        level, _, body_start = index.headings[selected - 1]
        end = index.numbers[slot + 1] - 1 if slot + 1 < len(index.numbers) else len(index.lines)
        outline.append(f"single-heading:{level}")
        outline.extend(line for line in index.lines[body_start:end] if line.strip())
    return primary + "." + sha256("\n".join(outline).encode()).hexdigest()


def same_section(saved: str, current: str) -> bool:
    name, _, outline = saved.partition(".")
    current_name, _, current_outline = current.partition(".")
    return name == current_name or bool(outline and outline == current_outline)
