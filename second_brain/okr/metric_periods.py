"""Calendar windows and the effective definition of a sourced KR criterion."""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
import re
from typing import Any, Mapping, Sequence

from ..core.api import quarter_of_date
from .contracts import CRITERION_PERIODS

Row = dict[str, Any]
PERIOD_FIELDS = ("period", "mode", "ratio")
DEFINITION_FIELDS = ("unit", "operator", "target", *PERIOD_FIELDS)


def effective_target(definition: Mapping[str, Any], window: str | None) -> Any:
    """Resolve per-month override when present for the observation window."""
    targets = definition.get("monthlyTargets")
    if window and isinstance(targets, Mapping) and window in targets:
        return targets[window]
    return definition.get("target")


def options(kind: str, unit: str | None, target: str | None, *, period: str = "point",
            mode: str = "once", ratio: bool = False) -> Row:
    if period not in CRITERION_PERIODS or mode not in ("once", "every"):
        raise ValueError("Проверьте период метрики и правило подтверждения.")
    if mode == "every" and period != "month":
        raise ValueError("Регулярное подтверждение требует календарного месяца.")
    if (kind == "boolean" and period not in ("point", "check")) or (kind == "numeric" and period == "check"):
        raise ValueError("Проверка результата применяется к условию да/нет.")
    if type(ratio) is not bool or (ratio and (
            unit != "%" or not target or not 0 <= Decimal(target) <= 100 or period not in ("month", "quarter"))):
        raise ValueError("Для доли нужны календарный период, единица % и порог от 0 до 100.")
    return {"period": period, "mode": mode, "ratio": ratio}


def window_key(period: str, day: str) -> str | None:
    if period == "month":
        return day[:7]
    if period == "quarter":
        return quarter_of_date(day if len(day) == 10 else day + "-01")
    return None


def observation_fields(criterion: Mapping[str, Any], day: str) -> Row:
    """Only newly made observations receive definition and period provenance."""
    if criterion.get("period", "point") == "point":
        # Traditional point evidence is reusable across different thresholds.
        return {"unit": criterion.get("unit")}
    window = window_key(criterion["period"], day)
    fields = {k: criterion[k] for k in DEFINITION_FIELDS}
    fields["target"] = effective_target(criterion, window)
    return {**fields, "window": window, "version": len(criterion.get("targetHistory", ())) + 1}


def definition_at(metric: Mapping[str, Any], cutoff: str) -> Row:
    settings: Row = {"period": "point", "mode": "once", "ratio": False}
    settings.update({k: metric[k] for k in (*DEFINITION_FIELDS, "monthlyTargets", "proportional") if k in metric})
    for change in reversed(metric.get("targetHistory", ())):
        if datetime.fromisoformat(change["changedAt"]).astimezone().date().isoformat() <= cutoff:
            break
        for key in (*DEFINITION_FIELDS, "monthlyTargets", "proportional"):
            old = "from" + key[0].upper() + key[1:]
            if old in change:
                if key == "monthlyTargets" and not change[old]:
                    settings.pop("monthlyTargets", None)
                elif key == "proportional" and not change[old]:
                    settings.pop("proportional", None)
                else:
                    settings[key] = change[old]
    return settings


def meets_target(row: Mapping[str, Any], obs: Mapping[str, Any]) -> bool | None:
    if row["kind"] == "boolean":
        return bool(obs["value"])
    obs_window = obs.get("window") or window_key(str(row.get("period", "point")), str(obs["date"]))
    target_raw = effective_target(row, obs_window)
    if target_raw is None or not row.get("operator"):
        return None
    with localcontext() as ctx:
        ctx.prec = 600
        target = Decimal(target_raw)
        value = Decimal(obs["value"])
        if row.get("ratio"):
            value = Decimal(obs["numerator"]) * 100
            target *= Decimal(obs["denominator"])
        return {">=": value >= target, "<=": value <= target, "=": value == target}[row["operator"]]


def period_end(period: str, month: str) -> str:
    year, n = int(month[:4]), int(month[5:])
    if period == "quarter":
        n = (n - 1) // 3 * 3 + 3
    return date(year, n, calendar.monthrange(year, n)[1]).isoformat()


def _period_end(period: str, month: str) -> str:
    return period_end(period, month)


def reading_at(metric: Mapping[str, Any], cutoff: str, month: str, history: Sequence[Mapping[str, Any]]) -> Row:
    definition = definition_at(metric, cutoff)
    period = str(definition["period"])
    window = window_key(period, month)
    target_m = effective_target(definition, window)
    result = {**definition, "window": window, "measurement": None, "status": "missing", "met": None}
    if month > cutoff[:7]:
        return result
    bases = metric.get("baselineHistory") or ([metric["baseline"]] if metric.get("baseline") else [])
    baseline = next((b for b in reversed(bases) if b["date"] <= cutoff and
                     b.get("unit", definition.get("unit")) == definition.get("unit")), None)
    for obs in reversed(history):
        if obs["date"] > cutoff or (window and window_key(period, obs["date"]) != window):
            continue
        if baseline and baseline["date"] > obs["date"]:
            return {**result, "status": "stale"}
        if (obs.get("period", "point") != period or obs.get("window") != window
                or obs.get("unit", definition.get("unit")) != definition.get("unit")
                or obs.get("ratio", False) != definition["ratio"]):
            result["status"] = "incompatible"
            continue
        if (obs.get("source") or {}).get("unavailable"):
            return {**result, "status": "unavailable"}
        if obs.get("value") is None:
            return {**result, "measurement": obs, "status": "noBase"}
        interim = window is not None and cutoff < period_end(period, month)
        return {**result, "measurement": obs, "status": "interim" if interim else "measured",
                "met": None if interim else meets_target({**metric, **definition, "target": target_m}, obs)}
    return result


