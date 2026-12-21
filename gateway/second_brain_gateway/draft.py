"""Expand explicitly scoped bindings into a regular, reviewable Gateway policy offline."""
from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from . import wire
from .builder import LogQLBuilder
from .defaults import (
    SESSION_UNITS,
    TEXT_V1_DEFAULT_CATEGORIES,
    TEXT_V1_DEFAULT_NATIONAL_ID_PROFILES,
    TEXT_V1_RULESET,
    VERSION,
    VERSION_V2,
    group_limits,
    tool_limits,
)
from .policy import (
    FieldName,
    FieldPath,
    Key,
    Profile,
    Query,
    Scalar,
    Strict,
    Tool,
)
from .policy_v2 import NationalIdProfile, QueryMode, ResponseFormat, TextCategory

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


class RedactTextSpec(Strict):
    ruleset: Literal["text-v1"] = TEXT_V1_RULESET
    categories: list[TextCategory] | None = None
    customKeyNames: list[FieldName] = []
    nationalIdProfiles: list[NationalIdProfile] | None = None
    preserveHexIds: bool = True
    maxDepth: int = Field(default=32, ge=1, le=32)
    maxDecodedBytes: int | None = Field(default=None, ge=1)


class BindingV2(Strict):
    description: str
    target: Tool | None = None
    values: dict[FieldName, list[Scalar]] = Field(min_length=1)
    redact: list[FieldName] = []
    queryMode: QueryMode | None = None
    responseFormat: ResponseFormat = "json"
    textFields: list[FieldPath] = Field(default=[], max_length=32)
    redactText: RedactTextSpec | None = None


class MetadataV2(BindingV2):
    kind: Literal["metadata"]


class MetricsV2(BindingV2):
    kind: Literal["metrics"]
    query: Query
    window: Interval
    stepField: FieldName
    stepSeconds: int = Field(ge=tool_limits("metrics")["stepSeconds"], le=1800)


class LogsV2(BindingV2):
    kind: Literal["logs"]
    values: dict[FieldName, list[Scalar]] = {}
    query: Query | None = None
    queryField: FieldName | None = None
    queryBuilder: LogQLBuilder | None = None
    window: Interval
    rowsField: FieldName

    @model_validator(mode="after")
    def check_logs_mode(self) -> Self:
        mode = self.queryMode or ("builder" if self.queryBuilder is not None else "templates")
        if mode == "builder":
            if self.query is not None or self.queryField is None or self.queryBuilder is None:
                raise ValueError("builder")
        elif mode == "templates":
            if self.query is None or self.queryField is not None or self.queryBuilder is not None or not self.values:
                raise ValueError("templates")
        else:
            raise ValueError("queryMode")
        return self


class TraceV2(BindingV2):
    kind: Literal["trace"]
    values: dict[FieldName, list[Scalar]] = {}
    window: Interval
    traceField: FieldName


class CodeV2(BindingV2):
    kind: Literal["code"]
    lines: Span
    shaField: FieldName


OperationV2 = Annotated[MetadataV2 | MetricsV2 | LogsV2 | TraceV2 | CodeV2, Field(discriminator="kind")]


class RouteV2(Strict):
    group: Key
    server: Json
    tools: dict[Tool, OperationV2] = Field(min_length=1, max_length=64)


class SpecV2(Strict):
    preset: Literal["bounded-read-v2"]
    profile: Key
    groups: dict[Key, Literal["observability", "code", "local", "other"]] = Field(min_length=1, max_length=64)
    sources: dict[Key, RouteV2] = Field(min_length=1, max_length=64)
    environments: dict[str, list[str]]


def _expand_common(binding: Binding | BindingV2) -> Json:
    if any(isinstance(v, str) and v.strip() in {"", "*", ".*"} for values in binding.values.values() for v in values):
        raise ValueError("scope")
    limits = tool_limits(binding.kind)
    rule = binding.model_dump(include=set(Binding.model_fields), exclude_unset=True, exclude_none=True)
    rule.update({key: limits[key] for key in ("cost", "timeout", "maxBytes")})
    if isinstance(binding, (Metrics, Logs, Trace, MetricsV2, LogsV2, TraceV2)):
        rule["window"] = dict(binding.window.model_dump(), seconds=limits["windowSeconds"])
    if isinstance(binding, (Metrics, Logs, MetricsV2, LogsV2)) and binding.query is not None:
        rule["query"] = binding.query.model_dump()
    if isinstance(binding, (Metrics, MetricsV2)):
        if binding.stepField in binding.values:
            raise ValueError("duplicate_key")
        rule.setdefault("values", {})[binding.stepField] = [binding.stepSeconds]
    elif isinstance(binding, (Logs, LogsV2)):
        rule["rows"] = {"field": binding.rowsField, "maximum": limits["rows"]}
    elif isinstance(binding, (Trace, TraceV2)):
        rule["tokens"] = {binding.traceField: "trace"}
    elif isinstance(binding, (Code, CodeV2)):
        rule["tokens"] = {binding.shaField: "sha"}
        rule["lines"] = dict(binding.lines.model_dump(), count=limits["lines"])
    return rule


