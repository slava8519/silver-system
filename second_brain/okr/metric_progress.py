"""Combine the scored criteria attached to a single goal or key result."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, Inexact, localcontext
import re
from typing import Any

from ..core.storage import iso_date
from .metric_periods import meets_target
from .okr_core import parse_number


def rounded_progress(value: Decimal, step: Decimal, *, recurring: bool) -> Decimal:
    """Rounding an unfinished, nonzero score must not turn it into zero or completion."""
    rounded = value.quantize(step)
    if rounded not in (0, 100) or not 0 < value < 100:
        return rounded
    if not recurring:
        return value
    # Keep 18 significant digits of the distance from the nearest boundary.
    distance = min(value, 100 - value)
    return value.quantize(Decimal(1).scaleb(distance.adjusted() - 17))


def _bounded(value: object, maximum: int) -> Decimal:
    # Derived decimal shares can have more digits than a user-supplied weight.
    text = str(value)
    if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,600})?", text):
        raise ValueError
    number = Decimal(text)
    if number > maximum:
        raise ValueError
    return number


def _verified(record: object, today: date) -> bool:
    if not isinstance(record, dict):
        return False
    observed = iso_date(record.get("date"))
    source = record.get("source")
    return bool(observed and observed <= today and isinstance(source, dict) and source and not source.get("unavailable"))


def _score(criterion: dict[str, Any], today: date) -> Decimal | None:
    decision = criterion.get("resolution")
    if decision and decision["status"] == "accepted_by_stakeholder":
        return Decimal(100) if _verified(decision, today) else None

    met = criterion.get("met")
    if criterion.get("period") == "month" and type(met) is bool:
        # A quarter-wide verdict is supported by its deciding month or all
        # three completed months. A running value may have the opposite sign.
        evidence = criterion.get("confirmation") or []
        required = 1 if (criterion.get("mode") == "once") == met else 3
        if criterion.get("confirmedMet") is not met or len(evidence) != required:
            return None
        for obs in evidence:
            if not _verified(obs, today) or obs.get("value") is None or meets_target(criterion, obs) is not met:
                return None
        return Decimal(100 if met else 0)

    measured = criterion.get("measurement")
    if not _verified(measured, today) or not measured or type(met) is not bool:
        return None
    score = _bounded(criterion.get("effectiveProgress"), 100)
    if met != (score == 100):
        return None
    baseline = criterion.get("baseline")
    if criterion.get("kind") == "boolean":
        if baseline is not None or measured.get("value") is not met or score not in (0, 100):
            return None
    elif criterion.get("kind") == "numeric":
        if baseline is not None:
            if not _verified(baseline, today) or baseline["date"] > measured["date"]:
                return None
            parse_number(baseline.get("value"))
        actual = Decimal(parse_number(measured.get("value")))
        target = Decimal(parse_number(criterion.get("target")))
        checks = {">=": actual >= target, "<=": actual <= target, "=": actual == target}
        operator = criterion.get("operator")
        if not isinstance(operator, str) or checks.get(operator) is not met:
            return None
    else:
        return None
    return score


def metric_progress(criteria: list[dict[str, Any]]) -> str | None:
    """Return a percentage only when every active, positive-weight criterion is scored.

    Effective weights describe the original KR. A goal can combine subsets of
    several KRs, so normalize the selected raw weights together, or give each
    selected criterion an equal share when none has an explicit weight.
    """
    if not criteria:
        return None
    active = []
    for row in criteria:
        if not isinstance(row, dict) or type(row.get("excludedFromCalculation", False)) is not bool:
            return None
        decision = row.get("resolution")
        if decision is not None:
            if not isinstance(decision, dict) or decision.get("status") not in (
                "accepted_by_stakeholder", "measured", "cancelled",
            ):
                return None
            if decision["status"] == "cancelled":
                continue
        if row.get("excludedFromCalculation"):
            continue
        active.append(row)

    weighted = any(c.get("weight") is not None for c in active)
    today = date.today()
    with localcontext() as ctx:
        ctx.prec = 600
        points = total = Decimal(0)
        try:
            for criterion in active:
                weight = _bounded(criterion.get("weight"), 1) if weighted else Decimal(1)
                if "effectiveWeight" in criterion:
                    share = _bounded(criterion["effectiveWeight"], 1)
                    if (share == 0) != (weight == 0):
                        return None
                if not weight:
                    continue
                score = _score(criterion, today)
                if score is None:
                    return None
                points += weight * score
                total += weight
        except ValueError:
            return None
        if not total:
            return None
        ctx.clear_flags()
        value = points / total
        if ctx.flags[Inexact]:
            value = rounded_progress(value, Decimal("0.000001"), recurring=True)
        return format(value.normalize(), "f")
