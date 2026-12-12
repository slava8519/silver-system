"""Shared bounds checking for integer MCP arguments."""

from __future__ import annotations

from typing import Any

from .mcp_schemas import int_param


def int_arg(
    args: dict[str, Any],
    key: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    value = int_param(args, key, default, minimum=minimum, maximum=maximum)
    return default if value is None else value


def required_int_arg(
    args: dict[str, Any],
    key: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    value = int_param(args, key, required=True, minimum=minimum, maximum=maximum)
    if value is None:
        raise ValueError(f"Missing required integer parameter '{key}'.")
    return value
