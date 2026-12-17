"""Use the agreed outcome once per plan row, retaining the underlying work breakdown."""

from __future__ import annotations

from typing import Any

from .contracts import ProgressPacket
from .metric_progress import metric_progress
from .okr_criteria_summary import assign_criterion_shares


def owned_criteria(
    result: dict[str, Any], on_goal: set[tuple[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split by the same plan-local key as the Gantt metric, including legacy targets."""
    own: list[dict[str, Any]] = []
    delegated: list[dict[str, Any]] = []
    criteria = result.get("criteria", ())
    for criterion in criteria:
        key = "primary" if criterion.get("primary") else criterion["id"]
        group = delegated if (result["id"], key) in on_goal else own
        group.append(criterion)
    if result.get("target") is not None and not any(c.get("primary") for c in criteria):
        # A legacy target with no comparison operator has no reliable score.
        group = delegated if (result["id"], "primary") in on_goal else own
        group.append({"effectiveProgress": None})
    return own, delegated


def _owner_score(owner: str, criteria: list[dict[str, Any]]) -> str | None:
    # A missing weight on a different row must not invalidate this owner's score.
    # Keep the original KR-wide shares for the standalone criterion card.
    scoped = [dict(c) for c in criteria]
    assign_criterion_shares(scoped)
    for source, local in zip(criteria, scoped):
        source.update(metricOwnerKey=owner, metricEffectiveWeight=local["effectiveWeight"])
    return metric_progress(scoped)


def apply_result_readiness(row: dict[str, Any], criteria: list[dict[str, Any]], children: str) -> None:
    """Only explicit assessment choices supersede the traditional weighted rollup.

    The breakdown and missing weights describe the child rows. They remain available
    for inspection even when delivery or a measurement establishes the result directly.
    """
    outcome = row.get("outcome")
    if not outcome:
        return
    progress: ProgressPacket = row["progress"]
    measured = outcome["mode"] == "metric"
    delivered = not measured and (outcome.get("completed") or outcome.get("confirmedOnTime"))
    owner = ("objective/" if children == "results" else "result/") + row["id"]
    value = _owner_score(owner, criteria) if measured else "100" if delivered else None
    progress["awaitingAcceptance"] = False
    if value is None:
        progress["readinessBasis"] = children + ("Estimate" if measured else "")
        if measured and progress["value"] is not None:
            progress["childHasEstimates"] = progress["hasEstimates"]
            progress["hasEstimates"] = True
        if not measured and progress["value"] == "100":
            progress["awaitingAcceptance"] = True
        return
    progress["childValue"] = progress["value"]
    progress["childHasEstimates"] = progress["hasEstimates"]
    progress["childFormula"] = progress["formula"]
    progress["value"] = value
    progress["status"] = "complete"
    progress["hasEstimates"] = False
    progress["readinessBasis"] = "metric" if measured else "delivery"
    progress["formula"] = "Взвешенная готовность по метрикам" if measured else "Подтверждённая сдача"
