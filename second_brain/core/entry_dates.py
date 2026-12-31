"""Calendar dates and source footers shared by task and project records."""

from __future__ import annotations

from datetime import date
import re


QUARTER_PERIOD_RE = re.compile(r"(?!0000)(\d{4})-Q([1-4])")
YEAR_MONTH_RE = re.compile(r"(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])")


def parse_quarter_period(value: object) -> tuple[int, int] | None:
    """Parse a YYYY-Q[1-4] period string into (year, quarter), or return None."""
    if not isinstance(value, str):
        return None
    match = QUARTER_PERIOD_RE.fullmatch(value.strip())
    if match is None:
        return None
    return int(match[1]), int(match[2])


def quarter_of_date(day: str | date) -> str:
    """Return the canonical YYYY-Q[1-4] quarter label for an ISO date or date object."""
    parsed = date.fromisoformat(day) if isinstance(day, str) else day
    return f"{parsed.year:04d}-Q{1 + (parsed.month - 1) // 3}"


def quarter_months_for(year: int, quarter: int) -> list[str]:
    """Return the 3 canonical YYYY-MM month strings belonging to (year, quarter)."""
    if type(year) is not int or not (1 <= year <= 9999) or type(quarter) is not int or not (1 <= quarter <= 4):
        raise ValueError("Укажите корректный год (1..9999) и квартал (1..4).")
    start = (quarter - 1) * 3 + 1
    return [f"{year:04d}-{month:02d}" for month in range(start, start + 3)]


def validate_due(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Срок задачи задаётся датой ГГГГ-ММ-ДД.")
    try:
        date.fromisoformat(value)
    except ValueError as error:
        raise ValueError("Укажите существующую календарную дату.") from error
    return value


_FOOTER_LINK = r"\[(?:\\.|[^\]\\])*\]\([^)]+\)"
_FOOTER_RE = re.compile(
    rf"^(?:\d{{4}}-\d{{2}}-\d{{2}}|(?:\d{{4}}-\d{{2}}-\d{{2}}\s*·\s*)?{_FOOTER_LINK}(?:\s*·\s*{_FOOTER_LINK})*)$"
)


def is_footer_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or not _FOOTER_RE.fullmatch(stripped):
        return False
    if len(stripped) == 10 and stripped[4] == "-" and stripped[7] == "-":
        try:
            return validate_due(stripped) is not None
        except ValueError:
            return False
    return True


def footer_date(footer: str | None) -> str | None:
    if not footer:
        return None
    stripped = footer.strip()
    if len(stripped) >= 10 and stripped[4] == "-" and stripped[7] == "-":
        candidate = stripped[:10]
        if len(stripped) == 10 or stripped[10:].lstrip().startswith("·"):
            try:
                return validate_due(candidate)
            except ValueError:
                return None
    return None
