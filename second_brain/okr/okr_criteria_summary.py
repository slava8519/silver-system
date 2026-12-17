"""Resolve evidence and compute the current per-criterion and aggregate result."""

from __future__ import annotations

from decimal import Decimal, Inexact, localcontext
from pathlib import Path
from typing import Any, Mapping

from ..core import evidence, storage
from .metric_progress import rounded_progress
from .okr_core import effective_history, latest_observation
from .okr_criteria_events import read_criteria


def _plain(value: Decimal) -> str:
    result = format(value, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result


def _share(weight: str | int, total: Decimal | int) -> str:
    with localcontext() as ctx:
        ctx.prec = 600
        ctx.clear_flags()
        value = Decimal(weight) / Decimal(total)
        if ctx.flags[Inexact]:
            ctx.prec = 18
            value = +value
        return _plain(value)


def assign_criterion_shares(criteria: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize shares within this set only, which can span several KRs for an objective."""
    active = [c for c in criteria if not c.get("excludedFromCalculation")]
    for row in criteria:
        row["effectiveWeight"] = "0" if row.get("excludedFromCalculation") else None
    if not any(c.get("weight") is not None for c in active):
        for row in active:
            row["effectiveWeight"] = _share(1, len(active))
    elif all(c.get("weight") is not None for c in active):
        with localcontext() as ctx:
            ctx.prec = 600
            total = sum((Decimal(c["weight"]) for c in active), Decimal(0))
        if total > 0:
            for row in active:
                row["effectiveWeight"] = _share(row["weight"], total)
    return active


def _factual_progress(
    criterion: Mapping[str, Any], measure: Mapping[str, Any] | None, baseline: Mapping[str, Any] | None,
) -> str | None:
    if not measure or measure["source"].get("unavailable"):
        return None
    if baseline and measure["date"] < baseline["date"]:
        return None
    if criterion["kind"] == "boolean":
        return "100" if measure["value"] is True else "0"
    target_raw = criterion.get("target")
    if target_raw is None:
        return None
    actual = Decimal(measure["value"])
    target = Decimal(target_raw)
    op = criterion["operator"]
    with localcontext() as ctx:
        ctx.prec = 600
        ctx.clear_flags()
        ratio = None
        if op == ">=":
            if baseline and Decimal(target) > Decimal(baseline["value"]):
                base = Decimal(baseline["value"])
                ratio = (actual - base) * Decimal(100) / (target - base)
            elif target > 0:
                ratio = actual * Decimal(100) / target
            elif actual >= target:
                return "100"
        elif op == "<=":
            if baseline and Decimal(baseline["value"]) > target:
                base = Decimal(baseline["value"])
                ratio = (base - actual) * Decimal(100) / (base - target)
            elif actual <= target:
                return "100"
        elif op == "=":
            return "100" if actual == target else None
        if ratio is None:
            return None
        if ratio <= 0:
            return "0"
        if ratio >= 100:
            return "100"
        return _plain(rounded_progress(ratio, Decimal("0.01"), recurring=ctx.flags[Inexact]))


def _resolve(root: Path, observation: Mapping[str, Any]) -> dict[str, Any]:
    source: Mapping[str, Any]
    try:
        source = evidence.resolve_source(root, observation["source"])
    except (ValueError, OSError):
        source = {**observation["source"], "unavailable": True}
    return {**observation, "source": source}


def _resolve_resolution(root: Path, entry: Mapping[str, Any]) -> dict[str, Any]:
    src = entry.get("source")
    if src is None:
        return dict(entry)
    resolved: Mapping[str, Any]
    try:
        resolved = evidence.resolve_source(root, src, allow_originals=True)
    except (ValueError, OSError):
        resolved = {**src, "unavailable": True}
    return {**entry, "source": resolved}


def summarize(
    root: Path, record: Mapping[str, Any], metric_history: list[dict[str, Any]], detailed: bool,
    *, include_history: bool = False,
) -> dict[str, Any]:
    criteria, _ = read_criteria(record, root=root)
    result = []
    for c in criteria.values():
        c.pop("requestHash")
        for key in ("history", "baselineHistory"):
            if key == "history" and c["primary"]:
                c[key] = metric_history
            else:
                ordered = sorted(c[key], key=lambda row: row["date"])
                if not detailed:
                    if include_history:
                        ordered = effective_history(ordered)
                    else:
                        latest = latest_observation(ordered)
                        ordered = [latest] if latest else []
                c[key] = [_resolve(root, obs) for obs in ordered]
        if c["primary"]:
            c["target"] = record.get("target")
            if c["unit"] != record["unit"]:
                raise storage.ConflictError("Единица основной метрики и её критерия расходятся.")
        measure = c["measurement"] = latest_observation(c["history"])
        c["baseline"] = latest_observation(c["baselineHistory"])
        c["met"] = None
        after_baseline = not c["baseline"] or measure and measure["date"] >= c["baseline"]["date"]
        if measure and after_baseline and not measure["source"].get("unavailable"):
            if c["kind"] == "boolean":
                c["met"] = measure["value"]
            elif c["target"] is not None:
                actual, target = Decimal(measure["value"]), Decimal(c["target"])
                c["met"] = {"<=": actual <= target, ">=": actual >= target, "=": actual == target}[c["operator"]]
        c["factualProgress"] = _factual_progress(c, measure, c["baseline"])
        resolutions = c.get("resolutionHistory", [])
        if not detailed:
            resolutions = effective_history(resolutions)
        res_hist = [_resolve_resolution(root, r) for r in resolutions]
        latest_res = latest_observation(res_hist)
        if latest_res and latest_res["status"] == "measured":
            c["resolution"] = None
        else:
            c["resolution"] = latest_res
        if c["resolution"] and c["resolution"]["status"] == "accepted_by_stakeholder":
            c["met"] = True
            c["excludedFromCalculation"] = False
            c["effectiveProgress"] = "100"
        elif c["resolution"] and c["resolution"]["status"] == "cancelled":
            c["met"] = None
            c["excludedFromCalculation"] = True
            c["effectiveProgress"] = None
        else:
            c["excludedFromCalculation"] = False
            c["effectiveProgress"] = "100" if c["met"] is True else c["factualProgress"]
        if detailed or include_history:
            c["resolutionHistory"] = res_hist
        else:
            for key in ("history", "baselineHistory", "targetHistory", "resolutionHistory"):
                c.pop(key, None)
        result.append(c)

    # Compute effective weights across active (non-cancelled) criteria so active sum = 1.
    active = assign_criterion_shares(result)

    values = [c["met"] for c in active]
    if record.get("target") is not None and not any(c["primary"] for c in result):
        # A pre-existing numeric target has no direction of comparison yet.
        values.append(None)
    summary = {
        "activeCount": len(active),
        "cancelledCount": len(result) - len(active),
        "acceptedCount": sum(
            1 for c in active if c.get("resolution") and c["resolution"]["status"] == "accepted_by_stakeholder"
        ),
        "metCount": sum(1 for c in active if c["met"] is True),
        "criterionWeights": {c["id"]: c.get("effectiveWeight") for c in result},
    }
    return {
        "criteria": result,
        "criteriaMet": all(values) if values and None not in values else None,
        "criteriaSummary": summary,
    }
