"""v2.1 delivery report metrics, monthSeries, quarterMetrics trend, and planOrder sorting."""

from __future__ import annotations

import calendar
import re
from typing import Any, Mapping, Sequence, cast

from ..core import storage
from ..okr.api import (
    definition_at,
    effective_kr_kind,
    evaluate_monthly_metric,
    meets_target,
    period_end,
    sort_plan_board,
)
from .delivery_types import DeliveryGoal, DeliveryMetric

_PERIOD_RE = re.compile(r"(?!0000)(\d{4})-Q([1-4])")


def plan_bounds(period_or_plan: str | Mapping[str, Any] | None) -> tuple[str | None, str | None, str | None]:
    """Resolve (period, start, end) from explicit plan fields or quarter period."""
    raw_period = period_or_plan.get("period") if isinstance(period_or_plan, Mapping) else period_or_plan
    period: str | None = None
    q_start: str | None = None
    q_end: str | None = None
    if isinstance(raw_period, str):
        match = _PERIOD_RE.fullmatch(raw_period.strip())
        if match:
            period = match[0]
            year, number = int(match[1]), int(match[2])
            start_month = number * 3 - 2
            end_month = number * 3
            last_day = calendar.monthrange(year, end_month)[1]
            q_start = f"{year:04d}-{start_month:02d}-01"
            q_end = f"{year:04d}-{end_month:02d}-{last_day:02d}"
    if not isinstance(period_or_plan, Mapping):
        return period, q_start, q_end

    raw_start = period_or_plan.get("start")
    raw_end = period_or_plan.get("end")
    s_date = storage.iso_date(raw_start) if isinstance(raw_start, str) else None
    e_date = storage.iso_date(raw_end) if isinstance(raw_end, str) else None
    valid_start = s_date.isoformat() if s_date is not None else None
    valid_end = e_date.isoformat() if e_date is not None else None
    eff_start = valid_start or q_start
    eff_end = valid_end or q_end
    if eff_start is not None and eff_end is not None and eff_start > eff_end:
        return period, q_start, q_end
    return period, eff_start, eff_end


def plan_day(period_or_plan: str | Mapping[str, Any] | None, today: str) -> str:
    """Clamp today to explicit plan start/end bounds or period quarter bounds."""
    if isinstance(period_or_plan, Mapping):
        raw_start = period_or_plan.get("start")
        raw_end = period_or_plan.get("end")
        s_date = storage.iso_date(raw_start) if isinstance(raw_start, str) else None
        e_date = storage.iso_date(raw_end) if isinstance(raw_end, str) else None
        if s_date is not None and e_date is not None:
            s_str, e_str = s_date.isoformat(), e_date.isoformat()
            if s_str <= e_str:
                return min(max(today, s_str), e_str)
    _, eff_start, eff_end = plan_bounds(period_or_plan)
    if eff_start is not None and eff_end is not None and eff_start <= eff_end:
        return min(max(today, eff_start), eff_end)
    return today


def kr_layout_band(kr_kind: str, delivery_month: str | None) -> str:
    """Map krKind and placement to the 4-level report layout band."""
    if kr_kind == "monthly_metric":
        return "monthly_metrics"
    if kr_kind == "quarterly_metric":
        return "quarterly_metrics"
    return "month_grid" if delivery_month is not None else "unscheduled"


