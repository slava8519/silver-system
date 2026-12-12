"""Strict, public projection of a private gateway configuration. No endpoints or credentials."""

from __future__ import annotations

import re
from typing import Any

IDENTIFIER = re.compile(r"[a-z][a-z0-9-]{0,31}")
TOOL_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,55}")
DIGEST = re.compile(r"[0-9a-f]{64}")
_ERROR = "invalid_manifest"


def _keys(row: object, fields: set[str]) -> None:
    if type(row) is not dict or set(row) != fields:
        raise ValueError(_ERROR)


def _records(rows: Any, key: str, pattern: re.Pattern[str]) -> list[dict[str, Any]]:
    if type(rows) is not list or not rows:
        raise ValueError(_ERROR)
    seen: set[str] = set()
    for row in rows:
        if type(row) is not dict or type(row.get(key)) is not str:
            raise ValueError(_ERROR)
        if not pattern.fullmatch(row[key]) or row[key] in seen:
            raise ValueError(_ERROR)
        seen.add(row[key])
    return rows


def _integer(value: object, maximum: int, minimum: int = 1) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(_ERROR)


def validate(manifest: dict[str, Any]) -> None:
    """Fail closed on unknown fields, including accidental full configuration payloads."""
    _keys(manifest, {"profile", "revision", "groups", "sources"})
    if type(manifest["profile"]) is not str or not IDENTIFIER.fullmatch(manifest["profile"]):
        raise ValueError(_ERROR)
    if type(manifest["revision"]) is not str or not DIGEST.fullmatch(manifest["revision"]):
        raise ValueError(_ERROR)
    groups = set()
    for group in _records(manifest["groups"], "id", IDENTIFIER):
        _keys(group, {"id", "concurrency", "perMinute", "unitsPerMinute"})
        _integer(group["concurrency"], 64)
        _integer(group["perMinute"], 10000)
        _integer(group["unitsPerMinute"], 10**9)
        groups.add(group["id"])
    for source in _records(manifest["sources"], "id", IDENTIFIER):
        _keys(source, {"id", "group", "tools"})
        if type(source["group"]) is not str or source["group"] not in groups:
            raise ValueError(_ERROR)
        for tool in _records(source["tools"], "name", TOOL_NAME):
            _keys(tool, {"name", "cost", "timeout", "maxWindow", "maxRows"})
            if len(source["id"]) + len(tool["name"]) + 2 > 64:
                raise ValueError(_ERROR)
            _integer(tool["cost"], 10**9)
            _integer(tool["timeout"], 120)
            _integer(tool["maxWindow"], 2678400, 0)
            _integer(tool["maxRows"], 100000, 0)
