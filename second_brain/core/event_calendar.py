"""Calendar proof for a dated event, separately from deadlines, completion and OKR evidence."""

from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from .calendar_phrases import resolve_calendar_expression

Refs = Sequence[Mapping[str, Any]]
_SHORT = re.compile(r"(?<![\w./-])\d{2}\.\d{2}\.\d{2}(?!\w|[./-]\d)")
_VERSION = re.compile(r"\b(?:v|ver|version|верси[ияю]|build|не|not|last|next|the day before|the day after)\.?\s*[:=]?\s*$", re.I)


def _phrase(text: str, phrase: str) -> bool:
    # Don't accept the DD.MM prefix in DD.MM.YYYY, a software version or part of a word.
    pattern = r"(?<![\w./-])" + re.escape(phrase) + r"(?!\w|[./-]\d)"
    return any(not _VERSION.search(text[:m.start()]) for m in re.finditer(pattern, text, re.I))


def _selected(sources: Refs, number: object, value: Any) -> str:
    if (type(number) is not int or not 0 <= number < len(sources) or not isinstance(value, str)
            or not 1 <= len(value) <= 64 or value != value.strip() or not _phrase(sources[number]["quote"], value)):
        raise ValueError("Выражение даты должно целиком присутствовать в выбранной цитате.")
    return value


def check_expression_line(text: str, quote: str, expression: str) -> None:
    """Check token boundaries even if the caller supplied a deliberately clipped quote."""
    for match in re.finditer(re.escape(quote), text):
        fragment = text[max(0, match.start() - 32):match.end() + 2]
        offset = min(match.start(), 32)
        positions = [pos for pos in re.finditer(re.escape(expression), quote, re.I)]
        for pos in positions:
            left, right = offset + pos.start(), offset + pos.end()
            if (not re.search(r"[\w./-]$", fragment[:left])
                    and not re.match(r"\w|[./-]\d", fragment[right:])
                    and not _VERSION.search(fragment[:left])):
                return
    raise ValueError("Проверьте границы выражения даты в полной строке источника.")


def validate_event_basis(day: str, sources: Refs, basis: Any) -> None:
    """Validate an explicit expression and its optional calendar anchor by citation index."""
    if (not isinstance(basis, dict) or set(basis) - {"expression", "source", "anchor", "anchor_source", "relation"}
            or not sources):
        raise ValueError("Проверьте состав основания даты события.")
    index = basis.get("source", -1)
    expression = _selected(sources, index, basis.get("expression"))
    anchor = None
    if "anchor" in basis or "anchor_source" in basis:
        if expression[0].isdigit() and not re.fullmatch(r"[0-9]{2}\.[0-9]{2}", expression):
            raise ValueError("Для даты с годом укажите только выражение и его источник.")
        a = basis.get("anchor_source", -1)
        anchor = resolve_calendar_expression(_selected(sources, a, basis.get("anchor")))
        if not expression[0].isdigit() and sources[index]["path"] != sources[a]["path"]:
            raise ValueError("Относительную дату и опору нужно цитировать из одного материала.")
    if resolve_calendar_expression(expression, anchor=anchor, relation=basis.get("relation")) != day:
        raise ValueError("Дата события расходится с выражением и календарной опорой.")


def short_date_basis(day: str, sources: Refs) -> dict[str, Any] | None:
    """A single explicit DD.MM.YY can support an ISO date selected during Inbox review."""
    matches = [(index, m.group()) for index, src in enumerate(sources)
               for m in _SHORT.finditer(src["quote"]) if not _VERSION.search(src["quote"][:m.start()])]
    if len(matches) == 1:
        index, expression = matches[0]
        if resolve_calendar_expression(expression) == day:
            return {"expression": expression, "source": index}
    return None


def remap_event_basis(basis: Mapping[str, Any], before: Refs, after: Refs) -> dict[str, Any]:
    """When corroborating an older entry, its citations may have a different order."""
    out = dict(basis)
    for key in ("source", "anchor_source"):
        if key in out:
            source = before[out[key]]
            match = next((i for i, row in enumerate(after) if all(
                row.get(k) == source.get(k) for k in ("ref", "id", "quote"))), None)
            if match is None:
                raise ValueError("Опора даты отсутствует в связанной карточке.")
            out[key] = match
    return out
