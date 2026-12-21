"""Closed-grammar LogQL builder (logql-builder-v1) and canonical round-trip decoder."""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

LabelName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
LabelValue = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,96}$")]
ServiceName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,96}$")]

_LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
ALLOWED_QUERY_SUBCODES: frozenset[str] = frozenset({
    "query_syntax",
    "query_ast",
    "query_range",
    "query_regex",
    "query_cardinality",
    "query_limit",
})


class PolicyError(ValueError):
    """Policy rejection carrying an optional safe subcode detail."""

    def __init__(self, reason: str, detail: str | None = None) -> None:
        if detail is not None and detail != "" and reason == "query" and detail not in ALLOWED_QUERY_SUBCODES:
            raise ValueError("policy")
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 0x7F for ch in text)


def escape_logql_string(value: str) -> str:
    if type(value) is not str or has_control_chars(value):
        raise PolicyError("query", "query_syntax")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _parse_label(text: str, pos: int) -> tuple[str, int]:
    start = pos
    while pos < len(text) and (text[pos].isalnum() or text[pos] == "_"):
        pos += 1
    label = text[start:pos]
    if not _LABEL_RE.fullmatch(label):
        raise PolicyError("query", "query_syntax")
    return label, pos


def _parse_quoted(text: str, pos: int) -> tuple[str, int]:
    if pos >= len(text) or text[pos] != '"':
        raise PolicyError("query", "query_syntax")
    pos += 1
    chars: list[str] = []
    while pos < len(text):
        ch = text[pos]
        if ord(ch) < 32 or ord(ch) == 0x7F:
            raise PolicyError("query", "query_syntax")
        if ch == '"':
            return "".join(chars), pos + 1
        if ch == "\\":
            pos += 1
            if pos >= len(text) or text[pos] not in ("\\", '"'):
                raise PolicyError("query", "query_syntax")
            chars.append(text[pos])
            pos += 1
            continue
        chars.append(ch)
        pos += 1
    raise PolicyError("query", "query_syntax")


def _parse_pair(text: str, pos: int) -> tuple[str, str, int]:
    label, pos = _parse_label(text, pos)
    if pos >= len(text) or text[pos] != "=":
        raise PolicyError("query", "query_syntax")
    value, pos = _parse_quoted(text, pos + 1)
    return label, value, pos


def decode_canonical_logql(text: str) -> tuple[dict[str, str], bool, list[tuple[str, str]]]:
    """Strictly parse the single canonical logql-builder-v1 grammar."""
    if type(text) is not str or not text or len(text) > 4096 or has_control_chars(text):
        raise PolicyError("query", "query_syntax")
    if not text.startswith("{"):
        raise PolicyError("query", "query_syntax")

    pos = 1
    selector: dict[str, str] = {}
    last_label: str | None = None
    while True:
        label, value, pos = _parse_pair(text, pos)
        if label in selector or (last_label is not None and label <= last_label):
            raise PolicyError("query", "query_syntax")
        selector[label] = value
        last_label = label
        if pos >= len(text):
            raise PolicyError("query", "query_syntax")
        if text[pos] == "}":
            pos += 1
            break
        if text[pos] != ",":
            raise PolicyError("query", "query_syntax")
        pos += 1

    if pos == len(text):
        return selector, False, []

    if not text.startswith(" | json", pos):
        raise PolicyError("query", "query_syntax")
    pos += len(" | json")
    if pos == len(text):
        return selector, True, []

    filters: list[tuple[str, str]] = []
    seen_filters: set[str] = set()
    last_filter: str | None = None
    while pos < len(text):
        if not text.startswith(" | ", pos):
            raise PolicyError("query", "query_syntax")
        pos += len(" | ")
        label, value, pos = _parse_pair(text, pos)
        if label in seen_filters or (last_filter is not None and label <= last_filter):
            raise PolicyError("query", "query_syntax")
        seen_filters.add(label)
        last_filter = label
        filters.append((label, value))

    return selector, True, filters


def parse_canonical_logql(text: str) -> tuple[dict[str, str], bool, list[tuple[str, str]]]:
    return decode_canonical_logql(text)


def is_canonical_logql(text: str) -> bool:
    try:
        decode_canonical_logql(text)
        return True
    except PolicyError:
        return False


def format_canonical_logql(
    selector: dict[str, str],
    has_json: bool,
    filters: list[tuple[str, str]] | None = None,
) -> str:
    sorted_selector = sorted(selector.items())
    sel_text = "{" + ",".join(f"{k}={escape_logql_string(v)}" for k, v in sorted_selector) + "}"
    if not has_json:
        if filters:
            raise PolicyError("query", "query_syntax")
        query = sel_text
    else:
        sorted_filters = sorted(filters or ())
        stages = ["json", *(f"{k}={escape_logql_string(v)}" for k, v in sorted_filters)]
        query = sel_text + " | " + " | ".join(stages)
    if len(query) > 4096:
        raise PolicyError("query", "query_limit")
    return query


