"""Reviewed starting bounds. These contain no routes, credentials or grants."""
from __future__ import annotations

VERSION = "bounded-read-v1"
SESSION_UNITS = 180
_GROUPS = {
    # simultaneous calls, requests in a sliding minute, weight in a sliding minute
    "observability": (2, 30, 90),
    "code": (1, 20, 20),
    "local": (2, 60, 60),
    "other": (1, 10, 10),
}
_TOOLS = {
    # weight, timeout (s), response (KiB), time range (s), rows, minimum step (s), lines
    "metrics": (3, 15, 128, 1800, 0, 5, 0),
    "logs": (5, 15, 128, 300, 25, 0, 0),
    "trace": (2, 15, 256, 1800, 0, 0, 0),
    "code": (1, 15, 128, 0, 0, 0, 60),
    "metadata": (1, 15, 64, 0, 0, 0, 0),
}


def group_limits(kind: str) -> dict[str, int]:
    concurrency, calls, units = _GROUPS[kind]
    return {"concurrency": concurrency, "perMinute": calls, "unitsPerMinute": units}


def tool_limits(kind: str) -> dict[str, int]:
    cost, timeout, kib, window, rows, step, lines = _TOOLS[kind]
    return {"cost": cost, "timeout": timeout, "maxBytes": kib * 1024, "windowSeconds": window,
            "rows": rows, "stepSeconds": step, "lines": lines}


def defaults() -> dict[str, object]:
    return {"preset": VERSION, "sessionUnits": SESSION_UNITS,
            "groups": {key: group_limits(key) for key in _GROUPS},
            "tools": {key: tool_limits(key) for key in _TOOLS}}
