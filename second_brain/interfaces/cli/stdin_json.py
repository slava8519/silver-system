"""Shared CLI helpers: strict UTF-8 stdin JSON reader, diff-limit parser, and pending-history warnings."""

from __future__ import annotations

from argparse import ArgumentTypeError
from collections.abc import Mapping
import sys
from typing import Any

from ...core import api as core

MAX_STDIN_BYTES = 65536
DEFAULT_FIELDS_HINT = (
    "expected a single UTF-8 JSON object via --stdin without duplicate keys or NaN/Infinity"
)


def diff_limit_arg(value: Any) -> int:
    """Validate an argparse diff-byte page size (1..65536)."""
    size = int(value)
    if not 1 <= size <= MAX_STDIN_BYTES:
        raise ArgumentTypeError("Размер фрагмента diff должен быть от 1 до 65536 байт.")
    return size


def warn_pending_history(result: Mapping[str, Any]) -> None:
    """Print a stderr warning when a vault mutation applied with pending operation-log history."""
    if result.get("status") == "applied_pending_history" or result.get("appliedPendingHistory"):
        op_id = result.get("opId") or (result.get("operation") or {}).get("opId") or ""
        warning = result.get("warning") or "Изменения применены, но локальный журнал операций не подтвердил запись."
        print(f"ПРЕДУПРЕЖДЕНИЕ [applied_pending_history] opId={op_id}: {warning}", file=sys.stderr)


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
    parsed = core.loads_strict_json(text, error_code="invalid_fields")
    if not isinstance(parsed, dict):
        raise ValueError("invalid_fields")
    return parsed
