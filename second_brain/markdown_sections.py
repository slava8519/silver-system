"""Keep fenced Markdown examples outside the sections managed by card editors."""

import re


FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)")


def fenced_lines(lines, *, comments=False):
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


# A quoted or escaped Markdown example of an HTML delimiter is still visible text.
_INLINE_OR_COMMENT = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|\\[\\<`]|(?P<opener><!--)")


def prose_lines(lines, *, keep_markers=()):
    """Yield visible prose with source line indices, omitting comments and fenced examples."""
    fence = ""
    comment = False
    for index, line in enumerate(lines):
        if not comment:
            match = FENCE.match(line)
            if fence:
                if match and match[1].startswith(fence) and not match[2].strip():
                    fence = ""
                continue
            if match and (match[1][0] != "`" or "`" not in match[2]):
                fence = match[1]
                continue
        if not comment and line.startswith(keep_markers):
            yield index, line
            continue
        visible = []
        rest = line
        while rest:
            if comment:
                _, stop, rest = rest.partition("-->")
                comment = not stop
            else:
                opener = next((m for m in _INLINE_OR_COMMENT.finditer(rest) if m["opener"]), None) if "<!--" in rest else None
                if opener is None:
                    visible.append(rest)
                    break
                visible.append(rest[:opener.start()])
                rest = rest[opener.end():]
                comment = True
        if visible or (not line and not comment):
            text = "".join(visible)
            if text.strip() or not line.strip():
                yield index, text


_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_NON_PARAGRAPH = re.compile(r"^(?: {4}| {0,3}(?:\t|>|[-+*]\s|\d+[.)]\s|<|\[[^\]]+\]:))")
_COMMENT = re.compile(r"^ {0,3}<!--")
_LIST_ITEM = re.compile(r"^\s*(?:[-+*]|\d+[.)])\s")
_TABLE_TOKEN = re.compile(r"\\.|\[\[[^\]]*\]\]|(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`)|\|")


def _table_starts(header, separator):
    if "|" not in header or "|" not in separator or "-" not in separator:
        return False
    columns = separator.strip().strip("|").split("|")
    if not all(re.fullmatch(r"\s*:?-+:?\s*", cell) for cell in columns):
        return False
    content = re.sub(r"^\||(?<!\\)\|$", "", header.strip())
    width = 1 + sum(token[0] == "|" for token in _TABLE_TOKEN.finditer(content))
    return width == len(columns)


def headings(lines, *, start=0):
    """Map an ATX/Setext heading's first line to (level, title, first body line).

    Coordinates are zero-based. Setext underlining can close a multi-line
    paragraph; its whole title belongs to the following section.
    """
    plain = [text.rstrip("\r\n") for text in lines]
    fenced, _ = fenced_lines(plain, comments=True)
    found = {}
    paragraph = None
    in_table = in_list = False
    for i in range(start, len(plain)):
        line = plain[i]
        if i in fenced:
            paragraph = None
            in_table = in_list = False
            continue
        in_table = (in_table and "|" in line) or (i + 1 < len(plain) and _table_starts(line, plain[i+1]))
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
                title = " ".join(part.strip() for part in plain[paragraph:i])
                found[paragraph] = (1 if underline[1].startswith("=") else 2, title, i+1)
            paragraph = None
        elif not line.strip() or _NON_PARAGRAPH.match(line):
            paragraph = None
        elif paragraph is None:
            paragraph = i
    return found
