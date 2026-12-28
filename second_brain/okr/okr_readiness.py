"""Read-only OKR edge-weight parsers, task readiness evaluation, and board rollups."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, Inexact, localcontext
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Collection, Iterable, Iterator, Mapping, Sequence

from ..core import evidence, plan_transaction, state_store, storage
from ..core.types import validate_literal_span
from ..work import api as plan_core
from ..core.markdown_sections import fenced_lines, has_marker
from .contracts import WeightRows, ProgressPacket
from .plan_outcomes import transfer_events
from .metric_progress import rounded_progress
from .result_readiness import apply_result_readiness, owned_criteria
from .weight_history import link_history, normalize_after_removal
from .okr_core import (
    check_literal_number, check_observation_date, latest_observation, measured_date,
    observation_reference, parse_number, protect_evidence_text, require_line, validate_reading_count,
)
from .readiness_events import (
    COUNT_PAIR_RE as COUNT_PAIR_RE,
    INTEGER_PATTERN as INTEGER_PATTERN,
    check_fact_evidence as check_fact_evidence,
)


WEIGHT_MARKER = " <!-- okr-edge-weight: "
READING_MARKER = " <!-- task-readiness: "
READINESS_KINDS = {"fact": "факт", "estimate": "оценка"}
TASK_FORMULA = "Σ(вес задачи × готовность задачи)"
GOAL_FORMULA = "Σ(вес КР × готовность КР)"
PLAN_FORMULA = "Среднее арифметическое готовности всех целей"
INCLUDED_GOAL_MEAN = "Среднее арифметическое готовности включённых целей"


def bounded_number(value: object, maximum: int) -> str:
    number = parse_number(value)
    if not 0 <= Decimal(number) <= maximum:
        raise ValueError(f"Укажите значение от 0 до {maximum}.")
    return number


def check_readiness_fact(
    value: str, date: str, quote: str, *, count: object = None, full_line: str | None = None,
    literal_span: object = None,
) -> None:
    check_fact_evidence(value, date, quote, count=count, full_line=full_line, literal_span=literal_span)


def _conflict_line(message: str, line: int) -> storage.ConflictError:
    err = storage.ConflictError(message)
    if line >= 1:
        setattr(err, "line", line)
    return err


def iter_marked(record: Mapping[str, Any], marker: str) -> Iterator[tuple[int, str, dict[str, Any]]]:
    if marker not in record["body"]:
        return
    lines = record["body"].splitlines()
    fenced, _ = fenced_lines(lines, comments=True)
    for index, line in enumerate(lines):
        if index not in fenced and has_marker(line, marker):
            visible, encoded = line.rsplit(marker, 1)
            try:
                if not encoded.endswith(" -->"):
                    raise ValueError
                data = json.loads(encoded[:-4])
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError as error:
                line_no = index + record["body_start"]
                raise _conflict_line(f"Проверьте запись в строке {line_no}.", line_no) from error
            yield index, visible, data


def legacy_weights(record: Mapping[str, Any]) -> WeightRows:
    rows: WeightRows = {}
    for index, visible, edge in iter_marked(record, WEIGHT_MARKER):
        label, separator, weight = visible.rpartition(" · вес ")
        key = (edge.get("kind"), edge.get("id"))
        try:
            if (not label.startswith("- ") or not separator or key[0] not in ("objective", "task")
                    or not isinstance(key[1], str) or not key[1] or key in rows):
                raise ValueError
            rows[(edge["kind"], edge["id"])] = (index, bounded_number(weight, 1))
        except ValueError as error:
            line_no = index + record["body_start"]
            raise _conflict_line(f"Проверьте вес в строке {line_no}.", line_no) from error
    return rows


def validate_state_weights(raw: object, location: str) -> WeightRows:
    if not isinstance(raw, dict):
        raise storage.ConflictError(f"Проверьте веса связей в файле состояния {location}.")
    rows: WeightRows = {}
    for kind in ("objective", "task"):
        bucket = raw.get(kind, {})
        if not isinstance(bucket, dict):
            raise storage.ConflictError(f"Проверьте веса связей в файле состояния {location}.")
        for identifier, weight in bucket.items():
            try:
                if not isinstance(identifier, str) or not identifier.strip():
                    raise ValueError
                rows[(kind, identifier)] = (None, bounded_number(weight, 1))
            except (TypeError, ValueError) as error:
                raise storage.ConflictError(f"Проверьте вес в файле состояния {location}.") from error
    return rows


def weights_to_state(rows: WeightRows) -> dict[str, dict[str, str]]:
    payload: dict[str, dict[str, str]] = {"objective": {}, "task": {}}
    for (kind, identifier), (_, value) in sorted(rows.items()):
        if kind in payload:
            payload[kind][identifier] = value
    return payload


def read_weights(record: Mapping[str, Any], *, root: Path | None = None) -> WeightRows:
    if root is not None:
        present, raw = state_store.get_domain(root, "key_result", record["id"], "weights")
        if present:
            return validate_state_weights(raw, state_store.relative_path(root, "key_result", record["id"]))
    return legacy_weights(record)


def weight_fields(record: Mapping[str, Any], *, root: Path | None = None) -> dict[str, Any]:
    rows = read_weights(record, root=root)
    parent = record.get("objective_id")
    weight = rows.get(("objective", parent)) if parent else None
    tasks = {key: item[1] for (kind, key), item in rows.items() if kind == "task"}
    normalize = bool(tasks and root and normalize_after_removal(tasks, link_history(root, record["id"])))
    return {"weight": weight[1] if weight else None, "taskWeights": tasks,
            **({"normalizeTaskWeights": True} if normalize else {})}


def validate_reading(data: object, *, line: int, error_message: str | None, visible: str | None = None) -> dict[str, Any]:
    try:
        if not isinstance(data, dict):
            raise ValueError
        data = dict(data)
        date = measured_date(data["date"])
        value = bounded_number(data["value"], 100)
        kind = READINESS_KINDS[data["kind"]]
        if visible is not None and not visible.startswith(f"- {date} · {value}% · {kind} · "):
            raise ValueError
        if data["actor"] not in ("ai", "manual") or type(data["ownerConfirmed"]) is not bool:
            raise ValueError
        reason = data["reason"]
        if reason is not None:
            require_line(reason, "основание")
        if "workEventId" in data and (not isinstance(data["workEventId"], str) or not data["workEventId"].strip()):
            raise ValueError
        owner_basis = reason and (data["actor"] == "manual" or data["ownerConfirmed"])
        count = data.get("count")
        if "sources" in data:
            raw_sources = data["sources"]
            if not isinstance(raw_sources, list) or not raw_sources:
                raise ValueError
            data["sources"] = [evidence.linked_source(item, allow_originals=True) for item in raw_sources]
        if data.get("source") is not None:
            data["source"] = evidence.linked_source(data["source"], allow_originals=True)
            if "sources" in data:
                if ({k: v for k, v in data["sources"][0].items() if k != "href"}
                        != {k: v for k, v in data["source"].items() if k != "href"}):
                    raise ValueError
        elif not data.get("sources") and not owner_basis:
            raise ValueError
        else:
            data.setdefault("source", None)
        if count is not None:
            if data["kind"] != "fact" or (data["source"] is None and not data.get("sources")):
                raise ValueError
            validate_reading_count(value, count)
        primary_source = data["source"] or (data["sources"][0] if data.get("sources") else None)
        if primary_source is not None and data["kind"] == "fact" and (count is not None or not owner_basis):
            literal_span = data.get("literal_span")
            if literal_span is None:
                literal_span = primary_source.get("literal_span")
            elif (primary_source.get("literal_span") is not None
                    and list(validate_literal_span(primary_source["quote"], literal_span)) != primary_source["literal_span"]):
                raise ValueError("Укажите единый участок literal_span без расхождений.")
            check_fact_evidence(value, date, primary_source["quote"], count=count, literal_span=literal_span)
        return {**data, "line": line}
    except (KeyError, TypeError, ValueError) as error:
        if error_message is None:
            detail = str(error) if isinstance(error, ValueError) and str(error) else "Проверьте параметры оценки."
            raise ValueError(f"Готовность не сохранена. {detail}") from error
        raise _conflict_line(error_message, line) from error


def legacy_readings(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for index, visible, data in iter_marked(record, READING_MARKER):
        line = record["body_start"] + index
        rows.append(validate_reading(data, line=line, visible=visible,
                                      error_message=f"Проверьте готовность в строке {line}."))
    return sorted(rows, key=lambda row: row["date"])


def state_readings(raw: object, location: str) -> list[dict[str, Any]]:
    """Validate all stored readings, preserving the order of same-day corrections."""
    error_msg = f"Проверьте готовность в файле состояния {location}."
    if not isinstance(raw, list):
        raise storage.ConflictError(error_msg)
    return sorted((validate_reading(item, line=0, error_message=error_msg) for item in raw), key=lambda row: row["date"])


def diagnose_readings(root: Path, identifier: str) -> dict[str, Any]:
    """Expose positions only. Never return raw text or guess which decision still applies."""
    present, raw = state_store.get_domain(root, "task", identifier, "readiness")
    if not present or not isinstance(raw, list):
        raise storage.ConflictError("Проверьте формат истории готовности задачи.")
    invalid = []
    for index, row in enumerate(raw, 1):
        try:
            validate_reading(row, line=0, error_message="readiness")
        except storage.ConflictError:
            invalid.append(index)
    return {"status": "invalid_readiness", "readOnly": True, "statePath": state_store.relative_path(root, "task", identifier),
            "storedRows": len(raw), "invalidRows": invalid[:100], "invalidTotal": len(invalid),
            "message": "Сохраните исходную ревизию и проверьте указанные записи. История не менялась."}


def read_readings(record: Mapping[str, Any], *, root: Path | None = None) -> list[dict[str, Any]]:
    if root is not None:
        present, raw = state_store.get_domain(root, "task", record["id"], "readiness")
        if present:
            return state_readings(raw, state_store.relative_path(root, "task", record["id"]))
    return legacy_readings(record)


def reading_to_state(row: Mapping[str, Any]) -> dict[str, Any]:
    item = {k: v for k, v in row.items() if k != "line"}
    if item.get("source") is not None:
        item["source"] = {k: v for k, v in item["source"].items() if k != "href"}
    if isinstance(item.get("sources"), list):
        item["sources"] = [{k: v for k, v in s.items() if k != "href"} for s in item["sources"]]
    return item


def resolve_reading(
    root: Path, row: Mapping[str, Any] | None, *, sources: dict[Path, Any] | None = None,
) -> dict[str, Any] | None:
    if not row:
        return None
    cache = sources if sources is not None else {}
    if row.get("sources"):
        resolved_sources = [observation_reference(root, s, records=cache) for s in row["sources"]]
        resolved = {**row, "sources": resolved_sources}
        if row.get("source") is not None:
            resolved["source"] = resolved_sources[0]
        return protect_evidence_text(resolved)
    if row["source"] is None:
        return dict(row)
    source = observation_reference(root, row["source"], records=cache)
    return protect_evidence_text({**row, "source": source})


def current_readiness(
    root: Path, record: Mapping[str, Any], *, sources: dict[Path, Any] | None = None,
) -> dict[str, Any] | None:
    """Read the latest dated entry from this exact task revision, including a recorded zero."""
    return resolve_reading(root, latest_observation(read_readings(record, root=root)), sources=sources)


def validate_resolution_state(raw: object, location: str) -> dict[str, Any]:
    """Validate structured resolution state for a task or project."""
    error_msg = f"Проверьте статус закрытия resolution в файле состояния {location}."
    try:
        if (not isinstance(raw, dict) or storage.validate_resolution(raw.get("status")) is None):
            raise ValueError
        status = storage.validate_resolution(raw.get("status"))
        assert status is not None
        res_date = measured_date(raw["date"])
        actor = raw.get("actor")
        owner_confirmed = raw.get("ownerConfirmed")
        if actor not in ("manual", "ai") or type(owner_confirmed) is not bool:
            raise ValueError
        reason = raw.get("reason")
        if reason is not None:
            reason = require_line(reason, "основание")
        src = raw.get("source")
        if src is not None:
            src = evidence.linked_source(src, allow_originals=True)
        elif status == "accepted_by_stakeholder" or not (reason and (actor == "manual" or owner_confirmed)):
            raise ValueError
        factual = raw.get("factualReadiness")
        if factual is not None:
            factual = bounded_number(factual, 100)
        fcount = raw.get("factualCount")
        if fcount is not None:
            if not isinstance(fcount, (list, tuple)) or len(fcount) != 2 or any(type(n) is not int for n in fcount):
                raise ValueError
            fcount = list(fcount)
        return {
            "status": status, "date": res_date, "reason": reason, "actor": actor,
            "ownerConfirmed": owner_confirmed, "source": src,
            **({"factualReadiness": factual} if factual is not None else {}),
            **({"factualCount": fcount} if fcount is not None else {}),
            **({"updated": raw["updated"]} if isinstance(raw.get("updated"), str) and raw["updated"] else {}),
        }
    except (KeyError, TypeError, ValueError) as error:
        raise storage.ConflictError(error_msg) from error


def current_resolution(
    root: Path, record: Mapping[str, Any], *, kind: str = "task", sources: dict[Path, Any] | None = None,
) -> dict[str, Any] | None:
    """Read and resolve current resolution metadata for a task or project card."""
    yaml_res = storage.validate_resolution(record.get("resolution"))
    if yaml_res is None:
        return None
    if root is not None and record.get("id"):
        present, raw = state_store.get_domain(root, kind, record["id"], "resolution")
        if present and raw is not None:
            entry = validate_resolution_state(raw, state_store.relative_path(root, kind, record["id"]))
            if entry["status"] == yaml_res:
                if entry["source"] is not None:
                    entry["source"] = observation_reference(
                        root, entry["source"], records=sources if sources is not None else {},
                    )
                return protect_evidence_text(entry)
    # A directly edited header can supersede the last tracked decision. Its
    # author, date and evidence cannot be inferred from that earlier decision.
    return {
        "status": yaml_res, "date": None, "reason": None, "actor": None,
        "ownerConfirmed": False, "source": None, "line": record.get("field_lines", {}).get("resolution"),
    }


def progress_result(
    formula: str, count: int, value: str | None, weight_sum: str | None, missing_weights: list[str],
    missing_values: list[str], estimates: bool,
) -> ProgressPacket:
    return {"formula": formula, "count": count, "value": value,
            "weightSum": weight_sum, "missingWeights": missing_weights, "missingValues": missing_values,
            "hasEstimates": estimates, "status": "complete" if value is not None else "incomplete"}


def plain_decimal(value: Decimal) -> str:
    result = format(value, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result


def decimal_quotient(numerator: Decimal, denominator: Decimal | int) -> str:
    with localcontext() as ctx:
        ctx.clear_flags()
        value = numerator / denominator
        if ctx.flags[Inexact]:
            value = rounded_progress(value, Decimal("0.000001"), recurring=True)
        return plain_decimal(value)


def weight_share(weight: str | int, total: Decimal | int) -> str:
    with localcontext() as ctx:
        ctx.prec = 600
        ctx.clear_flags()
        value = Decimal(weight) / total
        if ctx.flags[Inexact]:
            ctx.prec = 18
            value = +value
        return plain_decimal(value)


def add_edge_shares(
    progress: ProgressPacket | None, weights: Mapping[str, str | None], formula: str, *, normalize: bool = False,
) -> None:
    if not progress or not progress.get("childFormula", progress["formula"]).startswith(formula):
        return
    included = progress["contributions"]
    if len(included) == len(weights) and not normalize:
        progress["effectiveWeights"] = dict(weights)
        return
    total_weight = progress["weightSum"]
    if total_weight is None:
        raise ValueError("Нет суммы весов для расчёта вклада.")
    total = Decimal(total_weight)
    normalizable = 0 < total <= 1 and not progress["missingWeights"]
    shares: dict[str, str | None] = {}
    for key, weight in weights.items():
        if key not in included or weight == "0":
            shares[key] = "0"
        elif normalizable and weight is not None:
            shares[key] = weight_share(weight, total)
        else:
            shares[key] = None
    progress["effectiveWeights"] = shares


def add_board_shares(structure: Mapping[str, Any] | None) -> None:
    """Project local edge weights from the same live or frozen rows as their contributions."""
    if not structure:
        return
    goals = structure["objectives"]
    for goal in goals:
        for kr in goal["results"]:
            weights = {key: kr.get("taskWeights", {}).get(key) for key in kr["taskIds"]}
            add_edge_shares(kr.get("progress"), weights, TASK_FORMULA, normalize=kr.get("normalizeTaskWeights", False))
        weights = {kr["id"]: kr.get("weight") for kr in goal["results"]}
        add_edge_shares(goal.get("progress"), weights, GOAL_FORMULA,
                        normalize=goal.get("normalizeResultWeights", False))
    progress = structure.get("progress")
    if progress and progress["formula"] in (PLAN_FORMULA, INCLUDED_GOAL_MEAN):
        included = sum(not goal.get("exclusion") for goal in goals)
        share = weight_share(1, included) if included else None
        progress["effectiveWeights"] = {g["id"]: "0" if g.get("exclusion") else share for g in goals}


def weighted_progress(
    children: Sequence[tuple[str, str | None, bool]], weights: Mapping[str, str | None], formula: str,
    excluded: Collection[str] = (), *, normalize: bool = False,
) -> ProgressPacket:
    if excluded:
        children = [child for child in children if child[0] not in excluded]
        normalize = True
    if normalize:
        formula += " / сумму весов включённых строк"
    total = Decimal(0)
    weighted = Decimal(0)
    contributions: dict[str, str | None] = {}
    missing_weights, missing_values = [], []
    estimates = False
    with localcontext() as ctx:
        ctx.prec = 600
        for key, value, estimated in children:
            contributions[key] = None
            weight = weights.get(key)
            if weight is None:
                missing_weights.append(key)
            else:
                fraction = Decimal(weight)
                total += fraction
                if fraction == 0:
                    contributions[key] = "0"
                    continue
                if value is not None:
                    points = fraction * Decimal(value)
                    contributions[key] = plain_decimal(points)
                    weighted += points
            if value is None:
                missing_values.append(key)
            estimates |= estimated
        covered = 0 < total <= 1 if normalize else total == 1
        complete = children and covered and not (missing_weights or missing_values)
        value = None
        if normalize and covered and not missing_weights:
            contributions = {key: decimal_quotient(Decimal(points), total) if points is not None else None
                             for key, points in contributions.items()}
        elif normalize:
            contributions = {key: "0" if weights.get(key) == "0" else None for key in contributions}
        if complete:
            value = decimal_quotient(weighted, total) if normalize else plain_decimal(weighted)
        result = progress_result(formula, len(children), value,
                         plain_decimal(total), missing_weights, missing_values, estimates)
        return {**result, "contributions": contributions}


def mean_progress(goals: Sequence[Mapping[str, Any]]) -> ProgressPacket:
    missing = [g["id"] for g in goals if g["progress"]["value"] is None]
    value = None
    if goals and not missing:
        with localcontext() as ctx:
            ctx.prec = 600
            total = sum((Decimal(g["progress"]["value"]) for g in goals), Decimal(0))
            value = decimal_quotient(total, len(goals))
    return progress_result(PLAN_FORMULA, len(goals), value, None, [], missing,
                   any(g["progress"]["hasEstimates"] for g in goals))


def task_readings(root: Path, items: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    pending = plan_transaction.previous_versions(root) if items else {}
    sources: dict[Path, Any] = {}
    tasks = {}
    for task in items:
        reading = None
        resolution = None
        if not task.get("missing"):
            path = storage.inside_vault(root, task["path"])
            payload = storage.read_version(path, pending)
            md_revision = hashlib.sha256(payload).hexdigest()
            current_revision = state_store.effective_revision(root, "task", task["id"], md_revision)
            expected_revision = task.get("revision")
            if expected_revision is not None and expected_revision != current_revision:
                raise storage.ConflictError("Задача изменилась во время чтения. Откройте план ещё раз.")
            task["revision"] = current_revision
            if (expected_revision is None or READING_MARKER.encode() in payload
                    or b"resolution:" in payload or state_store.has_state(root, "task", task["id"])):
                record, _ = storage.parse_record(path, payload, kinds=("task",), optional_scalars=plan_core.TASK_SCALARS)
                if record["id"] != task["id"]:
                    raise storage.ConflictError("Карточка задачи была заменена. Откройте результат ещё раз.")
                reading = current_readiness(root, record, sources=sources)
                resolution = current_resolution(root, record, kind="task", sources=sources)
        task["readiness"] = reading
        if resolution is not None:
            task["resolution"] = resolution
        tasks[task["id"]] = reading
    return tasks


def task_progress(
    identifiers: Iterable[str], weights: Mapping[str, str | None], readings: Mapping[str, Mapping[str, Any] | None],
    excluded: Collection[str] = (), resolutions: Mapping[str, Mapping[str, Any]] | None = None,
    *, normalize: bool = False,
) -> ProgressPacket:
    children: list[tuple[str, str | None, bool]] = []
    resolutions = resolutions or {}
    for identifier in identifiers:
        res = resolutions.get(identifier)
        reading = readings.get(identifier)
        if res and res.get("status") == "accepted_by_stakeholder":
            children.append((identifier, "100", False))
        else:
            children.append((identifier, reading["value"] if reading else None,
                             bool(reading and reading["kind"] == "estimate")))
    return weighted_progress(children, weights, TASK_FORMULA, excluded, normalize=normalize)


def goal_progress(
    results: Sequence[Mapping[str, Any]], excluded: Collection[str] = (), *, normalize: bool = False,
) -> ProgressPacket:
    children = [(kr["id"], kr["progress"]["value"], kr["progress"]["hasEstimates"]) for kr in results]
    return weighted_progress(children, {kr["id"]: kr["weight"] for kr in results}, GOAL_FORMULA, excluded, normalize=normalize)


def retained_progress(progress: ProgressPacket) -> ProgressPacket:
    return {**progress, "retained": True, "contributions": {},
            "formula": progress["formula"] + " по исходным весам исключённых строк"}


def enrich_frozen_contributions(items: Sequence[Mapping[str, Any]], structure: Mapping[str, Any] | None) -> None:
    """Earlier snapshots stored weights and readings; derive details from those original values."""
    if not structure:
        return
    readings = {item["id"]: item.get("readiness") for item in items}
    for goal in structure["objectives"]:
        for result in goal["results"]:
            progress = result.get("progress")
            if progress is not None and "contributions" not in progress:
                calculated = task_progress(result["taskIds"], result["taskWeights"], readings)
                progress["contributions"] = calculated["contributions"]
        progress = goal.get("progress")
        if progress is not None and "contributions" not in progress:
            progress["contributions"] = goal_progress(goal["results"])["contributions"]


def enrich_board(root: Path, view: dict[str, Any], structure: dict[str, Any], *, as_of: str | None = None) -> None:
    """Add one readiness per physical task and compute the two levels of edges once."""
    today = date.today().isoformat()
    if as_of is not None:
        if not storage.iso_date(as_of):
            raise ValueError("Укажите дату среза в формате ГГГГ-ММ-ДД.")
        cutoff = min(as_of, today)
    else:
        cutoff = today
    missing = [task for task in view["items"] if "readiness" not in task]
    if missing:
        task_readings(root, missing)
    readings = {task["id"]: task["readiness"] for task in view["items"]}
    resolutions = {t["id"]: t["resolution"] for t in view["items"] if isinstance(t.get("resolution"), dict)}
    cancelled_tasks = {tid for tid, res in resolutions.items() if res.get("status") == "cancelled"}
    for task in view["items"]:
        if task["id"] in cancelled_tasks:
            task["excludedFromCalculation"] = True
    if view.get("exclusions"):
        plan_core.mark_rows(view, structure)
    excluded_tasks = {task["id"] for task in view["items"] if task.get("exclusion")} | cancelled_tasks
    # A reassigned result is absent from the source tree, unlike a local exclusion.
    # Preserve the source weights, normalising only for an explicitly recorded removal.
    transfers = transfer_events(root, view["id"]) if view.get("id") else []
    departed = {row["objectiveId"] for row in transfers if row["sourcePlanId"] == view["id"]}
    on_goal = {(m["resultId"], m["criterionId"]) for m in structure.get("metricBindings", ())
               if m["owner"] == "objective"}
    for goal in structure["objectives"]:
        results = goal["results"]
        if goal["id"] in departed:
            goal["normalizeResultWeights"] = True
        for result in results:
            excluded = excluded_tasks.intersection(result["taskIds"])
            normalize = result.get("normalizeTaskWeights", False)
            result["progress"] = task_progress(
                result["taskIds"], result["taskWeights"], readings, excluded, resolutions=resolutions, normalize=normalize,
            )
            if excluded and len(excluded) == len(result["taskIds"]):
                original = task_progress(result["taskIds"], result["taskWeights"], readings,
                                         resolutions=resolutions, normalize=normalize)
                result["progress"] = retained_progress(original)
                result.setdefault("exclusion", {"kind": "children", "id": result["id"],
                                                "reason": "Все инициативы исключены из расчёта"})
            result["workProgress"] = {k: result["progress"][k] for k in ("value", "hasEstimates")}
            own, _ = owned_criteria(result, on_goal)
            apply_result_readiness(result, own, "work", plan=view, cutoff=cutoff, root=root)
        excluded = {kr["id"] for kr in results if kr.get("exclusion")}
        # Keep the work rollup independent of acceptance or metric-based scoring at either level.
        work = goal_progress([{**r, "progress": r["workProgress"]} for r in results], excluded,
                             normalize=goal.get("normalizeResultWeights", False))
        goal["workProgress"] = {"value": work["value"], "hasEstimates": work["hasEstimates"]}
        goal["progress"] = goal_progress(results, excluded, normalize=goal.get("normalizeResultWeights", False))
        if excluded and len(excluded) == len(results):
            goal["progress"] = retained_progress(goal_progress(results))
            goal.setdefault("exclusion", {"kind": "children", "id": goal["id"],
                                         "reason": "Все ключевые результаты исключены из расчёта"})
        apply_result_readiness(goal, [], "results", plan=view, cutoff=cutoff, root=root)
    included = [goal for goal in structure["objectives"] if not goal.get("exclusion")]
    structure["progress"] = mean_progress(included)
    if len(included) < len(structure["objectives"]):
        structure["progress"]["formula"] = INCLUDED_GOAL_MEAN
    if view.get("exclusions"):
        plan_core.propagate_exclusions(view, structure)
