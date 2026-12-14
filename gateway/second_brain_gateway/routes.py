"""Explicit, non-overlapping local and external names in one reviewed catalog."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from second_brain.core import api as core

from .effects import reviewed_catalog
from .installation import builds
from .policy import Profile, Rule

Json = dict[str, Any]


@dataclass(frozen=True)
class Route:
    public: str
    source: str
    tool: str
    target: str
    mode: str
    access: Literal["daily", "context", "external"]
    definition: Json
    rule: Rule | None = None


def external_routes(profile: Profile, scope: str, mode: str) -> list[Route]:
    if scope not in profile.environments:
        raise ValueError("scope")
    result = []
    for name in profile.environments[scope]:
        source, tool, rule = profile.resolve(name)
        entry = {"name": name, "description": rule.description, "inputSchema": rule.input_schema()}
        result.append(Route(name, source, tool, rule.target or tool, mode, "external", entry, rule))
    return result


def _context(pair: list[str]) -> Json:
    if (type(pair) is not list or len(pair) != 2 or not all(isinstance(item, str) for item in pair)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", pair[0])
            or not re.fullmatch(core.SOURCE_KEY_PATTERN, pair[1])):
        raise ValueError("scope")
    properties = {"id": {"type": "string", "enum": [pair[0]]},
                  "source_key": {"type": "string", "enum": [pair[1]]},
                  "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                  "offset": {"type": "integer", "minimum": 0, "maximum": 10000}}
    return {"name": "record_get", "description": "Read only the approved environment source context.",
            "inputSchema": {"type": "object", "properties": properties, "required": ["id", "source_key"],
                            "additionalProperties": False}, "annotations": {"readOnlyHint": True}}


def _enforce_local_scope(routes: list[Route], pair: list[str], catalog: Json, tools: list[Route]) -> None:
    """A pinned legacy adapter must not reintroduce a broader Second Brain grant."""
    protected = {route.target: route.definition for route in tools}
    for route in routes:
        # A pinned adapter may predate the current schema. A change to its
        # argument shape must never open the preference store to investigation.
        if route.target in ("personalization_read", "personalization_manage"):
            raise ValueError("scope")
        if route.target not in protected:
            continue
        entry = catalog[route.public]
        if entry.get("inputSchema") != protected[route.target]["inputSchema"]:
            continue
        rule = route.rule
        if (route.target != "record_get" or rule is None or rule.optional
                or rule.values != {"id": [pair[0]], "source_key": [pair[1]]}
                or set(rule.input_schema()["properties"]) != {"id", "source_key"}):
            raise ValueError("scope")


def local_routes(local: Json, external: Profile | None, catalog: Json) -> dict[str, list[Route]]:
    if (type(local) is not dict or set(local) != {"build", "binding", "lang", "webPort", "pair", "scope"}
            or local["lang"] not in (None, "en", "ru") or type(local["webPort"]) is not int
            or not 0 <= local["webPort"] <= 65535 or not isinstance(local["binding"], str)
            or not re.fullmatch("[0-9a-f]{64}", local["binding"])):
        raise ValueError("bundle")
    if local["build"] != builds():
        raise ValueError("build_mismatch")
    daily = [Route(t["name"], "@local", t["name"], t["name"], "daily", "daily", t)
             for t in reviewed_catalog()]
    routes = {"daily": daily}
    if local["pair"] is not None:
        ctx = _context(local["pair"])
        routes["investigation"] = [Route("record_get", "@local", "record_get", "record_get",
                                         "investigation", "context", ctx)]
    if external is not None:
        # External credentials are deliberately absent from the write-capable session.
        if not isinstance(local["scope"], str) or "investigation" not in routes:
            raise ValueError("scope")
        additions = external_routes(external, local["scope"], "investigation")
        _enforce_local_scope(additions, local["pair"], catalog, daily)
        routes["investigation"].extend(additions)
    elif local["scope"] is not None:
        raise ValueError("scope")
    return routes
