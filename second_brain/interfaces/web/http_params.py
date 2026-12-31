"""Shared HTTP query/body parameter validators and response-status helpers for web adapters."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any


def validate_keys(
    data: Mapping[str, Any],
    *,
    required: Collection[str] = (),
    optional: Collection[str] = (),
    allowed: Collection[str] | None = None,
    message: str = "Проверьте поля операции и версию карточки.",
) -> None:
    """Validate that a JSON body or query mapping has all required and only permitted keys."""
    req_set = set(required)
    permitted = (req_set | set(allowed)) if allowed is not None else (req_set | set(optional))
    if not req_set <= data.keys() or data.keys() - permitted:
        raise ValueError(message)


def parse_page_params(
    data: Mapping[str, Any],
    *,
    default_limit: int = 20,
    default_offset: int = 0,
    min_limit: int = 1,
    max_limit: int = 100,
    message: str = "Укажите от 1 до 100 записей и неотрицательное смещение.",
) -> tuple[int, int]:
    """Parse and range-check `(limit, offset)` pagination parameters (`1 <= limit <= 100`, `offset >= 0`)."""
    raw_limit = data.get("limit", default_limit)
    raw_offset = data.get("offset", default_offset)
    if type(raw_limit) is bool or type(raw_offset) is bool:
        raise ValueError(message)
    try:
        limit = int(raw_limit)
        offset = int(raw_offset)
    except (TypeError, ValueError) as exc:
        raise ValueError(message) from exc
    if not min_limit <= limit <= max_limit or offset < 0:
        raise ValueError(message)
    return limit, offset


def parse_int_param(
    params: Mapping[str, Any],
    name: str,
    default: int,
    *,
    message: str = "Числовой параметр запроса должен быть целым числом.",
) -> int:
    """Parse an integer query/body parameter, returning `default` when absent."""
    if name not in params:
        return default
    raw = params[name]
    if type(raw) is bool:
        raise ValueError(message)
    try:
        return int(raw)
    except (TypeError, ValueError) as error:
        raise ValueError(message) from error


def parse_optional_int_param(
    params: Mapping[str, Any],
    name: str,
    *,
    message: str = "Числовой параметр запроса должен быть целым числом.",
) -> int | None:
    """Parse an optional integer query/body parameter, returning None when absent or empty."""
    if name not in params or params[name] in (None, ""):
        return None
    raw = params[name]
    if type(raw) is bool:
        raise ValueError(message)
    try:
        return int(raw)
    except (TypeError, ValueError) as error:
        raise ValueError(message) from error


def parse_flag_param(
    params: Mapping[str, str],
    name: str,
    *,
    message: str = "Логический параметр запроса должен принимать значение 0 или 1.",
) -> bool:
    """Parse a strict `'0'` / `'1'` boolean query flag."""
    raw = params.get(name, "0")
    if raw not in ("0", "1"):
        raise ValueError(message)
    return raw == "1"


def parse_bool_query(params: Mapping[str, Any], name: str) -> bool:
    """Parse a truthy web query parameter (`'1'` or `'true'`)."""
    return params.get(name) in ("1", "true", True)


def parse_bool_field(
    data: Mapping[str, Any],
    name: str,
    default: bool = False,
    *,
    message: str | None = None,
) -> bool:
    """Parse a strict JSON boolean body field."""
    if name not in data:
        return default
    value = data[name]
    if type(value) is not bool:
        raise ValueError(message or f"Параметр {name} должен быть логическим значением.")
    return bool(value)


def parse_optional_str(
    data: Mapping[str, Any],
    name: str,
    *,
    message: str = "Проверьте поля операции и версию карточки.",
) -> str | None:
    """Parse an optional string field from a JSON body."""
    if name not in data or data[name] is None:
        return None
    value = data[name]
    if not isinstance(value, str):
        raise ValueError(message)
    return value


def parse_str_or_empty(data: Mapping[str, Any], name: str) -> str:
    """Return a string field value or empty string when missing/non-string."""
    value = data.get(name)
    return value if isinstance(value, str) else ""


def parse_nonempty_str(value: Any, message: str) -> str:
    """Require a non-empty stripped string value."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(message)
    return value.strip()


def mutation_status(result: Mapping[str, Any], *, default: int = 200) -> int:
    """Return HTTP 202 when a mutation applied with pending operation-log history, else `default`."""
    if result.get("appliedPendingHistory") or result.get("status") == "applied_pending_history":
        return 202
    return default
