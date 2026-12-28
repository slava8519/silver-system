"""Resolve evidence and compute the current per-criterion and aggregate result."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, Inexact, localcontext
from pathlib import Path
from typing import Any, Mapping

from ..core import brief, storage
from .metric_progress import rounded_progress
from .metric_periods import effective_target, metric_window, window_key
from .okr_core import effective_history, latest_observation, observation_reference, protect_evidence_text, read_ledger
from .okr_criteria_events import Criteria, read_criteria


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


def factual_progress(
    criterion: Mapping[str, Any], measure: Mapping[str, Any] | None, baseline: Mapping[str, Any] | None,
) -> str | None:
    if not measure or measure.get("value") is None or measure["source"].get("unavailable"):
        return None
    if baseline and measure["date"] < baseline["date"]:
        return None
    if criterion["kind"] == "boolean":
        return "100" if measure["value"] is True else "0"
    obs_window = measure.get("window") or window_key(str(criterion.get("period", "point")), str(measure["date"]))
    target_raw = effective_target(criterion, obs_window)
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


def _factual_progress(
    criterion: Mapping[str, Any], measure: Mapping[str, Any] | None, baseline: Mapping[str, Any] | None,
) -> str | None:
    return factual_progress(criterion, measure, baseline)


def _resolve(root: Path, entry: Mapping[str, Any], records: dict[Path, Any]) -> dict[str, Any]:
    src = entry.get("source")
    if src is None:
        return dict(entry)
    return protect_evidence_text({**entry, "source": observation_reference(root, src, records=records)})


def summarize(
    root: Path, record: Mapping[str, Any], metric_history: list[dict[str, Any]], detailed: bool,
    *, include_history: bool = False, records: dict[Path, Any] | None = None, criteria: Criteria | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    today = date.today().isoformat()
    if as_of is not None:
        if not storage.iso_date(as_of):
            raise ValueError("Укажите дату среза в формате ГГГГ-ММ-ДД.")
        cutoff = min(as_of, today)
    else:
        cutoff = today
    if records is None:
        records = {}
    if criteria is None:
        criteria, _ = read_criteria(record, root=root)
    result = []
    for definition in criteria.values():
        c = dict(definition)
        c.pop("requestHash")
        if "definition" in c:
            c["definition"] = _resolve(root, c["definition"], records)
        c["targetHistory"] = [_resolve(root, item, records) for item in c["targetHistory"]]
        if c["targetHistory"]:
            last = c["targetHistory"][-1]
            c["targetBasis"] = {k: last[k] for k in ("changedAt", "actor", "ownerConfirmed", "reason", "source") if k in last}
        for key in ("history", "baselineHistory"):
            if key == "history" and c["primary"]:
                c[key] = metric_history
            else:
                ordered = sorted(c[key], key=lambda row: row["date"])
                if not detailed:
                    if include_history or c.get("period") == "month":
                        ordered = effective_history(ordered, cutoff=cutoff)
                    else:
                        latest = latest_observation(ordered, cutoff=cutoff)
                        ordered = [latest] if latest else []
                c[key] = [_resolve(root, obs, records) for obs in ordered]
        if c["primary"]:
            c["target"] = record.get("target")
            if c["unit"] != record["unit"]:
                raise storage.ConflictError("Единица основной метрики и её критерия расходятся.")
        measure = c["measurement"] = latest_observation(c["history"], cutoff=cutoff)
        c["baseline"] = latest_observation(c["baselineHistory"], cutoff=cutoff)
        c["met"] = None
        after_baseline = not c["baseline"] or measure and measure["date"] >= c["baseline"]["date"]
        if (c.get("period", "point") != "point"
                or measure and (measure.get("unit", c["unit"]) != c["unit"] or measure.get("period", "point") != "point")):
            c = metric_window([c], cutoff, keep_proof=True)[0]
            c["met"] = c["confirmedMet"]
            measure = c["measurement"]
            if c["baseline"] and c["baseline"].get("unit", c["unit"]) != c["unit"]:
                c["baseline"] = None
        elif measure and after_baseline and not measure["source"].get("unavailable"):
            if c["kind"] == "boolean":
                c["met"] = measure["value"]
            elif c["target"] is not None:
                actual, target = Decimal(measure["value"]), Decimal(c["target"])
                c["met"] = {"<=": actual <= target, ">=": actual >= target, "=": actual == target}[c["operator"]]
        c["factualProgress"] = factual_progress(c, measure, c["baseline"])
        resolutions = c.get("resolutionHistory", [])
        if not detailed:
            if include_history:
                resolutions = effective_history(resolutions, cutoff=cutoff)
            else:
                last = latest_observation(resolutions, cutoff=cutoff)
                resolutions = [last] if last else []
        res_hist = [_resolve(root, r, records) for r in resolutions]
        latest_res = latest_observation(res_hist, cutoff=cutoff)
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
            if c.get("proportional"):
                if c["met"] is True:
                    c["effectiveProgress"] = "100"
                elif c["met"] is False:
                    c["effectiveProgress"] = c["factualProgress"] if c["factualProgress"] is not None else "0"
                else:
                    c["effectiveProgress"] = None
            else:
                c["effectiveProgress"] = "100" if c["met"] is True else c["factualProgress"]
                if c.get("period") in ("month", "quarter") and c["met"] is not True:
                    # A promising running total is not an accepted result, nor does it reverse a missed month.
                    c["effectiveProgress"] = None if c["met"] is None else "0"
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


def criterion_page(
    root: Path, path: Path, record: Mapping[str, Any], identifier: str, history: str | None, limit: int, offset: int,
) -> dict[str, Any]:
    """Validate all stored events, resolve current inputs and the requested page only."""
    fields = {"measurements": "history", "baselines": "baselineHistory",
              "targets": "targetHistory", "resolutions": "resolutionHistory"}
    if history is not None and history not in fields:
        raise ValueError("Parameter 'history' must be 'measurements', 'baselines', 'targets', or 'resolutions'.")
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("Укажите размер страницы 1–100 и неотрицательное смещение.")
    criteria, _ = read_criteria(record, root=root)
    if identifier not in criteria:
        raise FileNotFoundError("Критерий не найден в указанном КР.")
    rows, _ = read_ledger(record, root=root)
    ledger = sorted((row for _, row in reversed(rows)), key=lambda row: row["date"])
    records: dict[Path, Any] = {}
    current = latest_observation(ledger)
    if any(c["primary"] and c.get("period") == "month" for c in criteria.values()):
        metric = [_resolve(root, entry, records) for entry in effective_history(ledger)]
    else:
        metric = [_resolve(root, current, records)] if current else []
    card = summarize(root, record, metric, False, criteria=criteria, records=records)
    item = next(c for c in card["criteria"] if c["id"] == identifier)
    item.pop("confirmation", None)
    brief.clip_fields(item, ("title", "unit"))
    detail = {"id": record["id"], "path": path.relative_to(root).as_posix(), "revision": record["revision"],
              "criterion": item, "criteriaMet": card["criteriaMet"], "criteriaTotal": len(criteria)}
    if history:
        field = fields[history]
        selected = criteria[identifier]
        events = ledger if selected["primary"] and field == "history" else selected[field]
        if field in ("history", "baselineHistory"):
            events = sorted(events, key=lambda row: row["date"])
        page = brief.page(reversed(events), limit, offset)
        # Reuse the current reading only for the exact same event on this page.
        # Equal values from different samples must still verify their own source.
        active = latest_observation(events) if field in ("history", "baselineHistory") else None
        displayed = item["measurement" if field == "history" else "baseline"]
        page["items"] = [displayed if entry is active and displayed and displayed["date"] == entry["date"] else _resolve(root, entry, records) for entry in page["items"]]
        detail.update(page)
    return detail
