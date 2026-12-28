"""Compact MCP transformers for v2.1 KR kinds, monthly series, quarter trends, and displayNote."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .mcp_excerpts import compact_source


def compact_reading(reading: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(reading, Mapping):
        return None
    out: dict[str, Any] = {
        k: reading[k]
        for k in ("value", "date", "displayNote", "numerator", "denominator")
        if k in reading and reading[k] is not None
    }
    if reading.get("source"):
        out["source"] = compact_source(reading["source"])
    return out


def compact_trend_point(point: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        k: point[k]
        for k in ("month", "value", "date", "met", "displayNote", "unavailable")
        if k in point and point[k] is not None
    }
    if point.get("source"):
        out["source"] = compact_source(point["source"])
    return out


def compact_delivery_metric(metric: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "id", "resultId", "title", "shortLabel", "kind", "operator", "unit", "target",
        "acceptedOn", "period", "mode", "status", "window", "ratio", "proportional",
        "met", "confirmedMet", "confirmedWindow", "weight", "ownerKey",
    )
    out: dict[str, Any] = {k: metric[k] for k in keys if k in metric and metric[k] is not None}
    if "measurement" in metric:
        out["measurement"] = compact_reading(metric["measurement"])
    if "trend" in metric and metric["trend"] is not None:
        out["trend"] = [compact_trend_point(p) for p in metric["trend"]]
    return out


def compact_month_series(series: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    crit_keys = (
        "id", "title", "shortLabel", "kind", "unit", "operator", "target", "baseTarget",
        "hasMonthOverride", "weight", "ratio", "proportional", "state", "met", "score", "acceptedOn",
    )
    out: list[dict[str, Any]] = []
    for entry in series:
        criteria: list[dict[str, Any]] = []
        for crit in entry.get("criteria") or ():
            item: dict[str, Any] = {k: crit[k] for k in crit_keys if k in crit}
            if "measurement" in crit:
                item["measurement"] = compact_reading(crit["measurement"])
            if "resolution" in crit:
                res = crit["resolution"]
                item["resolution"] = (
                    {k: res[k] for k in ("status", "date") if k in res}
                    if isinstance(res, Mapping) else None
                )
            criteria.append(item)
        row: dict[str, Any] = {
            k: entry[k]
            for k in ("month", "state", "monthScore", "closed", "needsReview")
            if k in entry
        }
        row["criteria"] = criteria
        out.append(row)
    return out


def compact_kr_v21_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        k: row[k]
        for k in ("krKind", "layoutBand", "weight", "closedMonths")
        if k in row and row[k] is not None
    }
    if "monthSeries" in row and row["monthSeries"] is not None:
        out["monthSeries"] = compact_month_series(row["monthSeries"])
    if "quarterMetrics" in row and row["quarterMetrics"] is not None:
        out["quarterMetrics"] = [compact_delivery_metric(m) for m in row["quarterMetrics"]]
    return out
