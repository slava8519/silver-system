"""Reviewed starting bounds. These contain no routes, credentials or grants."""
from __future__ import annotations

VERSION = "bounded-read-v1"
VERSION_V2 = "bounded-read-v2"
SESSION_UNITS = 180

TEXT_V1_RULESET = "text-v1"
TEXT_V1_DEFAULT_CATEGORIES: tuple[str, ...] = (
    "SECRET_BEARER",
    "SECRET_API_KEY",
    "SECRET_PRIVATE_KEY",
    "SECRET_CONN_STR",
    "CREDENTIAL_PASSWORD",
    "CREDENTIAL_COOKIE",
    "PII_EMAIL",
    "PII_PHONE",
    "PII_CARD",
    "PII_NATIONAL_ID",
)
TEXT_V1_ALL_CATEGORIES: tuple[str, ...] = (*TEXT_V1_DEFAULT_CATEGORIES, "PII_IP")
TEXT_V1_CATEGORY_PRIORITY: tuple[str, ...] = (
    "SECRET_PRIVATE_KEY",
    "SECRET_CONN_STR",
    "SECRET_BEARER",
    "SECRET_API_KEY",
    "CREDENTIAL_PASSWORD",
    "CREDENTIAL_COOKIE",
    "PII_EMAIL",
    "PII_PHONE",
    "PII_CARD",
    "PII_NATIONAL_ID",
    "PII_IP",
)
TEXT_V1_DEFAULT_NATIONAL_ID_PROFILES: tuple[str, ...] = ("ru_snils", "ru_inn")
TEXT_V1_ALL_NATIONAL_ID_PROFILES: tuple[str, ...] = ("ru_snils", "ru_inn", "us_ssn")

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
    "records": (2, 15, 128, 2678400, 100, 0, 0),
}


def group_limits(kind: str) -> dict[str, int]:
    concurrency, calls, units = _GROUPS[kind]
    return {"concurrency": concurrency, "perMinute": calls, "unitsPerMinute": units}


def tool_limits(kind: str) -> dict[str, int]:
    cost, timeout, kib, window, rows, step, lines = _TOOLS[kind]
    return {"cost": cost, "timeout": timeout, "maxBytes": kib * 1024, "windowSeconds": window,
            "rows": rows, "stepSeconds": step, "lines": lines}


def defaults(preset: str = VERSION) -> dict[str, object]:
    if preset == VERSION:
        return {
            "preset": VERSION,
            "sessionUnits": SESSION_UNITS,
            "groups": {key: group_limits(key) for key in _GROUPS},
            "tools": {key: tool_limits(key) for key in _TOOLS if key != "records"},
        }
    if preset == VERSION_V2:
        return {
            "preset": VERSION_V2,
            "sessionUnits": SESSION_UNITS,
            "groups": {key: group_limits(key) for key in _GROUPS},
            "tools": {key: tool_limits(key) for key in _TOOLS},
            "redactText": {
                "ruleset": TEXT_V1_RULESET,
                "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
                "customKeyNames": [],
                "nationalIdProfiles": list(TEXT_V1_DEFAULT_NATIONAL_ID_PROFILES),
                "preserveHexIds": True,
                "maxDepth": 32,
                "maxDecodedBytesFactor": 4,
            },
            "supportedKinds": ["metadata", "code", "trace", "metrics", "logs", "records"],
            "supportedQueryModes": ["none", "templates", "builder"],
        }
    raise ValueError("policy")