class LogQLBuilder(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    engine: Literal["logql"]
    version: Literal["logql-builder-v1"]
    format: Literal["json", "raw"] = "json"
    fixedLabels: dict[LabelName, LabelValue] = Field(min_length=1, max_length=16)
    allowedServices: list[ServiceName] = Field(min_length=1, max_length=64)
    allowedFilters: dict[LabelName, list[str]] = {}
    requiredFilters: list[LabelName] = []

    @model_validator(mode="after")
    def validate_builder(self) -> Self:
        if "service" in self.fixedLabels:
            raise ValueError("fixedLabels")
        if len(set(self.allowedServices)) != len(self.allowedServices):
            raise ValueError("allowedServices")
        if self.format == "raw":
            if self.allowedFilters or self.requiredFilters:
                raise ValueError("allowedFilters")
            return self
        if len(self.allowedFilters) > 8:
            raise ValueError("allowedFilters")
        for key, vals in self.allowedFilters.items():
            if key == "service" or key in self.fixedLabels:
                raise ValueError("allowedFilters")
            if not isinstance(vals, list) or not (1 <= len(vals) <= 100):
                raise ValueError("allowedFilters")
            if len(set(vals)) != len(vals):
                raise ValueError("allowedFilters")
            for val in vals:
                if type(val) is not str or not (1 <= len(val) <= 128) or has_control_chars(val):
                    raise ValueError("allowedFilters")
        if len(set(self.requiredFilters)) != len(self.requiredFilters):
            raise ValueError("requiredFilters")
        if not set(self.requiredFilters) <= set(self.allowedFilters):
            raise ValueError("requiredFilters")
        return self

    def compile(self, service: str, filters: dict[str, Any] | None = None) -> str:
        if type(service) is not str or service not in self.allowedServices:
            raise ValueError("scope")
        filter_items: list[tuple[str, str]] = []
        if filters is not None:
            if type(filters) is not dict:
                raise ValueError("arguments")
            if not set(self.requiredFilters) <= set(filters.keys()) <= set(self.allowedFilters.keys()):
                raise ValueError("arguments")
            for key, val in sorted(filters.items()):
                if type(val) is not str or has_control_chars(val) or val not in self.allowedFilters[key]:
                    raise PolicyError("query", "query_syntax")
                filter_items.append((key, val))
        elif self.requiredFilters:
            raise ValueError("arguments")

        selector = {**self.fixedLabels, "service": service}
        has_json = self.format == "json"
        query = format_canonical_logql(selector, has_json, filter_items)
        dec_sel, dec_json, dec_filters = decode_canonical_logql(query)
        if dec_sel != selector or dec_json != has_json or dec_filters != filter_items:
            raise PolicyError("query", "query_syntax")
        return query


def validate_shop_lab_labels(fixed_labels: dict[str, str]) -> None:
    if "environment" not in fixed_labels or "run_id" not in fixed_labels:
        raise ValueError("fixedLabels")
    if not _RUN_ID_RE.fullmatch(fixed_labels["run_id"]):
        raise ValueError("fixedLabels")


def self_check_builder(builder: LogQLBuilder) -> str:
    service = builder.allowedServices[0]
    filters = {key: builder.allowedFilters[key][0] for key in builder.requiredFilters} if builder.allowedFilters else None
    return builder.compile(service, filters)


def probe_template_string(template: str) -> str:
    return (
        template.replace("<<id>>", "probe-id-1")
        .replace("<<trace>>", "a" * 32)
        .replace("<<sha>>", "a" * 40)
    )


def template_matches_builder(template: str, builder: LogQLBuilder) -> bool:
    probe = probe_template_string(template)
    try:
        selector, has_json, filters = decode_canonical_logql(probe)
        raw_selector, _, raw_filters = decode_canonical_logql(template)
    except PolicyError:
        return False
    if raw_selector != selector or len(raw_filters) != len(filters):
        return False
    service = selector.get("service")
    if service not in builder.allowedServices:
        return False
    fixed = {k: v for k, v in selector.items() if k != "service"}
    if fixed != builder.fixedLabels:
        return False
    if has_json != (builder.format == "json"):
        return False
    if not has_json and filters:
        return False
    filter_keys = {k for k, _ in raw_filters}
    if not filter_keys <= set(builder.allowedFilters):
        return False
    if not set(builder.requiredFilters) <= filter_keys:
        return False
    for key, raw_val in raw_filters:
        if "<<id>>" in raw_val or "<<trace>>" in raw_val or "<<sha>>" in raw_val:
            continue
        if raw_val not in builder.allowedFilters[key]:
            return False
    try:
        re_emitted = format_canonical_logql(selector, has_json, filters)
    except PolicyError:
        return False
    return re_emitted == probe
