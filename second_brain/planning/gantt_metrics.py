"""Plan-specific placement of OKR criteria and their calendar checkpoints."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterator, Mapping

from ..core import state_store, storage
from ..okr.api import metric_window as metric_window
from ..okr.api import KeyResults, binding_weight, metric_bindings, parse_number

Row = dict[str, Any]


def _criteria(result: Row) -> Iterator[Row]:
    """Expose the older primary measurement once, even before a criterion exists."""
    criteria = result.get("criteria", ())
    if result.get("unit") and not any(c.get("primary") for c in criteria):
        yield {
            "id": "primary", "title": result["title"], "kind": "numeric", "primary": True,
            "unit": result["unit"], "target": result.get("target"),
            "measurement": result.get("measurement"), "history": result.get("history"),
        }
    yield from criteria


def _excluded(row: Row) -> bool:
    return bool(row.get("exclusion") or row.get("excludedFromCalculation")
                or (row.get("resolution") or {}).get("status") == "cancelled")


def _point(point: Row, tasks: Mapping[str, Row], criterion: Row) -> Row:
    task = tasks.get(point["taskId"], {})
    missing = task.get("kind") != "milestone" or bool(task.get("missing"))
    dynamic = point["target"] is None
    target = criterion.get("target") if dynamic else point["target"]
    return {
        "taskId": point["taskId"], "target": target, "useTarget": dynamic,
        "title": task.get("title"), "missing": missing, "excluded": missing or _excluded(task),
        **{k: task.get(k) for k in ("due", "baseline", "forecast", "completed")},
    }


def plan_metrics(board: Row) -> list[Row]:
    """Project a single board, including a sealed historical one, without live reads."""
    bindings = {(b["resultId"], b["criterionId"]): b for b in board.get("metricBindings", ())}
    tasks = {item["id"]: item for item in board["items"]}
    rows = []
    for goal in board["objectives"]:
        for kr in goal["results"]:
            for criterion in _criteria(kr):
                key = "primary" if criterion.get("primary") else criterion["id"]
                binding = bindings.get((kr["id"], key), {})
                objective = binding.get("owner") == "objective"
                points = [_point(p, tasks, criterion) for p in binding.get("points", ())]
                points.sort(key=lambda p: p["due"] or p["baseline"] or p["forecast"] or p["completed"] or "~")
                measurement = criterion.get("measurement")
                extra_fields = {
                    k: criterion[k]
                    for k in (
                        "resolutionHistory", "baselineHistory", "targetHistory",
                        "definition", "period", "mode", "ratio",
                        "proportional", "monthlyTargets", "weight",
                    )
                    if k in criterion
                }
                if objective:
                    extra_fields["criterionWeight"] = criterion.get("weight")
                    extra_fields["weight"] = binding_weight(binding) or "0"
                rows.append({
                    **{k: criterion.get(k) for k in (
                        "id", "title", "kind", "primary", "unit", "operator", "target", "met",
                        "resolution", "baseline", "measurement",
                    )},
                    **extra_fields,
                    "resultId": kr["id"], "objectiveId": goal["id"],
                    **({"shortLabel": binding["shortLabel"]} if binding.get("shortLabel") else {}),
                    "ownerKey": "objective/" + goal["id"] if objective else "result/" + kr["id"],
                    **({"parentExcluded": True} if _excluded(goal) or _excluded(kr) else {}),
                    "excluded": _excluded(goal) or _excluded(kr) or _excluded(criterion),
                    "history": criterion.get("history") or ([measurement] if measurement else []),
                    "points": points,
                })
    return rows


def _validate_points(board: Row, points: object, reserved: set[str], criterion: Row) -> list[Row]:
    if not isinstance(points, list):
        raise ValueError("Укажите список контрольных точек.")
    tasks = {row["id"]: row for row in board["items"]}
    valid: list[Row] = []
    for point in points:
        if not isinstance(point, dict) or set(point) != {"taskId", "target"} or not isinstance(point["taskId"], str):
            raise ValueError("Для каждой точки укажите ID календарной вехи и порог.")
        task_id = point["taskId"]
        task = tasks.get(task_id, {})
        if task.get("kind") != "milestone" or task.get("missing"):
            raise ValueError("Выберите календарную веху этого плана.")
        if task_id in reserved:
            raise ValueError("Веха уже связана с метрикой. Сначала снимите прежнюю привязку.")
        reserved.add(task_id)
        value = point["target"]
        if value is not None:
            if criterion["kind"] != "numeric":
                raise ValueError("Для условия да/нет числовой порог не задаётся.")
            value = parse_number(value)
        elif criterion["kind"] == "numeric" and criterion.get("target") is None:
            raise ValueError("Укажите порог точки или задайте ориентир метрики.")
        valid.append({"taskId": task_id, "target": value})
    return valid


def set_metric(root: Path, plan_id: str, result_id: str, criterion_id: str, *,
               owner: str, points: list[Row], revision: str, short_label: str | None = None) -> Row:
    """Replace only this metric's display settings, leaving work, dates and weights intact."""
    if not isinstance(revision, str) or not re.fullmatch("[a-f0-9]{64}", revision):
        raise ValueError("Укажите прочитанную версию плана.")
    if owner not in ("result", "objective"):
        raise ValueError("Покажите метрику у КР или у его цели.")
    if short_label is not None and (not isinstance(short_label, str) or len(short_label) > 80 or
                                    (short_label and short_label.splitlines() != [short_label]) or "\0" in short_label):
        raise ValueError("Короткая подпись метрики должна занимать одну строку до 80 символов.")
    if not all(isinstance(s, str) and s.strip() for s in (plan_id, result_id, criterion_id)):
        raise ValueError("Укажите план, КР и критерий.")
    with storage.write_lock(root):
        service = KeyResults(root)
        path, record = service.active_plan(plan_id)
        view, structure = service.active_board(path, record)
        criterion = next((c for g in structure["objectives"] for r in g["results"] if r["id"] == result_id
                          for c in _criteria(r) if c["id"] == criterion_id), None)
        if not criterion:
            raise ValueError("Критерий не найден у выбранного КР в этом плане.")
        # Stable across the addition of a primary criterion to a legacy metric.
        key = "primary" if criterion.get("primary") else criterion_id
        existing = metric_bindings(root, plan_id)
        previous = next((b for b in existing if (b["resultId"], b["criterionId"]) == (result_id, key)), {})
        label = short_label.strip() if short_label is not None else previous.get("shortLabel")
        others = [b for b in existing if (b["resultId"], b["criterionId"]) != (result_id, key)]
        reserved = {p["taskId"] for b in others for p in b["points"]}
        checked = _validate_points(view, points, reserved, criterion)
        if owner == "objective" or checked or label:
            others.append({"resultId": result_id, "criterionId": key, "owner": owner, "points": checked,
                           **({"shortLabel": label} if label else {})})
        updated = sorted(others, key=lambda b: (b["resultId"], b["criterionId"]))
        changed = existing != updated
        if changed:
            if record["revision"] != revision:
                raise storage.ConflictError("План изменился. Перечитайте привязки метрик.")
            _, saved = state_store.write_domain(root, "plan", plan_id, "metricBindings", updated)
            revision = state_store.effective_revision(root, "plan", plan_id, record["md_revision"], state_bytes=saved)
        else:
            revision = record["revision"]
        return {"id": plan_id, "resultId": result_id, "criterionId": criterion_id,
                **({"shortLabel": label} if label else {}),
                **({"weight": "0"} if owner == "objective" else {}),
                "owner": owner, "points": checked, "revision": revision, "changed": changed}
