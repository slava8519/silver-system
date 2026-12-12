"""Expand explicitly scoped bindings into a regular, reviewable Gateway policy offline."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from . import wire
from .defaults import SESSION_UNITS, VERSION, group_limits, tool_limits
from .policy import FieldName, Key, Profile, Query, Scalar, Strict, Tool

Json = dict[str, Any]


class Span(Strict):
    start: FieldName
    end: FieldName


class Interval(Span):
    format: Literal["utc", "seconds", "milliseconds"] = "utc"


class Binding(Strict):
    description: str
    target: Tool | None = None
    values: dict[FieldName, list[Scalar]] = Field(min_length=1)
    redact: list[FieldName] = []


class Metadata(Binding):
    kind: Literal["metadata"]


class Metrics(Binding):
    kind: Literal["metrics"]
    query: Query
    window: Interval
    stepField: FieldName
    stepSeconds: int = Field(ge=tool_limits("metrics")["stepSeconds"], le=1800)


class Logs(Binding):
    kind: Literal["logs"]
    query: Query
    window: Interval
    rowsField: FieldName


class Trace(Binding):
    kind: Literal["trace"]
    window: Interval
    traceField: FieldName


class Code(Binding):
    kind: Literal["code"]
    lines: Span
    shaField: FieldName


Operation = Annotated[Metadata | Metrics | Logs | Trace | Code, Field(discriminator="kind")]


class Route(Strict):
    group: Key
    server: Json
    tools: dict[Tool, Operation] = Field(min_length=1, max_length=64)


class Spec(Strict):
    preset: Literal["bounded-read-v1"]
    profile: Key
    groups: dict[Key, Literal["observability", "code", "local", "other"]] = Field(min_length=1, max_length=64)
    sources: dict[Key, Route] = Field(min_length=1, max_length=64)
    environments: dict[str, list[str]]


def expand(binding: Operation) -> Json:
    if any(isinstance(v, str) and v.strip() in {"", "*", ".*"} for values in binding.values.values() for v in values):
        raise ValueError("scope")
    limits = tool_limits(binding.kind)
    rule = binding.model_dump(include=set(Binding.model_fields), exclude_unset=True, exclude_none=True)
    rule.update({key: limits[key] for key in ("cost", "timeout", "maxBytes")})
    if isinstance(binding, (Metrics, Logs, Trace)):
        rule["window"] = dict(binding.window.model_dump(), seconds=limits["windowSeconds"])
    if isinstance(binding, (Metrics, Logs)):
        rule["query"] = binding.query.model_dump()
    if isinstance(binding, Metrics):
        if binding.stepField in binding.values:
            raise ValueError("duplicate_key")
        rule["values"][binding.stepField] = [binding.stepSeconds]
    elif isinstance(binding, Logs):
        rule["rows"] = {"field": binding.rowsField, "maximum": limits["rows"]}
    elif isinstance(binding, Trace):
        rule["tokens"] = {binding.traceField: "trace"}
    elif isinstance(binding, Code):
        rule["tokens"] = {binding.shaField: "sha"}
        rule["lines"] = dict(binding.lines.model_dump(), count=limits["lines"])
    return rule


def draft(data: Json) -> Json:
    """No discovery or file writes. Reuse normal schema and transport checks on the result."""
    spec = Spec.model_validate(data)
    if spec.preset != VERSION:
        raise ValueError("policy")
    sources: dict[str, Json] = {}
    for name, route in spec.sources.items():
        wire.validate_server(route.server)
        for binding in route.tools.values():
            if binding.kind == "metadata":
                continue
            group = "code" if binding.kind == "code" else "observability"
            if spec.groups.get(route.group) not in {group, "other"}:
                raise ValueError("scope")
        sources[name] = dict(group=route.group, server=route.server,
                             tools={key: expand(binding) for key, binding in route.tools.items()})
    config = dict(profile=spec.profile, sessionUnits=SESSION_UNITS, sources=sources,
                  groups={key: group_limits(kind) for key, kind in spec.groups.items()},
                  environments=spec.environments)
    Profile.model_validate(config)
    return config
