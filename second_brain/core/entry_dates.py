"""Calendar dates and source footers shared by task and project records."""

from __future__ import annotations

from datetime import date
import re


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
