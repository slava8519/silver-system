"""Read-only parser for project summary and event sections in Markdown cards."""

from hashlib import sha256
import json

from . import storage
from .markdown_sections import prose_lines
from .plan_core import validate_due


_HEADINGS = {"brief": "## Коротко", "event": "## Последнее"}
_ENTRY = "<!-- brain-project-entry: "
_LINKS = "<!-- brain-project-links -->"
_END = "<!-- /brain-project-entry -->"
_SECTION_END = "<!-- /brain-project-section -->"
_HISTORY = "<!-- brain-project-brief-change: "
_HISTORY_TITLE = "## История сводки проекта"


def _digest(text):
    return sha256(text.encode()).hexdigest()


def _row(text, field, line, end, **fields):
    return {"field": field, "text": text, "line": line, "end": end,
            "author": "manual", "manual": True, "date": None,
            "sources": [], "updated": None, **fields}


def _sections(lines):
    """Headings in examples and ambiguous legacy headings are ordinary Markdown."""
    headings = {title: field for field, title in _HEADINGS.items()}
    sections = {}
    visible = dict(prose_lines(lines, keep_markers=(_ENTRY, _LINKS, _END, _SECTION_END, _HISTORY)))
    code = set(range(len(lines))).difference(visible)
    for i, line in visible.items():
        if line in headings:
            field = headings[line]
            sections[field] = None if field in sections else i
    return sections, code, visible


def _entry(lines, begin, field, base, code):
    line = lines[begin]
    meta = json.loads(line[len(_ENTRY):-4])
    refs = lines.index(_LINKS, begin + 1)
    close = lines.index(_END, refs + 1)
    if (not line.endswith(" -->") or meta["author"] not in ("ai", "manual")
            or not isinstance(meta["sources"], list) or len(meta["sources"]) > 8
            or close in code or any(n in code or lines[n].startswith((_ENTRY, _END, _SECTION_END, "## ", "# "))
                                    for n in range(begin+1, close))):
        raise ValueError
    for source in meta["sources"]:
        if (not isinstance(source, dict) or type(source["line"]) is not int or source["line"] < 1
                or not all(isinstance(source[key], str) for key in ("quote", "path", "id", "ref"))):
            raise ValueError
    text = "\n".join(lines[begin+1:refs]).strip()
    footer = "\n".join(lines[refs+1:close])
    modified = meta["digest"] != _digest(text + "\0" + footer)
    attribution = {}
    if not modified:
        attribution = {"author": meta["author"], "manual": meta["author"] == "manual",
                       "updated": meta["updated"], "sources": meta["sources"]}
        if meta.get("acceptedByOwner") is True:
            attribution.update(manual=True, acceptedByOwner=True)
    date = None if modified and footer != meta.get("footer") else validate_due(meta.get("date"))
    row = _row(text, field, base+begin+1, base+max(begin+1, refs-1), date=date, **attribution)
    return row, refs, close


def _layout(record, *, strict=False, warnings=None):
    """Ranges are zero-based; public citation coordinates are absolute, one-based."""
    lines = record["body"].splitlines()
    base = record["body_start"]
    headings = {title: field for field, title in _HEADINGS.items()}
    sections, code, visible = _sections(lines)
    entries, hidden = [], set()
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
        elif line.startswith(_HISTORY) or line == _HISTORY_TITLE:
            hidden.add(base + i)
            field = None
        elif line == _SECTION_END:
            hidden.add(base + i)
            field = None
        elif line.startswith(("# ", "## ")):
            field = None
        elif (not field and line.startswith(_ENTRY)) or line == _END:
            hidden.add(base + i)
        elif line == _LINKS:
            # The owner may have renamed the enclosing section. Its ordinary
            # prose is still visible; service metadata and link footers are not.
            hidden.add(base + i)
            if i+2 < len(lines) and lines[i+2] == _END:
                i += 1
                hidden.add(base + i)
        elif field and line.startswith(_ENTRY):
            begin = i
            try:
                entry, refs, close = _entry(lines, begin, field, base, code)
            except (IndexError, KeyError, TypeError, ValueError) as error:
                message = f"Проверьте разметку истории проекта в строке {base+begin}."
                if strict:
                    raise storage.ConflictError(message) from error
                if warnings is not None and len(warnings) < 5:
                    warnings.append(message)
                # Leave an unverified block out of search and continue with the
                # next independent entry or heading. Keep its original bytes.
                i += 1
                while i < len(lines) and not lines[i].startswith((_ENTRY, _SECTION_END, "# ", "## ")):
                    i += 1
                    if lines[i-1] == _END:
                        break
                hidden.update(range(base + begin, base + i))
                continue
            entries.append((entry, begin, close+1))
            hidden.add(base + begin)
            hidden.update(range(base+refs, base+close+1))
            i = close
        elif field and line.strip():
            begin = i
            while i + 1 < len(lines) and i+1 not in code and lines[i+1].strip() and not lines[i+1].startswith(
                    ("# ", "## ", "<!-- brain-project", _END, _SECTION_END)):
                i += 1
            text = "\n".join(visible[n] for n in range(begin, i+1)).strip()
            entries.append((_row(text, field, base+begin, base+i), begin, i+1))
        i += 1
    return sections, entries, hidden


def projection(record):
    _, entries, hidden = _layout(record)
    return [row for row, _, _ in entries if row["text"]], hidden