def _reading(metric: Row, cutoff: str, month: str, history: list[Row]) -> Row:
    return reading_at(metric, cutoff, month, history)


def _calendar_results(
    metric: Row, reading: Row, cutoff: str, month: str, history: list[Row], keep_proof: bool,
) -> Row:
    """A monthly success can settle a once-only target, but cannot fill another month."""
    if month > cutoff[:7]:
        return {"previous": None, "confirmedMet": None, "confirmedWindow": None}
    start = date.fromisoformat(month + "-01")
    previous = None
    if start > date.min:
        end = (start - timedelta(days=1)).isoformat()
        previous = _reading(metric, end, end[:7], history)
        if previous.get("period") != "month":
            previous = None
    months = [f"{start.year:04d}-{m:02d}" for m in range((start.month-1)//3*3+1, start.month)]
    outcomes: list[Row] = []
    for key in months:
        entry = _reading(metric, _period_end("month", key), key, history)
        # A previous definition is evidence, not proof of the new commitment.
        if (any(reading.get(field) != entry.get(field) for field in DEFINITION_FIELDS)
                or (reading.get("monthlyTargets") or None) != (entry.get("monthlyTargets") or None)
                or bool(reading.get("proportional", False)) != bool(entry.get("proportional", False))):
            outcomes.clear()
            continue
        outcomes.append(entry)
    outcomes.append(reading)
    decisive = reading["mode"] == "once"
    deciding = next((item for item in outcomes if item["met"] is decisive), None)
    confirmed = decisive if deciding else None
    # "Every month" can fail early, but cannot succeed before the whole
    # quarter is accounted for. The converse holds for a one-off target.
    if not deciding and len(outcomes) == 3 and all(item["met"] is not None for item in outcomes):
        confirmed = not decisive
    result = {"previous": previous, "confirmedMet": confirmed,
              "confirmedWindow": deciding["window"] if deciding else None}
    if confirmed is not None and keep_proof:
        result["confirmation"] = [item["measurement"] for item in ([deciding] if deciding else outcomes)]
    return result


def metric_window(
    metrics: list[Row], as_of: str, month: str | None = None, *, keep_proof: bool = False,
) -> list[Row]:
    """Read the same dated facts in a chart, report or CLI page, without mutating history."""
    cutoff = min(date.fromisoformat(as_of), date.today()).isoformat()
    key = month if month is not None else as_of[:7]
    if not isinstance(key, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", key) or key.startswith("0000"):
        raise ValueError("Укажите календарный месяц в формате ГГГГ-ММ.")
    result: list[Row] = []
    for metric in metrics:
        history = metric.get("history") or ([metric["measurement"]] if metric.get("measurement") else [])
        # Select the definition in force at the end of the requested month,
        # even when the current definition uses a different period or unit.
        day = min(cutoff, _period_end("month", key))
        if definition_at(metric, day)["period"] == "quarter":
            day = min(cutoff, _period_end("quarter", key))
        reading = _reading(metric, day, key, history)
        confirmation = (_calendar_results(metric, reading, day, key, history, keep_proof) if reading["period"] == "month"
                        else {"previous": None, "confirmedMet": reading["met"]})
        selected = {**metric, **reading, **confirmation}
        if "resultId" in selected:
            # A chart's drill-down follows its cut-off. The complete journal
            # remains available on the KR card, including later corrections.
            selected["history"] = [entry for entry in history if entry["date"] <= day]
            initial = selected.pop("definition", None)
            changes = reversed(metric.get("targetHistory", ()))
            basis = next((entry for entry in changes
                          if datetime.fromisoformat(entry["changedAt"]).astimezone().date().isoformat() <= day), initial)
            if basis:
                fields = ("changedAt", "actor", "ownerConfirmed", "reason", "source")
                selected["targetBasis"] = {k: basis[k] for k in fields if k in basis}
        for field in ("resolution", "baseline"):
            if field not in metric:
                continue
            events = metric.get(field + "History") or ([metric[field]] if metric[field] else [])
            current = next((entry for entry in reversed(events) if entry["date"] <= day), None)
            if field == "resolution":
                if "excluded" in selected and not selected.get("parentExcluded"):
                    selected["excluded"] = bool(current and current["status"] == "cancelled")
                if current and current["status"] == "measured":
                    current = None
            elif current and current.get("unit", reading.get("unit")) != reading.get("unit"):
                current = None
            selected[field] = current
        selected.pop("parentExcluded", None)
        result.append(selected)
    return result
