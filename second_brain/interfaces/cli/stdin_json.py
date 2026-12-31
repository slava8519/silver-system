"""Strict UTF-8 stdin JSON object reader shared across CLI subcommands."""

from __future__ import annotations

import json
import sys
from typing import Any

MAX_STDIN_BYTES = 65536


def _no_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("invalid_fields")
        out[key] = value
    return out


def _reject_non_finite(_token: str) -> Any:
    raise ValueError("invalid_fields")


def read_stdin_json_object(*, max_bytes: int = MAX_STDIN_BYTES) -> dict[str, Any]:
    """Read and parse a single strict UTF-8 JSON object from stdin without duplicate keys or NaN/Infinity."""
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is not None:
        raw = buffer.read(max_bytes + 1)
        if not isinstance(raw, (bytes, bytearray)):
            raise ValueError("invalid_fields")
        raw_bytes = bytes(raw)
    else:
        raw_text = sys.stdin.read(max_bytes + 1)
        if not isinstance(raw_text, str):
            raise ValueError("invalid_fields")
        raw_bytes = raw_text.encode("utf-8")
    if len(raw_bytes) > max_bytes:
        raise ValueError("payload_too_large")
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ValueError("invalid_fields") from None
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_no_duplicate_pairs,
            parse_constant=_reject_non_finite,
        )
    except ValueError:
        raise ValueError("invalid_fields") from None
    if not isinstance(parsed, dict):
        raise ValueError("invalid_fields")
    return parsed
