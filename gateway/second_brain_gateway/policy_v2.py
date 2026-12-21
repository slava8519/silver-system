"""Strict v2 policy models and shared finite-argument helpers for Gateway."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .builder import LogQLBuilder, PolicyError, has_control_chars

Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
Tool = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,55}$")]
FieldName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}$")]
FieldPath = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^(?:\[\]\.)?[A-Za-z0-9_-]+(?:\[\])?(?:\.[A-Za-z0-9_-]+(?:\[\])?)*$",
    ),
]
Units = Annotated[int, Field(ge=1, le=10**9)]
Scalar = str | int | bool
Kind = Literal["id", "trace", "sha"]
RuleKind = Literal["metadata", "code", "trace", "metrics", "logs"]
QueryMode = Literal["none", "templates", "builder"]
ResponseFormat = Literal["json", "text"]
TextCategory = Literal[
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
]
NationalIdProfile = Literal["ru_snils", "ru_inn", "us_ssn"]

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
                        and re.fullmatch(PATTERNS[match[1]], text[len(start):len(text) - len(end)])):
                    return True
        return False


class Lines(Strict):
    start: FieldName
    end: FieldName
    count: int = Field(ge=1, le=10000)


class RedactTextConfig(Strict):
    ruleset: Literal["text-v1"]
    categories: list[TextCategory] = Field(min_length=1, max_length=11)
    customKeyNames: list[FieldName] = Field(default=[], max_length=64)
    nationalIdProfiles: list[NationalIdProfile] | None = None
    preserveHexIds: bool = True
    maxDepth: int = Field(default=32, ge=1, le=32)
    maxDecodedBytes: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_config(self) -> Self:
        if len(set(self.categories)) != len(self.categories):
            raise ValueError("categories")
        if len({name.casefold() for name in self.customKeyNames}) != len(self.customKeyNames):
            raise ValueError("customKeyNames")
        if self.customKeyNames and "CREDENTIAL_PASSWORD" not in self.categories:
            raise ValueError("customKeyNames")
        has_national = "PII_NATIONAL_ID" in self.categories
        if self.nationalIdProfiles is None:
            self.nationalIdProfiles = ["ru_snils", "ru_inn"] if has_national else []
        else:
            if len(set(self.nationalIdProfiles)) != len(self.nationalIdProfiles):
                raise ValueError("nationalIdProfiles")
            if bool(self.nationalIdProfiles) != has_national:
                raise ValueError("nationalIdProfiles")
        return self


def check_rule_fields(rule: Any) -> None:
    fields = [*rule.values, *rule.tokens, *(item.field for item in rule.integers)]
    if not set(rule.optional) <= set(fields):
        raise ValueError("optional")
    if rule.rows:
        if rule.rows.maximum > 100000 or rule.rows.minimum < 1:
            raise ValueError("rows")
        fields.append(rule.rows.field)
    if rule.query:
        fields.append(rule.query.field)
    for limits in (rule.window, rule.lines):
        if limits:
            fields.extend((limits.start, limits.end))
    is_builder = getattr(rule, "queryMode", None) == "builder"
    if not is_builder and (len(set(fields)) != len(fields) or rule.noArguments != (not fields)
                           or (fields and set(fields) == set(rule.optional)) or len(fields) > 100):
        raise ValueError("fields")
    if is_builder and (len(set(fields)) != len(fields) or rule.noArguments):
        raise ValueError("fields")


def _common_props(rule: Any) -> dict[str, Any]:
    props: dict[str, Any] = {key: {"enum": options} for key, options in rule.values.items()}
    for name, kind in rule.tokens.items():
        props[name] = {"type": "string", "pattern": "^" + PATTERNS[kind] + "$"}
    for item in [*rule.integers, rule.rows]:
        if item:
            props[item.field] = {"type": "integer", "minimum": item.minimum, "maximum": item.maximum}
    if rule.window:
        for name in (rule.window.start, rule.window.end):
            props[name] = ({"type": "string", "pattern": "^" + TIMESTAMP + "$"}
                           if rule.window.format == "utc" else {"type": "integer"})
            props[name]["description"] = f"{rule.window.format}, max interval {rule.window.seconds} seconds"
    if rule.lines:
        for name in (rule.lines.start, rule.lines.end):
            props[name] = {"type": "integer", "minimum": 1,
                           "description": f"Inclusive range, at most {rule.lines.count} lines"}
    return props


def build_input_schema(rule: Any) -> dict[str, Any]:
    props = _common_props(rule)
    required = set(props) - set(rule.optional)
    if getattr(rule, "queryMode", None) == "builder" and rule.queryBuilder is not None:
        qb = rule.queryBuilder
        props["service"] = {"type": "string", "enum": list(qb.allowedServices)}
        required.add("service")
        if qb.allowedFilters:
            props["filters"] = {
                "type": "object",
                "properties": {k: {"type": "string", "enum": list(vals)} for k, vals in qb.allowedFilters.items()},
                "required": sorted(qb.requiredFilters),
                "additionalProperties": False,
            }
            if qb.requiredFilters:
                required.add("filters")
    elif rule.query:
        templates = rule.query.templates
        if any("<<" in pattern for pattern in templates):
            hint = "Use an exact template. Substitute only the marked identifier. "
            props[rule.query.field] = {"type": "string", "description": hint + compact(templates)}
        else:
            props[rule.query.field] = {"type": "string", "enum": templates}
        required.add(rule.query.field)
    return {"type": "object", "properties": props, "additionalProperties": False, "required": sorted(required)}


def build_upstream_schema(rule: Any) -> dict[str, Any]:
    if getattr(rule, "queryMode", None) != "builder":
        return build_input_schema(rule)
    props = _common_props(rule)
    required = set(props) - set(rule.optional)
    props[rule.queryField] = {"type": "string", "minLength": 1, "maxLength": 4096}
    required.add(rule.queryField)
    return {"type": "object", "properties": props, "additionalProperties": False, "required": sorted(required)}


def check_rule_args(rule: Any, args: dict[str, Any]) -> None:
    schema = rule.input_schema()
    if type(args) is not dict:
        raise ValueError("arguments")
    try:
        encoded = compact(args).encode("utf-8")
    except (UnicodeEncodeError, ValueError, TypeError, OverflowError):
        raise ValueError("arguments") from None
    if len(encoded) > 65536 or not set(schema["required"]) <= args.keys() <= schema["properties"].keys():
        raise ValueError("arguments")
    is_builder = getattr(rule, "queryMode", None) == "builder" and getattr(rule, "queryBuilder", None) is not None
    if is_builder and "filters" in args:
        qb = rule.queryBuilder
        raw_filters = args["filters"]
        if type(raw_filters) is not dict:
            raise ValueError("arguments")
        if not set(qb.requiredFilters) <= set(raw_filters.keys()) <= set(qb.allowedFilters.keys()):
            raise ValueError("arguments")

    for key, options in rule.values.items():
        if key in args and not any(type(args[key]) is type(item) and args[key] == item for item in options):
            raise ValueError("scope")
    for name, kind in rule.tokens.items():
        if name in args and (type(args[name]) is not str or not re.fullmatch(PATTERNS[kind], args[name])):
            raise ValueError("scope")
    if is_builder:
        svc = args["service"]
        if type(svc) is not str or svc not in rule.queryBuilder.allowedServices:
            raise ValueError("scope")

    for bound in [*rule.integers, rule.rows]:
        if bound and bound.field in args:
            value = args[bound.field]
            if type(value) is not int or not bound.minimum <= value <= bound.maximum:
                raise ValueError("rows" if bound is rule.rows else "arguments")
    if rule.lines:
        start, end = args[rule.lines.start], args[rule.lines.end]
        if not (type(start) is type(end) is int and 1 <= start <= end < start + rule.lines.count <= 10**10):
            raise ValueError("rows")
    if rule.window:
        duration = rule.window.nanoseconds(args[rule.window.end]) - rule.window.nanoseconds(args[rule.window.start])
        if not 0 < duration <= rule.window.seconds * 10**9:
            raise ValueError("window")
    if is_builder:
        qb = rule.queryBuilder
        raw_filters = args.get("filters")
        if raw_filters is not None:
            for key, val in raw_filters.items():
                if type(val) is not str or has_control_chars(val) or val not in qb.allowedFilters[key]:
                    raise PolicyError("query", "query_syntax")
        qb.compile(args["service"], raw_filters)
    elif rule.query and not rule.query.accepts(args[rule.query.field]):
        raise ValueError("query")


class RuleV2(Strict):
    kind: RuleKind
    queryMode: QueryMode
    target: Tool | None = None
    description: str = Field(min_length=1, max_length=512)
    cost: Units
    timeout: int = Field(default=15, ge=1, le=120)
    cacheSeconds: int = Field(default=0, ge=0, le=300)
    maxBytes: int = Field(default=131072, ge=128, le=2097152)
    responseFormat: ResponseFormat
    redact: list[FieldName] = []
    textFields: list[FieldPath] = Field(default=[], max_length=32)
    redactText: RedactTextConfig
    values: dict[FieldName, Annotated[list[Scalar], Field(min_length=1, max_length=100)]] = {}
    tokens: dict[FieldName, Kind] = {}
    integers: list[Bound] = []
    optional: list[FieldName] = []
    window: Window | None = None
    rows: Bound | None = None
    lines: Lines | None = None
    query: Query | None = None
    queryField: FieldName | None = None
    queryBuilder: LogQLBuilder | None = None
    noArguments: bool = False

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if len({name.casefold() for name in self.redact}) != len(self.redact):
            raise ValueError("redact")
        if len(set(self.textFields)) != len(self.textFields):
            raise ValueError("textFields")
        if self.responseFormat == "text" and (self.redact or self.textFields):
            raise ValueError("responseFormat")
        if self.redactText.maxDecodedBytes is None:
            self.redactText.maxDecodedBytes = 4 * self.maxBytes
        if not (self.maxBytes <= self.redactText.maxDecodedBytes <= 4 * self.maxBytes):
            raise ValueError("maxDecodedBytes")
        check_rule_fields(self)
        self._validate_mode_and_kind()
        return self

    def _validate_mode_and_kind(self) -> None:
        if self.queryMode == "none":
            if (self.kind not in {"metadata", "code", "trace"}
                    or self.query is not None or self.queryField is not None or self.queryBuilder is not None):
                raise ValueError("queryMode")
            if self.kind == "trace":
                if self.window is None or "trace" not in self.tokens.values() or self.lines is not None:
                    raise ValueError("trace")
            elif self.kind == "code":
                if not self.values or self.lines is None or "sha" not in self.tokens.values() or self.window is not None:
                    raise ValueError("code")
            elif self.lines is not None or self.window is not None:
                raise ValueError("metadata")
        elif self.queryMode == "templates":
            if (self.kind not in {"metrics", "logs"} or self.query is None
                    or self.queryField is not None or self.queryBuilder is not None):
                raise ValueError("queryMode")
            if self.kind == "logs":
                if self.window is None or self.rows is None or self.lines is not None:
                    raise ValueError("logs")
            elif self.kind == "metrics":
                if self.window is None or self.lines is not None or self.rows is not None:
                    raise ValueError("metrics")
                if any(b.minimum != b.maximum and "step" in b.field.casefold() for b in self.integers):
                    raise ValueError("step")
                if any(
                    "step" in k.casefold() and not (len(opts) == 1 and type(opts[0]) is int and opts[0] >= 5)
                    for k, opts in self.values.items()
                ):
                    raise ValueError("step")
                fixed_value_step = any(
                    k not in self.optional and len(opts) == 1 and type(opts[0]) is int and opts[0] >= 5
                    for k, opts in self.values.items()
                )
                fixed_int_step = any(
                    b.field not in self.optional and b.minimum == b.maximum >= 5
                    for b in self.integers
                )
                if not (fixed_value_step or fixed_int_step):
                    raise ValueError("step")
        elif self.queryMode == "builder":
            self._validate_builder_mode()

    def _validate_builder_mode(self) -> None:
        if (self.kind != "logs" or self.query is not None or self.lines is not None or self.noArguments
                or self.rows is None or self.window is None
                or self.queryField is None or self.queryBuilder is None):
            raise ValueError("builder")
        declared = {
            *self.values,
            *self.tokens,
            *(item.field for item in self.integers),
            self.rows.field,
            self.window.start,
            self.window.end,
            *self.optional,
        }
        if (self.queryField in declared or self.queryField in {"service", "filters"}
                or "service" in declared or "filters" in declared):
            raise ValueError("fields")
        client_props = self.input_schema()["properties"]
        upstream_props = self.upstream_schema()["properties"]
        if len(client_props) > 100 or len(upstream_props) > 100:
            raise ValueError("fields")

    def input_schema(self) -> dict[str, Any]:
        return build_input_schema(self)

    def upstream_schema(self) -> dict[str, Any]:
        return build_upstream_schema(self)

    def check(self, args: dict[str, Any]) -> None:
        check_rule_args(self, args)

    def compile_args(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.queryMode != "builder" or self.queryBuilder is None or self.queryField is None:
            return dict(args)
        compiled = self.queryBuilder.compile(args["service"], args.get("filters"))
        upstream = {key: val for key, val in args.items() if key not in ("service", "filters")}
        upstream[self.queryField] = compiled
        return upstream
