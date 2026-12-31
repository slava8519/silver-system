"""Pure Layer-0 primitives for digests, strict JSON/UTC, UUIDs, and request IDs.

Layer 0 module: pure Python stdlib with zero internal second_brain imports.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any
import uuid


HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
UUIDV4_LOWER_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
STRICT_UTC_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")


def is_hex64(value: object) -> bool:
    """Return True iff value is a 64-character lowercase hexadecimal string."""
    return isinstance(value, str) and HEX64_RE.fullmatch(value) is not None


def validate_uuidv4(value: Any, *, error_code: str = "invalid_fields") -> str:
    """Validate a canonical lowercase UUIDv4 string."""
    if not isinstance(value, str) or UUIDV4_LOWER_RE.fullmatch(value) is None:
        raise ValueError(error_code)
    try:
        parsed = uuid.UUID(value, version=4)
    except ValueError as exc:
        raise ValueError(error_code) from exc
    if str(parsed) != value:
        raise ValueError(error_code)
    return value


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def compact_json(
    value: Any,
    *,
    sort_keys: bool = True,
    allow_nan: bool = False,
    ensure_ascii: bool = False,
) -> str:
    """Serialize value to compact UTF-8 JSON string without extra whitespace."""
    return json.dumps(
        value,
        ensure_ascii=ensure_ascii,
        sort_keys=sort_keys,
        allow_nan=allow_nan,
        separators=(",", ":"),
    )


def sha256_json(
    value: Any,
    *,
    error_code: str | None = None,
    ensure_ascii: bool = False,
) -> str:
    """Return lowercase SHA-256 digest of compact canonical UTF-8 JSON (NaN forbidden)."""
    try:
        encoded = compact_json(
            value, sort_keys=True, allow_nan=False, ensure_ascii=ensure_ascii,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        if error_code is not None:
            raise ValueError(error_code) from exc
        raise
    return hashlib.sha256(encoded).hexdigest()


def now_utc_strict(now: datetime | None = None) -> str:
    """Return UTC timestamp in strict YYYY-MM-DDTHH:MM:SSZ format."""
    dt = now if now is not None else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_strict_utc(value: Any, *, error_code: str = "invalid_fields") -> datetime:
    """Parse strict UTC timestamp YYYY-MM-DDTHH:MM:SSZ without fractional seconds."""
    if not isinstance(value, str) or STRICT_UTC_RE.fullmatch(value) is None:
        raise ValueError(error_code)
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(error_code) from exc


def loads_strict_json(text: str, *, error_code: str = "invalid_fields") -> Any:
    """Parse JSON rejecting duplicate object keys and NaN/Infinity constants."""
    def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, val in pairs:
            if key in out:
                raise ValueError(error_code)
            out[key] = val
        return out

    def _reject_non_finite(_token: str) -> Any:
        raise ValueError(error_code)

    try:
        return json.loads(
            text,
            object_pairs_hook=_no_duplicate_pairs,
            parse_constant=_reject_non_finite,
        )
    except ValueError as exc:
        raise ValueError(error_code) from exc


def is_single_line(
    value: Any,
    *,
    allow_empty: bool = False,
    max_len: int | None = None,
) -> bool:
    """Return True iff value is a single-line string without control characters."""
    if not isinstance(value, str):
        return False
    if not allow_empty and not value.strip():
        return False
    if max_len is not None and len(value) > max_len:
        return False
    if CONTROL_CHARS_RE.search(value) is not None:
        return False
    return value.splitlines() == ([value] if value else [])


def validate_request_id(
    request_id: object,
    *,
    required: bool = False,
    max_len: int = 128,
    message: str = "Некорректный идентификатор запроса request_id.",
) -> str | None:
    """Validate an optional or required single-line idempotency request_id."""
    if request_id is None:
        if required:
            raise ValueError(message)
        return None
    if (
        not isinstance(request_id, str)
        or not request_id.strip()
        or len(request_id) > max_len
        or request_id.splitlines() != [request_id]
        or "\0" in request_id
    ):
        raise ValueError(message)
    return request_id


def derive_request_uuid(namespace: str, request_id: str) -> str:
    """Derive a deterministic UUIDv5 under uuid.NAMESPACE_URL for a second-brain namespace."""
    clean_ns = namespace.strip("/")
    prefix = clean_ns if clean_ns.startswith("second-brain/") else f"second-brain/{clean_ns}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{prefix}/{request_id}"))
