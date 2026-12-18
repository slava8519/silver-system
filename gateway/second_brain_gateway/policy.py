"""Finite argument languages. Never try to recognise arbitrary query text with a denylist."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .external import check_route

Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
Tool = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,55}$")]
FieldName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}$")]
Units = Annotated[int, Field(ge=1, le=10**9)]
Scalar = str | int | bool
Kind = Literal["id", "trace", "sha"]
PATTERNS = {"id": "[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", "trace": "[a-f0-9]{32}", "sha": "[a-f0-9]{40}"}
TIMESTAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z"


def compact(data: Any) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(data: Any) -> str:
    return hashlib.sha256(compact(data).encode()).hexdigest()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Group(Strict):
    concurrency: int = Field(ge=1, le=64)
    perMinute: int = Field(ge=1, le=10000)
    unitsPerMinute: Units


class Window(Strict):
    start: FieldName
    end: FieldName
    seconds: int = Field(ge=1, le=2678400)
    format: Literal["utc", "seconds", "milliseconds"] = "utc"

    def nanoseconds(self, value: Any) -> int:
        if self.format == "utc":
            if isinstance(value, str) and re.fullmatch(TIMESTAMP, value):
                try:
                    seconds, _, fraction = value[:-1].partition(".")
                    stamp = datetime.fromisoformat(seconds + "Z")
                    return int(stamp.timestamp()) * 10**9 + int(fraction.ljust(9, "0"))
                except (ValueError, OverflowError, OSError):
                    pass
        elif type(value) is int:
            scale = 1000 if self.format == "milliseconds" else 1
            if 0 <= value <= 253402300799 * scale:
                return value * (10**9 // scale)
        raise ValueError("window")


class Bound(Strict):
    field: FieldName
    minimum: int = Field(default=1, ge=0, le=10**12)
    maximum: int = Field(ge=1, le=10**12)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.minimum > self.maximum:
            raise ValueError("range")
        return self


class Query(Strict):
    """Only one literal hole, bounded to an opaque identifier. Other input is exact."""
    field: FieldName
    templates: list[Annotated[str, Field(min_length=1, max_length=4096)]] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def placeholders(self) -> Self:
        for pattern in self.templates:
            if "<<" in pattern and (pattern.count("<<") != 1 or not re.search(r"<<(id|trace|sha)>>", pattern)):
                raise ValueError("template")
        return self

    def accepts(self, text: Any) -> bool:
        if type(text) is not str or len(text) > 4200:
            return False
        for template in self.templates:
            match = re.search(r"<<(id|trace|sha)>>", template)
            if not match:
                if text == template:
                    return True
            else:
                start, end = template[:match.start()], template[match.end():]
                if (text.startswith(start) and text.endswith(end)
                        and re.fullmatch(PATTERNS[match[1]], text[len(start):len(text)-len(end)])):
                    return True
        return False


class Lines(Strict):
    start: FieldName
    end: FieldName
    count: int = Field(ge=1, le=10000)


class Rule(Strict):
    target: Tool | None = None
    description: str = Field(min_length=1, max_length=512)
    cost: Units
    timeout: int = Field(default=15, ge=1, le=120)
    cacheSeconds: int = Field(default=0, ge=0, le=300)
    maxBytes: int = Field(default=131072, ge=128, le=2097152)
    values: dict[FieldName, Annotated[list[Scalar], Field(min_length=1, max_length=100)]] = {}
    tokens: dict[FieldName, Kind] = {}
    integers: list[Bound] = []
    optional: list[FieldName] = []
    window: Window | None = None
    rows: Bound | None = None
    lines: Lines | None = None
    query: Query | None = None
    redact: list[FieldName] = []
    noArguments: bool = False

    @model_validator(mode="after")
    def consistent(self) -> Self:
        fields = [*self.values, *self.tokens, *(item.field for item in self.integers)]
        if not set(self.optional) <= set(fields):
            raise ValueError("optional")
        if self.rows:
            if self.rows.maximum > 100000 or self.rows.minimum < 1:
                raise ValueError("rows")
            fields.append(self.rows.field)
        if self.query:
            fields.append(self.query.field)
        for limits in (self.window, self.lines):
            if limits:
                fields.extend((limits.start, limits.end))
        if (len(set(fields)) != len(fields) or self.noArguments != (not fields)
                or (fields and set(fields) == set(self.optional)) or len(fields) > 100):
            raise ValueError("fields")
        return self

    def input_schema(self) -> dict[str, Any]:
        props: dict[str, Any] = {key: {"enum": options} for key, options in self.values.items()}
        for name, kind in self.tokens.items():
            props[name] = {"type": "string", "pattern": "^" + PATTERNS[kind] + "$"}
        for item in [*self.integers, self.rows]:
            if item:
                props[item.field] = {"type": "integer", "minimum": item.minimum, "maximum": item.maximum}
        if self.window:
            for name in (self.window.start, self.window.end):
                props[name] = ({"type": "string", "pattern": "^" + TIMESTAMP + "$"}
                               if self.window.format == "utc" else {"type": "integer"})
                props[name]["description"] = f"{self.window.format}, max interval {self.window.seconds} seconds"
        if self.lines:
            for name in (self.lines.start, self.lines.end):
                props[name] = {"type": "integer", "minimum": 1,
                               "description": f"Inclusive range, at most {self.lines.count} lines"}
        if self.query:
            templates = self.query.templates
            if any("<<" in pattern for pattern in templates):
                hint = "Use an exact template. Substitute only the marked identifier. "
                props[self.query.field] = {"type": "string", "description": hint + compact(templates)}
            else:
                props[self.query.field] = {"type": "string", "enum": templates}
        return {"type": "object", "properties": props, "additionalProperties": False,
                "required": sorted(set(props) - set(self.optional))}

    def check(self, args: dict[str, Any]) -> None:
        schema = self.input_schema()
        if (type(args) is not dict or not set(schema["required"]) <= args.keys() <= schema["properties"].keys()
                or len(compact(args).encode()) > 65536):
            raise ValueError("arguments")
        for key, options in self.values.items():
            if key in args and not any(type(args[key]) is type(item) and args[key] == item for item in options):
                raise ValueError("scope")
        for name, kind in self.tokens.items():
            if name in args and (type(args[name]) is not str or not re.fullmatch(PATTERNS[kind], args[name])):
                raise ValueError("scope")
        for bound in [*self.integers, self.rows]:
            if bound and bound.field in args:
                value = args[bound.field]
                if type(value) is not int or not bound.minimum <= value <= bound.maximum:
                    raise ValueError("rows" if bound is self.rows else "arguments")
        if self.window:
            duration = self.window.nanoseconds(args[self.window.end]) - self.window.nanoseconds(args[self.window.start])
            if not 0 < duration <= self.window.seconds * 10**9:
                raise ValueError("window")
        if self.lines:
            start, end = args[self.lines.start], args[self.lines.end]
            if not (type(start) is type(end) is int and 1 <= start <= end < start + self.lines.count <= 10**10):
                raise ValueError("rows")
        if self.query and not self.query.accepts(args[self.query.field]):
            raise ValueError("query")


class Source(Strict):
    group: Key
    server: dict[str, Any]
    tools: dict[Tool, Rule] = Field(min_length=1, max_length=64)


class Profile(Strict):
    profile: Key
    sessionUnits: Units | None = None
    groups: dict[Key, Group] = Field(min_length=1, max_length=64)
    sources: dict[Key, Source] = Field(min_length=1, max_length=64)
    environments: dict[Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")], list[str]] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_profile(self) -> Self:
        names = set()
        for source, spec in self.sources.items():
            if spec.group not in self.groups:
                raise ValueError("group")
            for tool, rule in spec.tools.items():
                check_route(source, rule.target or tool, set(rule.input_schema()["properties"]))
                name = source + "__" + tool
                if (len(name) > 64 or rule.cost > self.groups[spec.group].unitsPerMinute
                        or (self.sessionUnits is not None and rule.cost > self.sessionUnits)):
                    raise ValueError("tool")
                names.add(name)
        if len(names) > 128:
            raise ValueError("tools")
        for scope in self.environments.values():
            if not scope or not set(scope) <= names or len(set(scope)) != len(scope):
                raise ValueError("scope")
        return self

    def resolve(self, name: str) -> tuple[str, str, Rule]:
        for source, spec in self.sources.items():
            for tool, rule in spec.tools.items():
                if name == source + "__" + tool:
                    return source, tool, rule
        raise ValueError("scope")

    def rule(self, name: str) -> Rule:
        return self.resolve(name)[2]

    def manifest(self, revision: str) -> dict[str, Any]:
        sources = []
        for source, spec in self.sources.items():
            rules = [{"name": name, "cost": rule.cost, "timeout": rule.timeout,
                      "maxWindow": rule.window.seconds if rule.window else 0,
                      "maxRows": rule.rows.maximum if rule.rows else rule.lines.count if rule.lines else 0}
                     for name, rule in spec.tools.items()]
            sources.append({"id": source, "group": spec.group, "tools": rules})
        return {"profile": self.profile, "revision": revision, "sources": sources,
                "groups": [{"id": name, **group.model_dump()} for name, group in self.groups.items()]}