def build_month_series(
    kr: Mapping[str, Any],
    raw_metrics: Sequence[Mapping[str, Any]],
    months: list[str],
    cutoff: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compute closedMonths and enriched 3-month monthSeries for a monthly_metric KR."""
    normalized: list[dict[str, Any]] = []
    raw_by_id: dict[str, Mapping[str, Any]] = {}
    for item in raw_metrics:
        row = dict(item)
        if "criterionWeight" in row:
            row["weight"] = row["criterionWeight"]
        normalized.append(row)
        if isinstance(row.get("id"), str):
            raw_by_id[row["id"]] = row

    evaluated = evaluate_monthly_metric(kr, normalized, quarter_months=months, cutoff=cutoff)
    month_series: list[dict[str, Any]] = []
    for month_entry in evaluated["monthSeries"]:
        month = str(month_entry["month"])
        end_m = period_end("month", month)
        enriched_criteria: list[dict[str, Any]] = []
        for crit in month_entry.get("criteria", ()):
            raw = raw_by_id.get(str(crit.get("id")), {})
            defn = definition_at(raw, end_m) if raw else {}
            monthly_targets = defn.get("monthlyTargets")
            item = dict(crit)
            item["kind"] = raw.get("kind", "numeric")
            item["baseTarget"] = defn.get("target") if raw else item.get("target")
            item["hasMonthOverride"] = bool(isinstance(monthly_targets, Mapping) and month in monthly_targets)
            res = item.get("resolution")
            if (
                isinstance(res, Mapping)
                and res.get("status") == "accepted_by_stakeholder"
                and str(res.get("date") or "")[:7] == month
                and isinstance(res.get("source"), Mapping)
                and res["source"]
                and not res["source"].get("unavailable")
            ):
                item["acceptedOn"] = res.get("date")
            else:
                item["acceptedOn"] = None
            reading = item.get("measurement")
            if isinstance(reading, Mapping) and reading.get("source") and "sources" not in reading:
                item["measurement"] = {**reading, "sources": [reading["source"]]}
            enriched_criteria.append(item)
        month_series.append({**month_entry, "criteria": enriched_criteria})
    return dict(evaluated["closedMonths"]), month_series


def quarter_trend(
    metric: Mapping[str, Any],
    months: Sequence[str],
    cutoff: str,
) -> list[dict[str, Any]]:
    """Group valid observations inside the quarter by month (latest valid per month)."""
    if not months:
        return []
    q_months = set(months)
    defn = definition_at(metric, cutoff)
    period = str(defn.get("period", "point"))
    first_month = months[0]
    q_window = f"{first_month[:4]}-Q{(int(first_month[5:7]) - 1) // 3 + 1}"
    bases = metric.get("baselineHistory") or ([metric["baseline"]] if metric.get("baseline") else [])
    baseline = next(
        (
            b for b in reversed(sorted(bases, key=lambda row: str(row.get("date", ""))))
            if str(b.get("date", "")) <= cutoff and b.get("unit", defn.get("unit")) == defn.get("unit")
        ),
        None,
    )
    raw_hist = metric.get("history") or ([metric["measurement"]] if metric.get("measurement") else [])
    history = sorted(raw_hist, key=lambda row: str(row.get("date", "")))
    by_month: dict[str, dict[str, Any]] = {}
    for obs in history:
        if not isinstance(obs, Mapping):
            continue
        obs_day = obs.get("date")
        if not isinstance(obs_day, str) or obs_day > cutoff or obs_day[:7] not in q_months:
            continue
        src = obs.get("source")
        if isinstance(src, Mapping) and src.get("unavailable"):
            continue
        if obs.get("value") is None:
            continue
        if baseline and obs_day < str(baseline["date"]):
            continue
        if (
            obs.get("period", "point") != period
            or obs.get("unit", defn.get("unit")) != defn.get("unit")
            or bool(obs.get("ratio", False)) != bool(defn.get("ratio", False))
        ):
            continue
        if period == "quarter" and obs.get("window") != q_window:
            continue
        month_key = obs_day[:7]
        met = meets_target({**metric, **defn}, obs)
        point: dict[str, Any] = {
            "month": month_key,
            "value": obs["value"],
            "date": obs_day,
            "met": met,
        }
        if "displayNote" in obs and obs["displayNote"] is not None:
            point["displayNote"] = obs["displayNote"]
        if src:
            point["source"] = src
        by_month[month_key] = point
    return [by_month[m] for m in months if m in by_month]


def build_quarter_metrics(
    kr_metrics: Sequence[DeliveryMetric],
    raw_metrics: Sequence[Mapping[str, Any]],
    months: Sequence[str],
    cutoff: str,
) -> list[DeliveryMetric]:
    """Attach proportional flag and monthly quarter trend[] to quarterly_metric rows."""
    raw_map = {
        (str(m["resultId"]), "primary" if m.get("primary") else str(m["id"])): m
        for m in raw_metrics
    }
    out: list[DeliveryMetric] = []
    for item in kr_metrics:
        key = (str(item["resultId"]), "primary" if item.get("primary") else str(item["id"]))
        raw = raw_map.get(key)
        defn = definition_at(raw, cutoff) if raw else {}
        proportional = bool(defn.get("proportional", item.get("proportional", False)))
        trend = quarter_trend(raw or item, months, cutoff)
        out.append(cast(DeliveryMetric, {**item, "proportional": proportional, "trend": trend}))
    return out


def goal_objective_metrics(
    goal_id: str,
    kr_metrics_list: Sequence[Sequence[DeliveryMetric]],
) -> list[DeliveryMetric]:
    """Collect objective-level observable metrics (owner == objective) with weight='0'."""
    owner_key = "objective/" + goal_id
    out: list[DeliveryMetric] = []
    for metrics in kr_metrics_list:
        for metric in metrics:
            if metric.get("ownerKey") == owner_key:
                out.append(cast(DeliveryMetric, {**metric, "weight": "0"}))
    return out


def sort_delivery_objectives(
    goals: Sequence[DeliveryGoal],
    plan_order: Mapping[str, Any] | None,
) -> list[DeliveryGoal]:
    """Sort objectives and results by planOrder + krKind band when planOrder is present."""
    if not isinstance(plan_order, Mapping):
        return list(goals)
    if not plan_order.get("objectiveOrder") and not plan_order.get("resultOrder"):
        return list(goals)
    sorted_rows = sort_plan_board(
        [dict(g) for g in goals],
        plan_order,
        effective_kind_fn=effective_kr_kind,
    )
    return cast(list[DeliveryGoal], sorted_rows)
