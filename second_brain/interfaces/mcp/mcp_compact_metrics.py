"""Compact MCP transformers for v2.1 KR kinds, monthly series, quarter trends, and displayNote."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .. import projections
from .mcp_excerpts import compact_source


def compact_reading(reading: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return projections.compact_reading(reading, compact_source_fn=compact_source)


def compact_trend_point(point: Mapping[str, Any]) -> dict[str, Any]:
    return projections.compact_trend_point(point, compact_source_fn=compact_source)


def compact_delivery_metric(metric: Mapping[str, Any]) -> dict[str, Any]:
    return projections.compact_delivery_metric(metric, compact_source_fn=compact_source)


def compact_month_series(series: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return projections.compact_month_series(series, compact_source_fn=compact_source)


def compact_kr_v21_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    return projections.compact_kr_v21_fields(row, compact_source_fn=compact_source)
