"""Use the agreed outcome once per plan row, retaining the underlying work breakdown."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Mapping

from .contracts import ProgressPacket
from .metric_periods import meets_target
from .metric_progress import metric_progress
from .monthly_metrics import effective_kr_kind, evaluate_monthly_metric, load_kr_criteria, quarter_months
from .okr_criteria_summary import assign_criterion_shares


def owned_criteria(
    result: dict[str, Any], on_goal: set[tuple[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep all criteria in own for KR readiness while also collecting objective-bound metrics."""
    own: list[dict[str, Any]] = []
    delegated: list[dict[str, Any]] = []
    criteria = result.get("criteria", ())
    for criterion in criteria:
        key = "primary" if criterion.get("primary") else criterion["id"]
        own.append(criterion)
        if (result["id"], key) in on_goal:
            delegated.append(criterion)
    if result.get("target") is not None and not any(c.get("primary") for c in criteria):
        # A legacy target with no comparison operator has no reliable score.
        legacy = {"effectiveProgress": None}
        own.append(legacy)
        if (result["id"], "primary") in on_goal:
            delegated.append(legacy)
    return own, delegated


def _owner_score(owner: str, criteria: list[dict[str, Any]]) -> str | None:
    # A missing weight on a different row must not invalidate this owner's score.
    # Keep the original KR-wide shares for the standalone criterion card.
    scoped = [dict(c) for c in criteria]
    assign_criterion_shares(scoped)
    for source, local in zip(criteria, scoped):
        source.update(metricOwnerKey=owner, metricEffectiveWeight=local["effectiveWeight"])
        if local.get("monthlyTargets") and isinstance(local.get("measurement"), Mapping):
            win = local["measurement"].get("window")
            if win and win in local["monthlyTargets"]:
                local["target"] = local["monthlyTargets"][win]
        if (local.get("proportional") and local.get("period") == "month"
                and local.get("met") is False and local.get("effectiveProgress") is not None):
            evidence = local.get("confirmation") or []
            required = 1 if (local.get("mode") == "once") is False else 3
            if (local.get("confirmedMet") is False and len(evidence) == required
                    and all(isinstance(obs, Mapping) and obs.get("value") is not None
                            and not (obs.get("source") or {}).get("unavailable")
                            and meets_target(local, obs) is False for obs in evidence)):
                local["period"] = "point"
    return metric_progress(scoped)


def _preserve_child_progress(progress: ProgressPacket) -> None:
    progress["childValue"] = progress["value"]
    progress["childHasEstimates"] = progress["hasEstimates"]
    progress["childFormula"] = progress["formula"]


def apply_result_readiness(
    row: dict[str, Any],
    criteria: list[dict[str, Any]],
    children: str,
    *,
    plan: Mapping[str, Any] | None = None,
    cutoff: str | None = None,
    root: Path | None = None,
) -> None:
    """Apply KR-type-specific readiness or explicit delivery confirmation."""
    outcome = row.get("outcome")
    progress: ProgressPacket = row["progress"]
    if children == "results":
        if not outcome or outcome.get("mode") != "deadline":
            return
        delivered = bool(outcome.get("completed") or outcome.get("confirmedOnTime"))
        progress["awaitingAcceptance"] = False
        if not delivered:
            progress["readinessBasis"] = children
            if progress["value"] == "100":
                progress["awaitingAcceptance"] = True
            return
        _preserve_child_progress(progress)
        progress["value"] = "100"
        progress["status"] = "complete"
        progress["hasEstimates"] = False
        progress["readinessBasis"] = "delivery"
        progress["formula"] = "Подтверждённая сдача"
        return

    kr_kind = effective_kr_kind(outcome, criteria, row)
    row["krKind"] = kr_kind
    progress["awaitingAcceptance"] = False
    if kr_kind == "monthly_metric":
        today = date.today().isoformat()
        effective_cutoff = min(cutoff, today) if cutoff is not None else today
        months = quarter_months(plan, effective_cutoff)
        full_criteria: list[dict[str, Any]] = criteria
        if root is not None and any("id" in c and ("history" not in c or "resolutionHistory" not in c) for c in criteria):
            full_criteria = load_kr_criteria(root, row)
        assign_criterion_shares([c for c in criteria if isinstance(c, dict)])
        monthly = evaluate_monthly_metric(row, full_criteria, quarter_months=months, cutoff=effective_cutoff)
        _preserve_child_progress(progress)
        progress["closedMonths"] = monthly["closedMonths"]
        progress["value"] = monthly["value"]
        progress["status"] = monthly["status"]
        progress["hasEstimates"] = monthly["hasEstimates"]
        progress["readinessBasis"] = monthly["readinessBasis"]
        if monthly["value"] is not None:
            progress["formula"] = "Взвешенная готовность по метрикам"
        return

    if kr_kind == "quarterly_metric":
        value = _owner_score("result/" + row["id"], criteria)
        _preserve_child_progress(progress)
        if value is None:
            progress["value"] = None
            progress["status"] = "incomplete"
            progress["hasEstimates"] = False
            progress["readinessBasis"] = "metricPlanned"
            return
        progress["value"] = value
        progress["status"] = "complete"
        progress["hasEstimates"] = False
        progress["readinessBasis"] = "metric"
        progress["formula"] = "Взвешенная готовность по метрикам"
        return

    if not outcome or outcome.get("proposalOnly"):
        return
    delivered = bool(outcome.get("completed") or outcome.get("confirmedOnTime"))
    if not delivered:
        progress["readinessBasis"] = children
        if progress["value"] == "100":
            progress["awaitingAcceptance"] = True
        return
    _preserve_child_progress(progress)
    progress["value"] = "100"
    progress["status"] = "complete"
    progress["hasEstimates"] = False
    progress["readinessBasis"] = "delivery"
    progress["formula"] = "Подтверждённая сдача"
