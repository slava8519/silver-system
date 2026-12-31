"""Strict v2 policy models and shared finite-argument helpers for Gateway."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from second_brain.core import api as core_api
from second_brain.gateway import api

from .builder import LogQLBuilder, PolicyError, has_control_chars
from .defaults import (
    TEXT_V1_ALL_CATEGORIES,
    TEXT_V1_ALL_NATIONAL_ID_PROFILES,
    TEXT_V1_CATEGORY_PRIORITY,
    TEXT_V1_DEFAULT_NATIONAL_ID_PROFILES,
)

Key = Annotated[str, Field(pattern=api.IDENTIFIER_RE.pattern)]
Tool = Annotated[str, Field(pattern=api.TOOL_NAME_RE.pattern)]
FieldName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}$")]
FieldPath = Annotated[
    str,
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^(?:\[\]\.)?[A-Za-z0-9_-]+(?:\[\])?(?:\.[A-Za-z0-9_-]+(?:\[\])?)*$",
    ),
]
Units = Annotated[int, Field(ge=1, le=api.MAX_UNITS)]
Scalar = str | int | bool
Kind = Literal["id", "trace", "sha"]
RuleKind = Literal["metadata", "code", "trace", "metrics", "logs", "records"]
QueryMode = Literal["none", "templates", "builder"]
ResponseFormat = Literal["json", "text"]
TextCategory = Literal.__getitem__(TEXT_V1_CATEGORY_PRIORITY)  # type: ignore[misc]
NationalIdProfile = Literal.__getitem__(TEXT_V1_ALL_NATIONAL_ID_PROFILES)  # type: ignore[misc]

PATTERNS = {"id": "[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", "trace": "[a-f0-9]{32}", "sha": "[a-f0-9]{40}"}
TIMESTAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z"
_CAMEL_SEGMENTS = re.compile(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z]+|[0-9]+")
_PAGINATION_EXACT = frozenset({
    "page", "pages", "page_num", "pagenum", "page_number", "pagenumber",
    "page_index", "pageindex", "page_token", "pagetoken", "next_page",
    "nextpage", "next_page_token", "nextpagetoken", "prev_page", "prevpage",
    "cursor", "cursors", "next_cursor", "nextcursor", "prev_cursor",
    "prevcursor", "page_cursor", "pagecursor", "offset", "offsets",
    "page_offset", "pageoffset", "row_offset", "rowoffset", "after", "before",
})
_PAGE_OFFSET_EXACT = frozenset({
    "page", "pages", "page_num", "pagenum", "page_number", "pagenumber",
    "page_index", "pageindex", "offset", "offsets",
    "page_offset", "pageoffset", "row_offset", "rowoffset",
})


def _normalize_pagination_name(name: str) -> str:
    parts: list[str] = []
    for chunk in re.split(r"[-_.]+", name):
        if not chunk:
            continue
        tokens = _CAMEL_SEGMENTS.findall(chunk)
        parts.extend(tok.lower() for tok in (tokens or [chunk]))
    return "_".join(parts)


def is_pagination_field(name: str) -> bool:
    return _normalize_pagination_name(name) in _PAGINATION_EXACT


def has_wildcard_values(values: dict[str, list[Any]]) -> bool:
    return any(isinstance(v, str) and v.strip() in {"", "*", ".*"} for opts in values.values() for v in opts)


def validate_pagination_fields(
    values: dict[str, list[Any]],
    tokens: dict[str, str],
    scope_fields: list[str],
    integer_fields: set[str],
    *,
    has_rows: bool,
) -> None:
    if any(is_pagination_field(k) for k in scope_fields):
        raise ValueError("scope")
    if any(is_pagination_field(k) for k in integer_fields):
        raise ValueError("rows")
    pag_values = [k for k in values if is_pagination_field(k)]
    pag_tokens = [k for k in tokens if is_pagination_field(k)]
    if not pag_values and not pag_tokens:
        return
    if not has_rows:
        raise ValueError("rows")
    for key in pag_values:
        opts = values[key]
        if not opts:
            raise ValueError("scope")
        for item in opts:
            if type(item) is bool:
                raise ValueError("scope")
            if type(item) is int and item <= 0:
                raise ValueError("scope")
            if isinstance(item, str) and item.strip() in {"", "*", ".*"}:
                raise ValueError("scope")
    for key in pag_tokens:
        if _normalize_pagination_name(key) in _PAGE_OFFSET_EXACT:
            raise ValueError("scope")
        if tokens[key] not in {"id", "trace", "sha"}:
            raise ValueError("scope")


def compact(data: Any) -> str:
    return core_api.compact_json(data)


def digest(data: Any) -> str:
    return core_api.sha256_json(data)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Group(Strict):
    concurrency: int = Field(ge=1, le=api.MAX_CONCURRENCY)
    perMinute: int = Field(ge=1, le=api.MAX_PER_MINUTE)
    unitsPerMinute: Units


class Window(Strict):
    start: FieldName
    end: FieldName
    seconds: int = Field(ge=1, le=api.MAX_WINDOW_SECONDS)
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
    categories: list[TextCategory] = Field(min_length=1, max_length=len(TEXT_V1_ALL_CATEGORIES))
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
            self.nationalIdProfiles = list(TEXT_V1_DEFAULT_NATIONAL_ID_PROFILES) if has_national else []
        else:
            if len(set(self.nationalIdProfiles)) != len(self.nationalIdProfiles):
                raise ValueError("nationalIdProfiles")
            if bool(self.nationalIdProfiles) != has_national:
                raise ValueError("nationalIdProfiles")
        return self


def check_rule_fields(rule: Any) -> None:
    fields = [*rule.values, *rule.tokens, *(item.field for item in rule.integers)]
    if rule.rows:
        if rule.rows.maximum > api.MAX_ROWS or rule.rows.minimum < 1:
            raise ValueError("rows")
        fields.append(rule.rows.field)
    if rule.query:
        fields.append(rule.query.field)
    baseline_window = getattr(rule, "baselineWindow", None)
    for limits in (rule.window, baseline_window, rule.lines):
        if limits:
            fields.extend((limits.start, limits.end))
    if not set(rule.optional) <= set(fields) or len(set(rule.optional)) != len(rule.optional):
        raise ValueError("optional")
    non_optional: set[str] = set()
    if rule.window:
        non_optional.update((rule.window.start, rule.window.end))
    if rule.rows:
        non_optional.add(rule.rows.field)
    if rule.lines:
        non_optional.update((rule.lines.start, rule.lines.end))
    if rule.query:
        non_optional.add(rule.query.field)
    if getattr(rule, "queryField", None):
        non_optional.add(rule.queryField)
    if getattr(rule, "stepField", None):
        non_optional.add(rule.stepField)
    if not set(rule.optional).isdisjoint(non_optional):
        raise ValueError("optional")
    if baseline_window is not None:
        if rule.window is None:
            raise ValueError("window")
        if len({baseline_window.start, baseline_window.end} & set(rule.optional)) == 1:
            raise ValueError("optional")
    is_builder = getattr(rule, "queryMode", None) == "builder"
    if not is_builder and (len(set(fields)) != len(fields) or rule.noArguments != (not fields)
                           or (fields and set(fields) == set(rule.optional)) or len(fields) > 100):
        raise ValueError("fields")
    if is_builder and (len(set(fields)) != len(fields) or rule.noArguments):
        raise ValueError("fields")


def _window_props(props: dict[str, Any], window: Window | None) -> None:
    if window is None:
        return
    for name in (window.start, window.end):
        props[name] = ({"type": "string", "pattern": "^" + TIMESTAMP + "$"}
                       if window.format == "utc" else {"type": "integer"})
        props[name]["description"] = f"{window.format}, max interval {window.seconds} seconds"


def _common_props(rule: Any) -> dict[str, Any]:
    props: dict[str, Any] = {key: {"enum": options} for key, options in rule.values.items()}
    for name, kind in rule.tokens.items():
        props[name] = {"type": "string", "pattern": "^" + PATTERNS[kind] + "$"}
    for item in [*rule.integers, rule.rows]:
        if item:
            props[item.field] = {"type": "integer", "minimum": item.minimum, "maximum": item.maximum}
    _window_props(props, rule.window)
    _window_props(props, getattr(rule, "baselineWindow", None))
    if rule.lines:
        for name in (rule.lines.start, rule.lines.end):
            props[name] = {"type": "integer", "minimum": 1,
                           "description": f"Inclusive range, at most {rule.lines.count} lines"}
    return props


def _finalize_schema(rule: Any, props: dict[str, Any], required: set[str]) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": props,
        "additionalProperties": False,
        "required": sorted(required),
    }
    bw = getattr(rule, "baselineWindow", None)
    if bw is not None and bw.start in rule.optional:
        schema["dependentRequired"] = {bw.start: [bw.end], bw.end: [bw.start]}
    return schema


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
    return _finalize_schema(rule, props, required)


def build_upstream_schema(rule: Any) -> dict[str, Any]:
    if getattr(rule, "queryMode", None) != "builder":
        return build_input_schema(rule)
    props = _common_props(rule)
    required = set(props) - set(rule.optional)
    props[rule.queryField] = {"type": "string", "minLength": 1, "maxLength": 4096}
    required.add(rule.queryField)
    return _finalize_schema(rule, props, required)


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
    step_field = getattr(rule, "stepField", None)
    if step_field is not None:
        val = args.get(step_field)
        if type(val) is not int or not 5 <= val <= 86400:
            raise ValueError("arguments")
    if rule.lines:
        start, end = args[rule.lines.start], args[rule.lines.end]
        if not (type(start) is type(end) is int and 1 <= start <= end < start + rule.lines.count <= 10**10):
            raise ValueError("rows")
    if rule.window:
        duration = rule.window.nanoseconds(args[rule.window.end]) - rule.window.nanoseconds(args[rule.window.start])
        if not 0 < duration <= rule.window.seconds * 10**9:
            raise ValueError("window")
    bw = getattr(rule, "baselineWindow", None)
    if bw is not None:
        has_start, has_end = bw.start in args, bw.end in args
        if has_start != has_end:
            raise ValueError("window" if bw.start in rule.optional else "arguments")
        if has_start:
            bw_dur = bw.nanoseconds(args[bw.end]) - bw.nanoseconds(args[bw.start])
            if not 0 < bw_dur <= bw.seconds * 10**9:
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


class RuleBase(Strict):
    target: Tool | None = None
    description: str = Field(min_length=1, max_length=512)
    cost: Units
    timeout: int = Field(default=15, ge=1, le=api.MAX_TIMEOUT_SECONDS)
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

    def input_schema(self) -> dict[str, Any]:
        return build_input_schema(self)

    def upstream_schema(self) -> dict[str, Any]:
        return build_upstream_schema(self)

    def check(self, args: dict[str, Any]) -> None:
        check_rule_args(self, args)

    def compile_args(self, args: dict[str, Any]) -> dict[str, Any]:
        return dict(args)


class RuleV2(RuleBase):
    kind: RuleKind
    queryMode: QueryMode
    responseFormat: ResponseFormat
    textFields: list[FieldPath] = Field(default=[], max_length=32)
    redactText: RedactTextConfig
    scopeFields: list[FieldName] = []
    stepField: FieldName | None = None
    baselineWindow: Window | None = None
    queryField: FieldName | None = None
    queryBuilder: LogQLBuilder | None = None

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
        self._validate_scope_fields()
        self._validate_mode_and_kind()
        return self

    def _validate_scope_fields(self) -> None:
        if len(set(self.scopeFields)) != len(self.scopeFields):
            raise ValueError("scope")
        declared = set(self.values) | set(self.tokens)
        if not set(self.scopeFields) <= declared:
            raise ValueError("scope")
        excluded: set[str] = {*self.optional}
        if self.stepField:
            excluded.add(self.stepField)
        if self.rows:
            excluded.add(self.rows.field)
        if self.lines:
            excluded.update((self.lines.start, self.lines.end))
        if self.window:
            excluded.update((self.window.start, self.window.end))
        if self.baselineWindow:
            excluded.update((self.baselineWindow.start, self.baselineWindow.end))
        if self.query:
            excluded.add(self.query.field)
        if self.queryField:
            excluded.add(self.queryField)
        if not set(self.scopeFields).isdisjoint(excluded):
            raise ValueError("scope")
        if self.scopeFields or (self.kind, self.queryMode) in {("metrics", "none"), ("records", "none")}:
            if has_wildcard_values(self.values):
                raise ValueError("scope")
            if any(is_pagination_field(k) for k in self.scopeFields):
                raise ValueError("scope")

    def _validate_step_field(self) -> None:
        if self.kind != "metrics":
            raise ValueError("step")
        excluded: set[str] = {*self.optional, *self.scopeFields, *self.tokens}
        if self.query:
            excluded.add(self.query.field)
        if self.window:
            excluded.update((self.window.start, self.window.end))
        if self.baselineWindow:
            excluded.update((self.baselineWindow.start, self.baselineWindow.end))
        if self.stepField in excluded:
            raise ValueError("step")
        if self.stepField in self.values:
            opts = self.values[self.stepField]
            if not opts or not all(type(v) is int and 5 <= v <= 86400 for v in opts):
                raise ValueError("step")
        else:
            matching = [b for b in self.integers if b.field == self.stepField]
            if len(matching) != 1 or not (5 <= matching[0].minimum <= matching[0].maximum <= 86400):
                raise ValueError("step")

    def _validate_mode_and_kind(self) -> None:
        if self.stepField is not None:
            self._validate_step_field()
        if self.queryMode == "none":
            if (self.kind not in {"metadata", "code", "trace", "metrics", "records"}
                    or self.query is not None or self.queryField is not None or self.queryBuilder is not None):
                raise ValueError("queryMode")
            if self.kind == "trace":
                if self.window is None or "trace" not in self.tokens.values() or self.lines is not None:
                    raise ValueError("trace")
            elif self.kind == "code":
                if (not self.values or self.lines is None or "sha" not in self.tokens.values()
                        or self.window is not None or self.baselineWindow is not None):
                    raise ValueError("code")
            elif self.kind == "metadata":
                if self.lines is not None or self.window is not None or self.baselineWindow is not None:
                    raise ValueError("metadata")
            elif self.kind == "metrics":
                if self.window is None or self.lines is not None or self.rows is not None or not self.scopeFields:
                    raise ValueError("metrics")
            elif self.kind == "records":
                if self.lines is not None or not self.scopeFields:
                    raise ValueError("records")
                validate_pagination_fields(
                    self.values, self.tokens, self.scopeFields,
                    {b.field for b in self.integers}, has_rows=self.rows is not None,
                )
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
                if self.stepField is None:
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
            *((self.baselineWindow.start, self.baselineWindow.end) if self.baselineWindow else ()),
            *self.optional,
        }
        if (self.queryField in declared or self.queryField in {"service", "filters"}
                or "service" in declared or "filters" in declared):
            raise ValueError("fields")
        client_props = self.input_schema()["properties"]
        upstream_props = self.upstream_schema()["properties"]
        if len(client_props) > 100 or len(upstream_props) > 100:
            raise ValueError("fields")

    def compile_args(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.queryMode != "builder" or self.queryBuilder is None or self.queryField is None:
            return dict(args)
        compiled = self.queryBuilder.compile(args["service"], args.get("filters"))
        upstream = {key: val for key, val in args.items() if key not in ("service", "filters")}
        upstream[self.queryField] = compiled
        return upstream
