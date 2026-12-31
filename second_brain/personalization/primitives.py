"""Shared personalization primitives (strict JSON/UTC, digests, retention, access, aliases)."""

from __future__ import annotations

from datetime import timedelta
import json
import re
from typing import Any, Mapping, Sequence

from ..core.api import (
    CONTROL_CHARS_RE as CONTROL_CHARS_RE,
    HEX64_RE as HEX64_RE,
    STRICT_UTC_RE as STRICT_UTC_RE,
    UUIDV4_LOWER_RE as UUIDV4_LOWER_RE,
    is_hex64 as is_hex64,
    loads_strict_json as loads_strict_json,
    now_utc_strict as now_utc_strict,
    parse_strict_utc as parse_strict_utc,
    sha256_bytes as sha256_bytes,
    sha256_json as sha256_json,
    validate_uuidv4 as validate_uuidv4,
)

RETENTION_DAYS = 30
MAX_RECEIPTS = 10000
AUDIENCE_VALUES: tuple[str, ...] = ("owner", "third_party", "unknown")

UUIDV4_ANY_RE = re.compile(UUIDV4_LOWER_RE.pattern, re.IGNORECASE)
UUIDV4_PATTERN = UUIDV4_LOWER_RE.pattern
HEX64_PATTERN = HEX64_RE.pattern


def need(ok: bool, err: str = "invalid_fields") -> None:
    """Raise ValueError(err) when precondition ok is False."""
    if not ok:
        raise ValueError(err)


def now_utc() -> str:
    """Return current UTC timestamp in strict YYYY-MM-DDTHH:MM:SSZ format."""
    return now_utc_strict()


def validate_hex64(value: Any, *, error_code: str = "invalid_fields") -> str:
    """Validate a 64-character lowercase hexadecimal digest or revision string."""
    if not is_hex64(value):
        raise ValueError(error_code)
    return str(value)


def digest_value(value: Any) -> str:
    """Return SHA-256 hex digest of raw bytes or compact UTF-8 JSON (NaN forbidden)."""
    if isinstance(value, bytes):
        return sha256_bytes(value)
    return sha256_json(value, error_code="invalid_fields")


def parse_json_strict(text: str) -> Any:
    """Parse JSON rejecting duplicate object keys and NaN/Infinity constants."""
    return loads_strict_json(text, error_code="invalid_fields")


def serialize_pretty_json(data: Mapping[str, Any]) -> bytes:
    """Serialize personalization state or control JSON deterministically."""
    return (json.dumps(dict(data), ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def parse_json_bytes(raw: bytes, *, error_code: str = "damaged") -> dict[str, Any]:
    """Parse strict UTF-8 JSON object bytes without BOM, NUL, NaN, or duplicate keys."""
    if raw.startswith(b"\xef\xbb\xbf") or b"\x00" in raw:
        raise ValueError(error_code)
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError(error_code) from exc
    parsed = loads_strict_json(text, error_code=error_code)
    if not isinstance(parsed, dict):
        raise ValueError(error_code)
    return dict(parsed)


def is_fresh_retention(now_str: str, at_str: str, *, days: int = RETENTION_DAYS) -> bool:
    """Return True iff timestamp at_str is within the retention window relative to now_str."""
    now_dt = parse_strict_utc(now_str)
    at_dt = parse_strict_utc(at_str)
    return now_dt - timedelta(days=days) < at_dt <= now_dt


def check_personalization_access(audience: Any, without_personalization: Any) -> bool:
    """Validate audience/withoutPersonalization flags and return True if personalization is allowed."""
    if audience not in AUDIENCE_VALUES or type(without_personalization) is not bool:
        raise ValueError("invalid_fields")
    return audience == "owner" and not without_personalization


def pick_alias_key(
    data: Mapping[str, Any],
    camel: str,
    snake: str,
    default: Any = None,
    *,
    extra_keys: Sequence[str] = (),
    ignore_none: bool = False,
) -> Any:
    """Read an aliased key (camelCase/snake_case/extra) while rejecting conflicting duplicates."""
    present = [
        data[key]
        for key in (camel, snake, *extra_keys)
        if key in data and (not ignore_none or data[key] is not None)
    ]
    if not present:
        return default
    first = present[0]
    for val in present[1:]:
        if type(val) is not type(first) or val != first:
            raise ValueError("invalid_fields")
    return first