def expand(binding: Operation) -> Json:
    return _expand_common(binding)


def _expand_redact_text(spec: RedactTextSpec | None, max_bytes: int) -> Json:
    categories = list(spec.categories) if spec and spec.categories is not None else list(TEXT_V1_DEFAULT_CATEGORIES)
    if spec and spec.nationalIdProfiles is not None:
        nat_profiles = list(spec.nationalIdProfiles)
    elif "PII_NATIONAL_ID" in categories:
        nat_profiles = list(TEXT_V1_DEFAULT_NATIONAL_ID_PROFILES)
    else:
        nat_profiles = []
    return {
        "ruleset": spec.ruleset if spec else TEXT_V1_RULESET,
        "categories": categories,
        "customKeyNames": list(spec.customKeyNames) if spec else [],
        "nationalIdProfiles": nat_profiles,
        "preserveHexIds": spec.preserveHexIds if spec else True,
        "maxDepth": spec.maxDepth if spec else 32,
        "maxDecodedBytes": spec.maxDecodedBytes if spec and spec.maxDecodedBytes is not None else 4 * max_bytes,
    }


def expand_v2(binding: OperationV2) -> Json:
    rule = _expand_common(binding)
    if binding.kind in {"metadata", "code", "trace"}:
        default_mode = "none"
    elif isinstance(binding, LogsV2) and binding.queryBuilder is not None:
        default_mode = "builder"
    else:
        default_mode = "templates"
    rule["kind"] = binding.kind
    rule["queryMode"] = binding.queryMode if binding.queryMode is not None else default_mode
    if isinstance(binding, LogsV2) and rule["queryMode"] == "builder" and binding.queryBuilder is not None:
        rule["queryField"] = binding.queryField
        rule["queryBuilder"] = binding.queryBuilder.model_dump()
    rule["responseFormat"] = binding.responseFormat
    rule["redact"] = list(binding.redact)
    rule["textFields"] = list(binding.textFields)
    rule["redactText"] = _expand_redact_text(binding.redactText, rule["maxBytes"])
    return rule


def _check_source_groups(spec: Spec | SpecV2) -> None:
    for route in spec.sources.values():
        wire.validate_server(route.server)
        for binding in route.tools.values():
            if binding.kind == "metadata":
                continue
            group = "code" if binding.kind == "code" else "observability"
            if spec.groups.get(route.group) not in {group, "other"}:
                raise ValueError("scope")


def draft(data: Json) -> Json:
    """No discovery or file writes. Reuse normal schema and transport checks on the result."""
    preset = data.get("preset") if isinstance(data, dict) else None
    if preset == VERSION_V2:
        spec_v2 = SpecV2.model_validate(data)
        _check_source_groups(spec_v2)
        sources_v2: dict[str, Json] = {
            name: dict(
                group=route.group,
                server=route.server,
                tools={key: expand_v2(binding) for key, binding in route.tools.items()},
            )
            for name, route in spec_v2.sources.items()
        }
        config = dict(
            policyVersion=VERSION_V2,
            profile=spec_v2.profile,
            sessionUnits=SESSION_UNITS,
            sources=sources_v2,
            groups={key: group_limits(kind) for key, kind in spec_v2.groups.items()},
            environments=spec_v2.environments,
        )
        Profile.model_validate(config)
        return config

    spec = Spec.model_validate(data)
    if spec.preset != VERSION:
        raise ValueError("policy")
    _check_source_groups(spec)
    sources: dict[str, Json] = {
        name: dict(
            group=route.group,
            server=route.server,
            tools={key: expand(binding) for key, binding in route.tools.items()},
        )
        for name, route in spec.sources.items()
    }
    config = dict(
        profile=spec.profile,
        sessionUnits=SESSION_UNITS,
        sources=sources,
        groups={key: group_limits(kind) for key, kind in spec.groups.items()},
        environments=spec.environments,
    )
    Profile.model_validate(config)
    return config
