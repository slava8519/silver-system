"""Resolve one selected calendar phrase, independently of locale and today's date."""

from __future__ import annotations

from datetime import date, timedelta
import re


RUSSIAN_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня",
                  "июля", "августа", "сентября", "октября", "ноября", "декабря")
_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_NUMERIC = re.compile(r"([0-9]{2})\.([0-9]{2})(?:\.([0-9]{4}|[0-9]{2}))?")
_LONG = re.compile(r"([0-9]{1,2}) (" + "|".join(RUSSIAN_MONTHS) + r") ([0-9]{4})(?: г(?:\.|ода)?)?")
_OFFSETS = {
    "позавчера": -2, "вчера": -1, "сегодня": 0, "завтра": 1, "послезавтра": 2,
    "the day before yesterday": -2, "yesterday": -1, "today": 0, "tomorrow": 1, "the day after tomorrow": 2,
}


def _weekdays() -> dict[str, tuple[int, str | None]]:
    ru = ("понедельник", "вторник", "среду", "четверг", "пятницу", "субботу", "воскресенье")
    en = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    forms: dict[str, tuple[int, str | None]] = {}
    for i, (day, english) in enumerate(zip(ru, en)):
        previous, following = "прошлый", "следующий"
        if day.endswith("у"):
            previous, following = "прошлую", "следующую"
        elif day == "воскресенье":
            previous, following = "прошлое", "следующее"
        forms[("во " if i == 1 else "в ") + day] = (i, None)
        forms[f"в {previous} {day}"] = (i, "before")
        forms[f"в {following} {day}"] = (i, "after")
        forms[english] = forms["on " + english] = (i, None)
        forms["last " + english] = (i, "before")
        forms["next " + english] = (i, "after")
    return forms


_WEEKDAYS = _weekdays()


def _nearby(day: int, month: int, anchor: date, relation: str | None) -> date:
    if relation is None:
        raise ValueError("Уточните положение даты без года относительно опорной даты.")
    year = anchor.year
    if relation == "before" and month > anchor.month:
        year -= 1
    if relation == "after" and month < anchor.month:
        year += 1
    result = date(year, month, day)
    if abs((result - anchor).days) > 31:
        raise ValueError("Для даты без года нужна опора не далее 31 дня.")
    return result


def _relative(phrase: str, anchor: date, relation: str | None) -> date:
    if phrase in _OFFSETS:
        return anchor + timedelta(days=_OFFSETS[phrase])
    if phrase not in _WEEKDAYS or relation not in ("before", "after"):
        raise ValueError("Укажите подтверждённое выражение и направление отсчёта для дня недели.")
    weekday, stated = _WEEKDAYS[phrase]
    if stated and relation != stated:
        raise ValueError("Направление отсчёта противоречит цитате.")
    sign = -1 if relation == "before" else 1
    distance = (sign * (weekday - anchor.weekday())) % 7 or 7
    return anchor + timedelta(days=sign * distance)


def resolve_calendar_expression(
    expression: str, *, anchor: str | None = None, relation: str | None = None,
) -> str:
    """Return an ISO date for one quoted phrase. Two-digit years denote 2000–2099.

    The caller verifies the source and the meaning of the anchor and relation.
    A weekday needs an explicit direction, even when the phrase includes it.
    """
    if not isinstance(expression, str) or not expression.strip() or expression.splitlines() != [expression]:
        raise ValueError("Выберите одно выражение даты в строке источника.")
    if relation not in (None, "on", "before", "after"):
        raise ValueError("Укажите on, before или after для связи с опорной датой.")
    if anchor is not None and (not isinstance(anchor, str) or not _ISO.fullmatch(anchor)):
        raise ValueError("Для опоры требуется дата ГГГГ-ММ-ДД.")
    phrase = " ".join(expression.casefold().split())
    numeric = _NUMERIC.fullmatch(phrase)
    long_form = _LONG.fullmatch(phrase)
    try:
        base = date.fromisoformat(anchor) if anchor is not None else None
        if _ISO.fullmatch(phrase):
            result = date.fromisoformat(phrase)
        elif long_form:
            day, name, year = long_form.groups()
            result = date(int(year), RUSSIAN_MONTHS.index(name) + 1, int(day))
        elif numeric and numeric[3]:
            year = numeric[3]
            result = date(int(year) + (2000 if len(year) == 2 else 0), int(numeric[2]), int(numeric[1]))
        elif base is None:
            raise ValueError("Для сокращённой или относительной даты нужна полная опорная дата.")
        elif numeric:
            result = _nearby(int(numeric[1]), int(numeric[2]), base, relation)
        else:
            result = _relative(phrase, base, relation)
    except OverflowError as error:
        raise ValueError("Дата выходит за пределы календаря.") from error
    if relation is not None:
        if base is None:
            raise ValueError("Для отношения дат укажите опорную дату.")
        actual = "on" if result == base else "before" if result < base else "after"
        if relation != actual:
            raise ValueError("Дата противоречит указанному отношению к опорной дате.")
    return result.isoformat()
