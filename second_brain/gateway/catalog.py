"""Strict, public projection of a private gateway configuration. No endpoints or credentials."""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import Any, Mapping

from .client_contract import DIGEST_RE

IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,55}$")
IDENTIFIER = IDENTIFIER_RE
TOOL_NAME = TOOL_NAME_RE
DIGEST = DIGEST_RE

MAX_CONCURRENCY = 64
MAX_PER_MINUTE = 10000
MAX_UNITS = 10**9
MAX_UNITS_PER_MINUTE = MAX_UNITS
MAX_COST = MAX_UNITS
MAX_TIMEOUT_SECONDS = 120
MAX_WINDOW_SECONDS = 2678400
MAX_ROWS = 100000
MAX_QUALIFIED_TOOL_NAME_LEN = 64

POLICY_LIMITS: Mapping[str, int] = MappingProxyType({
    "concurrency": MAX_CONCURRENCY,
    "perMinute": MAX_PER_MINUTE,
    "unitsPerMinute": MAX_UNITS_PER_MINUTE,
    "cost": MAX_COST,
    "timeout": MAX_TIMEOUT_SECONDS,
    "maxWindow": MAX_WINDOW_SECONDS,
    "maxRows": MAX_ROWS,
    "maxQualifiedToolNameLen": MAX_QUALIFIED_TOOL_NAME_LEN,
})

_ERROR = "invalid_manifest"
_V1_LOCAL_TOOLS = frozenset({
    "vault_overview", "vault_search", "read_lines", "record_get", "record_write", "record_lifecycle",
    "inbox_read", "inbox_manage", "people_read", "people_manage", "project_updates", "plan_read",
    "plan_gantt", "task_manage", "okr_read", "okr_manage", "report_read", "report_manage",
    "vault_inspect", "vault_check", "open_web",
})
_V2_LOCAL_TOOLS = _V1_LOCAL_TOOLS | {"personalization_read", "personalization_manage"}
_PREVIOUS_LOCAL_TOOL_SETS: tuple[frozenset[str], ...] = (_V1_LOCAL_TOOLS, _V2_LOCAL_TOOLS)
LOCAL_TOOLS = _V2_LOCAL_TOOLS | {"context_bundle", "ops_undo", "draft_manage"}


def _keys(row: object, fields: set[str]) -> None:
    if type(row) is not dict or set(row) != fields:
        raise ValueError(_ERROR)


def _records(rows: Any, key: str, pattern: re.Pattern[str], *, optional: bool = False) -> list[dict[str, Any]]:
    if type(rows) is not list or (not optional and not rows):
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


def validate(manifest: dict[str, Any], *, stored: bool = False) -> None:
    """Fail closed on unknown fields, including accidental full configuration payloads."""
    fields = {"profile", "revision", "groups", "sources"}
    local = type(manifest) is dict and "version" in manifest
    _keys(manifest, fields | {"version", "local"} if local else fields)
    if local:
        if type(manifest["version"]) is not int or manifest["version"] != 2:
            raise ValueError(_ERROR)
        _keys(manifest["local"], {"tools", "modes"})
        names = manifest["local"]["tools"]
        if type(names) is not list or not all(type(name) is str for name in names):
            raise ValueError(_ERROR)
        # A previous installation must still be inspectable during prepare.
        # Publication and transport admission both require the current catalog.
        tools = frozenset(names)
        if len(names) != len(tools) or not (
            tools == LOCAL_TOOLS or (stored and tools in _PREVIOUS_LOCAL_TOOL_SETS)
        ):
            raise ValueError(_ERROR)
        if manifest["local"]["modes"] not in (["daily"], ["daily", "investigation"]):
            raise ValueError(_ERROR)
    if type(manifest["profile"]) is not str or not IDENTIFIER.fullmatch(manifest["profile"]):
        raise ValueError(_ERROR)
    if type(manifest["revision"]) is not str or not DIGEST.fullmatch(manifest["revision"]):
        raise ValueError(_ERROR)
    groups = set()
    for group in _records(manifest["groups"], "id", IDENTIFIER, optional=local):
        _keys(group, {"id", "concurrency", "perMinute", "unitsPerMinute"})
        _integer(group["concurrency"], MAX_CONCURRENCY)
        _integer(group["perMinute"], MAX_PER_MINUTE)
        _integer(group["unitsPerMinute"], MAX_UNITS_PER_MINUTE)
        groups.add(group["id"])
    for source in _records(manifest["sources"], "id", IDENTIFIER, optional=local):
        _keys(source, {"id", "group", "tools"})
        if type(source["group"]) is not str or source["group"] not in groups:
            raise ValueError(_ERROR)
        for tool in _records(source["tools"], "name", TOOL_NAME):
            _keys(tool, {"name", "cost", "timeout", "maxWindow", "maxRows"})
            if len(source["id"]) + len(tool["name"]) + 2 > MAX_QUALIFIED_TOOL_NAME_LEN:
                raise ValueError(_ERROR)
            _integer(tool["cost"], MAX_COST)
            _integer(tool["timeout"], MAX_TIMEOUT_SECONDS)
            _integer(tool["maxWindow"], MAX_WINDOW_SECONDS, 0)
            _integer(tool["maxRows"], MAX_ROWS, 0)
