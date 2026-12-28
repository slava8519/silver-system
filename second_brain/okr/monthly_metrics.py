"""Monthly metric classification (`effective_kr_kind`) and 3-month quarter scoring."""

from __future__ import annotations

from decimal import Decimal, Inexact, localcontext
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from ..core import storage
from .metric_periods import definition_at, effective_target, period_end, reading_at
from .metric_progress import rounded_progress
from .okr_core import observation_reference, parse_key_result, protect_evidence_text, read_ledger
from .okr_criteria_events import read_criteria
from .okr_criteria_summary import factual_progress

_PERIOD_RE = re.compile(r"(?!0000)(\d{4})-Q([1-4])")
_LACK_READING_PRIORITY = ("stale", "incompatible", "noBase", "missing")


def _plain_decimal(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _is_cancelled(criterion: Mapping[str, Any], *, cutoff: str | None = None) -> bool:
    if cutoff is not None:
        res_raw = criterion.get("resolutionHistory") or ([criterion["resolution"]] if criterion.get("resolution") else [])
        if res_raw:
            res_sorted = sorted(res_raw, key=lambda row: row["date"])
            res_at_c = next((row for row in reversed(res_sorted) if row["date"] <= cutoff), None)
            return bool(res_at_c and res_at_c.get("status") == "cancelled")
        return bool(criterion.get("excludedFromCalculation"))
    if criterion.get("excludedFromCalculation"):
        return True
    res = criterion.get("resolution")
    if isinstance(res, Mapping) and res.get("status") == "cancelled":
        return True
    res_hist = criterion.get("resolutionHistory")
    if isinstance(res_hist, Sequence) and res_hist:
        last = res_hist[-1]
        if isinstance(last, Mapping) and last.get("status") == "cancelled":
            return True
    return False


def _month_resolution(res: Mapping[str, Any] | None, month: str) -> Mapping[str, Any] | None:
    if not res:
        return None
    status = res.get("status")
    if status == "measured":
        return None
    if status == "accepted_by_stakeholder" and str(res.get("date", ""))[:7] != month:
        return None
    return res


def effective_kr_kind(
    outcome: Mapping[str, Any] | None,
    criteria: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    kr: Mapping[str, Any] | None = None,
) -> str:
    """Deterministically classify a KR into monthly_metric, quarterly_metric, or deadline."""
    items = list(criteria.values()) if isinstance(criteria, Mapping) else list(criteria or ())
    active = [c for c in items if isinstance(c, Mapping) and not _is_cancelled(c)]
    mode = outcome.get("mode") if isinstance(outcome, Mapping) and outcome else None
    if mode in ("monthly_metric", "quarterly_metric", "deadline"):
        return str(mode)
    if mode == "metric":
        if any(c.get("period") == "month" and c.get("mode") == "every" for c in active):
            return "monthly_metric"
        return "quarterly_metric"
    if kr is not None and kr.get("krKind") in ("deadline", "monthly_metric", "quarterly_metric"):
        return str(kr["krKind"])
    has_due = bool(isinstance(outcome, Mapping) and (outcome.get("due") or outcome.get("dueMonth")))
    if any(c.get("period") == "month" and c.get("mode") == "every" for c in active):
        return "monthly_metric"
    if not has_due and ((kr is not None and kr.get("unit") is not None) or any(c.get("kind") == "numeric" for c in active)):
        return "quarterly_metric"
    return "deadline"


def quarter_months(plan: Mapping[str, Any] | str | None, cutoff: str) -> list[str]:
    """Resolve the 3 calendar months [M1, M2, M3] for a plan or fallback to cutoff's quarter."""
    period = plan.get("period") if isinstance(plan, Mapping) else plan
    match = _PERIOD_RE.fullmatch(period.strip()) if isinstance(period, str) else None
    if match:
        year, quarter = int(match[1]), int(match[2])
    elif isinstance(plan, Mapping) and storage.iso_date(plan.get("start")):
        start = str(plan["start"])
        year, quarter = int(start[:4]), (int(start[5:7]) - 1) // 3 + 1
    else:
        year, quarter = int(cutoff[:4]), (int(cutoff[5:7]) - 1) // 3 + 1
    return [f"{year:04d}-{(quarter - 1) * 3 + offset:02d}" for offset in range(1, 4)]


def load_kr_criteria(root: Path, kr: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Load full criterion histories for a KR when compact board summary omitted them."""
    if not kr.get("path"):
        return [dict(c) for c in kr.get("criteria", ()) if isinstance(c, Mapping) and c.get("id")]
    path = storage.inside_vault(root, str(kr["path"]))
    record, _ = parse_key_result(path, path.read_bytes())
    criteria_map, _ = read_criteria(record, root=root)
    ledger_rows, _ = read_ledger(record, root=root)
    primary_history = sorted((row for _, row in reversed(ledger_rows)), key=lambda row: row["date"])
    records: dict[Path, Any] = {}
    resolved: list[dict[str, Any]] = []
    for raw in criteria_map.values():
        c = dict(raw)
        c.pop("requestHash", None)
        if c.get("primary"):
            c["history"] = [
                protect_evidence_text({**row, "source": observation_reference(root, row["source"], records=records)})
                if row.get("source") is not None else dict(row)
                for row in primary_history
            ]
            c["target"] = record.get("target")
        else:
            c["history"] = [
                protect_evidence_text({**row, "source": observation_reference(root, row["source"], records=records)})
                if row.get("source") is not None else dict(row)
                for row in sorted(c.get("history", ()), key=lambda row: row["date"])
            ]
        c["baselineHistory"] = [
            protect_evidence_text({**row, "source": observation_reference(root, row["source"], records=records)})
            if row.get("source") is not None else dict(row)
            for row in sorted(c.get("baselineHistory", ()), key=lambda row: row["date"])
        ]
        c["resolutionHistory"] = [
            protect_evidence_text({**row, "source": observation_reference(root, row["source"], records=records)})
            if row.get("source") is not None else dict(row)
            for row in sorted(c.get("resolutionHistory", ()), key=lambda row: row["date"])
        ]
        resolved.append(c)
    return resolved


def _score_criterion_in_closed_month(
    criterion: Mapping[str, Any], month: str, day: str, end_m: str,
) -> dict[str, Any] | None:
    defn = definition_at(criterion, end_m)
    res_raw = criterion.get("resolutionHistory") or ([criterion["resolution"]] if criterion.get("resolution") else [])
    res_hist = sorted(res_raw, key=lambda row: row["date"])
    res_at_m = next((row for row in reversed(res_hist) if row["date"] <= day), None)
    if res_at_m and res_at_m.get("status") == "cancelled":
        return None
    target_m = effective_target(defn, month)
    base_info: dict[str, Any] = {
        "id": criterion["id"],
        "title": criterion.get("title"),
        "unit": defn.get("unit"),
        "operator": defn.get("operator"),
        "target": target_m,
        "weight": criterion.get("weight"),
        "ratio": bool(defn.get("ratio", False)),
        "proportional": bool(defn.get("proportional", False)),
    }
    if criterion.get("shortLabel"):
        base_info["shortLabel"] = criterion["shortLabel"]
    if res_at_m and res_at_m.get("status") == "accepted_by_stakeholder" and res_at_m["date"][:7] == month:
        src = res_at_m.get("source")
        if not isinstance(src, Mapping) or not src or src.get("unavailable"):
            return {**base_info, "state": "unavailable", "met": None, "score": None,
                    "measurement": None, "resolution": res_at_m}
        return {**base_info, "state": "met", "met": True, "score": Decimal(100),
                "measurement": None, "resolution": res_at_m}

    raw_hist = criterion.get("history") or ([criterion["measurement"]] if criterion.get("measurement") else [])
    history = sorted(raw_hist, key=lambda row: row["date"])
    reading = reading_at(criterion, day, month, history)
    status = str(reading["status"])
    obs = reading.get("measurement")
    if status == "unavailable":
        return {**base_info, "state": "unavailable", "met": None, "score": None,
                "measurement": obs, "resolution": _month_resolution(res_at_m, month)}
    if status == "measured":
        met = reading.get("met")
        if met is True:
            score: Decimal | None = Decimal(100)
            c_state = "met"
        elif met is False:
            c_state = "missed"
            if defn.get("proportional"):
                bases = criterion.get("baselineHistory") or ([criterion["baseline"]] if criterion.get("baseline") else [])
                baseline = next(
                    (b for b in reversed(sorted(bases, key=lambda item: item["date"]))
                     if b["date"] <= day and b.get("unit", defn.get("unit")) == defn.get("unit")),
                    None,
                )
                fp = factual_progress({**criterion, **defn, "target": target_m}, obs, baseline)
                score = Decimal(fp) if fp is not None else Decimal(0)
            else:
                score = Decimal(0)
        else:
            score = None
            c_state = "missing"
        return {**base_info, "state": c_state, "met": met, "score": score, "measurement": obs,
                "resolution": _month_resolution(res_at_m, month)}

    return {**base_info, "state": status, "met": False, "score": Decimal(0), "measurement": obs,
            "resolution": _month_resolution(res_at_m, month)}


def _evaluate_interim_month(
    criteria: Sequence[Mapping[str, Any]], month: str, cutoff: str,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    states: set[str] = set()
    needs_review = False
    for criterion in criteria:
        defn = definition_at(criterion, cutoff)
        res_raw = criterion.get("resolutionHistory") or ([criterion["resolution"]] if criterion.get("resolution") else [])
        res_hist = sorted(res_raw, key=lambda row: row["date"])
        res_at_c = next((row for row in reversed(res_hist) if row["date"] <= cutoff), None)
        if res_at_c and res_at_c.get("status") == "cancelled":
            continue
        raw_hist = criterion.get("history") or ([criterion["measurement"]] if criterion.get("measurement") else [])
        history = sorted(raw_hist, key=lambda row: row["date"])
        reading = reading_at(criterion, cutoff, month, history)
        c_state = "interim" if reading["status"] in ("missing", "interim") else str(reading["status"])
        if res_at_c and res_at_c.get("status") == "accepted_by_stakeholder" and res_at_c["date"][:7] == month:
            src = res_at_c.get("source")
            if not isinstance(src, Mapping) or not src or src.get("unavailable"):
                c_state = "unavailable"
        if c_state == "unavailable":
            weight = criterion.get("weight")
            if weight is None or Decimal(str(weight)) > 0:
                needs_review = True
        states.add(c_state)
        rows.append({
            "id": criterion["id"],
            "title": criterion.get("title"),
            **({"shortLabel": criterion["shortLabel"]} if criterion.get("shortLabel") else {}),
            "unit": defn.get("unit"),
            "operator": defn.get("operator"),
            "target": effective_target(defn, month),
            "weight": criterion.get("weight"),
            "ratio": bool(defn.get("ratio", False)),
            "proportional": bool(defn.get("proportional", False)),
            "state": c_state,
            "met": None,
            "score": None,
            "measurement": reading.get("measurement"),
            "resolution": _month_resolution(res_at_c, month),
        })
    month_state = "interim"
    for candidate in ("unavailable", "stale", "incompatible", "noBase"):
        if candidate in states:
            month_state = candidate
            break
    return {
        "month": month, "state": month_state, "monthScore": None,
        "closed": False, "needsReview": needs_review, "criteria": rows,
    }


def _evaluate_future_month(criteria: Sequence[Mapping[str, Any]], month: str, cutoff: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for criterion in criteria:
        if _is_cancelled(criterion, cutoff=cutoff):
            continue
        defn = definition_at(criterion, cutoff)
        rows.append({
            "id": criterion["id"],
            "title": criterion.get("title"),
            **({"shortLabel": criterion["shortLabel"]} if criterion.get("shortLabel") else {}),
            "unit": defn.get("unit"),
            "operator": defn.get("operator"),
            "target": effective_target(defn, month),
            "weight": criterion.get("weight"),
            "ratio": bool(defn.get("ratio", False)),
            "proportional": bool(defn.get("proportional", False)),
            "state": "future",
            "met": None,
            "score": None,
            "measurement": None,
            "resolution": None,
        })
    return {
        "month": month, "state": "future", "monthScore": None,
        "closed": False, "needsReview": False, "criteria": rows,
    }


def _evaluate_closed_month(
    criteria: Sequence[Mapping[str, Any]], month: str, cutoff: str,
) -> tuple[dict[str, Any], Decimal | None]:
    end_m = period_end("month", month)
    day = min(cutoff, end_m)
    items = [
        item for criterion in criteria
        if (item := _score_criterion_in_closed_month(criterion, month, day, end_m)) is not None
    ]
    weighted = any(item["weight"] is not None for item in items)
    complete_weights = bool(items) and (not weighted or all(item["weight"] is not None for item in items))
    total_weight = Decimal(0)
    if complete_weights:
        with localcontext() as ctx:
            ctx.prec = 600
            for item in items:
                w = Decimal(str(item["weight"])) if weighted else Decimal(1)
                item["weightDec"] = w
                total_weight += w
    serialized_criteria = [
        {k: (_plain_decimal(v) if k == "score" and isinstance(v, Decimal) else v)
         for k, v in item.items() if k != "weightDec"}
        for item in items
    ]
    if not items or not complete_weights or total_weight <= 0:
        return {
            "month": month, "state": "missing", "monthScore": None,
            "closed": True, "needsReview": False, "criteria": serialized_criteria,
        }, None

    pos_items = [item for item in items if item["weightDec"] > 0]
    if any(item["score"] is None for item in pos_items):
        unavail = any(item["state"] == "unavailable" and item["score"] is None for item in pos_items)
        return {
            "month": month, "state": "unavailable" if unavail else "missing", "monthScore": None,
            "closed": True, "needsReview": unavail, "criteria": serialized_criteria,
        }, None

    with localcontext() as ctx:
        ctx.prec = 600
        total_points = sum((item["weightDec"] * item["score"] for item in pos_items), Decimal(0))
        ctx.clear_flags()
        exact = total_points / total_weight
        rounded = rounded_progress(exact, Decimal("0.000001"), recurring=True) if ctx.flags[Inexact] else exact
        month_score_str = _plain_decimal(rounded)

    if all(item["met"] is True for item in items):
        month_state = "met"
    elif all(item["state"] in _LACK_READING_PRIORITY for item in items):
        present_states = {item["state"] for item in items}
        month_state = next(s for s in _LACK_READING_PRIORITY if s in present_states)
    else:
        month_state = "missed"
    return {
        "month": month, "state": month_state, "monthScore": month_score_str,
        "closed": True, "needsReview": False, "criteria": serialized_criteria,
    }, exact


def _kr_start_month(kr: Mapping[str, Any] | None) -> str | None:
    if not isinstance(kr, Mapping):
        return None
    outcome = kr.get("outcome")
    raw_start = outcome.get("start") if isinstance(outcome, Mapping) else None
    if raw_start is None:
        raw_start = kr.get("start")
    if isinstance(raw_start, str) and storage.iso_date(raw_start) is not None:
        return raw_start[:7]
    return None


def evaluate_monthly_metric(
    kr: Mapping[str, Any],
    criteria: Sequence[Mapping[str, Any]],
    *,
    quarter_months: Sequence[str],
    cutoff: str,
) -> dict[str, Any]:
    """Classify and score a monthly_metric KR across the active months of its quarter."""
    start_month = _kr_start_month(kr)
    real_criteria = [c for c in criteria if isinstance(c, Mapping) and c.get("id")]
    month_series: list[dict[str, Any]] = []
    closed_exact: list[Decimal] = []
    any_closed_missing_score = False
    for month in quarter_months:
        if start_month is not None and month < start_month:
            month_series.append({
                "month": month, "state": "inactive", "monthScore": None,
                "closed": False, "needsReview": False, "criteria": [],
            })
            continue
        end_m = period_end("month", month)
        if month > cutoff[:7]:
            month_series.append(_evaluate_future_month(real_criteria, month, cutoff))
        elif month == cutoff[:7] and cutoff < end_m:
            month_series.append(_evaluate_interim_month(real_criteria, month, cutoff))
        else:
            entry, exact = _evaluate_closed_month(real_criteria, month, cutoff)
            month_series.append(entry)
            if exact is None:
                any_closed_missing_score = True
            else:
                closed_exact.append(exact)

    active_months = [m for m in month_series if m["state"] != "inactive"]
    active_total = len(active_months) if active_months else len(quarter_months)
    closed = [m for m in active_months if m["closed"]]
    k = len(closed)
    closed_months = {
        "met": sum(1 for m in closed if m["state"] == "met"),
        "totalClosed": k,
        "totalQuarter": active_total,
    }
    if k == 0 or any_closed_missing_score:
        return {
            "value": None,
            "status": "incomplete",
            "hasEstimates": False,
            "readinessBasis": "monthlyMetricPlanned",
            "closedMonths": closed_months,
            "monthSeries": month_series,
            "needsReview": any(m["needsReview"] for m in month_series),
        }

    with localcontext() as ctx:
        ctx.prec = 600
        ctx.clear_flags()
        mean = sum(closed_exact, Decimal(0)) / Decimal(k)
        if ctx.flags[Inexact]:
            mean = rounded_progress(mean, Decimal("0.000001"), recurring=True)
        value_str = _plain_decimal(mean)

    return {
        "value": value_str,
        "status": "complete",
        "hasEstimates": k < active_total,
        "readinessBasis": "monthlyMetricInterim" if k < active_total else "metric",
        "closedMonths": closed_months,
        "monthSeries": month_series,
        "needsReview": any(m["needsReview"] for m in month_series),
    }
