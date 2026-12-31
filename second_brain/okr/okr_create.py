"""Atomic unified key result creation (card, criteria, outcome, weights, context project, planOrder)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date as calendar_date, datetime, timezone
from decimal import Decimal, localcontext
import json
from pathlib import Path
from typing import Any

from ..core import state_store, storage
from ..core.api import build_file_guards as tx_guards, build_tx_entry as tx_entry, sha256_bytes as _sha256_bytes
from ..core.types import Record
from ..work import api as plan_core
from . import okr_links, plan_outcomes, readiness_api
from .contracts import CANONICAL_KR_KINDS, KR_OUTCOME_MODES, Objective
from .metric_bindings import metric_bindings
from .metric_periods import options
from .monthly_metrics import effective_kr_kind
from .okr_core import (
    KR_KINDS,
    effective_history,
    iter_key_results,
    iter_objectives,
    latest_observation,
    observation_reference,
    parse_key_result,
    parse_number,
    read_ledger,
    request_identity,
    require_line,
)
from .okr_criteria_events import (
    check_comparison,
    check_observation,
    criterion_id,
    event_to_state,
    normalize_short_label,
    replay_event,
    weight_value,
)
from .okr_criteria_summary import summarize as summarize_criteria
from .okr_evidence import validate_monthly_targets, validate_proportional
from .okr_order import read_plan_order
from .okr_readiness import bounded_number, weight_fields, weights_to_state


_ALLOWED_OUTCOME_KEYS = frozenset({
    "mode", "start", "due", "dueMonth", "dueQuarter",
    "completed", "confirmedOnTime", "reason", "ownerConfirmed", "sources", "date_basis",
})
_VALID_KR_KINDS = (None, *CANONICAL_KR_KINDS)


def render_kr_card_and_state(
    root: Path,
    *,
    fields: Mapping[str, Any],
    area_title: str,
    dir_path: Path,
    parent_title: str | None = None,
    parent_path: Path | None = None,
    context_projects: Sequence[Mapping[str, Any]] = (),
    tasks: Sequence[Mapping[str, Any]] = (),
    criteria_events: Sequence[Mapping[str, Any]] = (),
    weight: str | None = None,
    weight_objective_id: str | None = None,
    now_iso: str | None = None,
    used_paths: set[Path] | None = None,
    stage: bool = True,
) -> dict[str, Any]:
    """Build canonical KR Markdown body, Settings/State payload, and optional staged tx ops."""
    folder = storage.inside_vault(root, KR_KINDS["key_result"])
    body_lines = [
        f'# {storage.markdown_label(fields["title"])}', "",
        storage.markdown_link(area_title, dir_path, folder), "",
        *([storage.markdown_link(parent_title, parent_path, folder), ""]
          if parent_title is not None and parent_path is not None else []),
    ]
    if context_projects:
        body_lines.extend([
            "## Контекстные проекты", "",
            *(f"- {storage.markdown_link(cp['title'], root / str(cp['path']), folder)}" for cp in context_projects), "",
        ])
    body_lines.extend([
        plan_core.LINKED_TASKS_HEADING, "",
        *(f"- {storage.markdown_link(t['title'], root / str(t['path']), folder)}" for t in tasks), "",
    ])
    body = "\n".join(body_lines)
    kr_state: dict[str, Any] = {}
    if tasks:
        kr_state["members"] = [{"id": str(t["id"]), "path": str(t["path"])} for t in tasks]
    if context_projects:
        kr_state["contextProjects"] = [{"id": str(cp["id"]), "path": str(cp["path"])} for cp in context_projects]
    if criteria_events:
        kr_state["criteriaEvents"] = list(criteria_events)
    if weight is not None and weight_objective_id is not None:
        kr_state["weights"] = weights_to_state({("objective", weight_objective_id): (None, weight)})
        kr_state["linksHistory"] = [{
            "updated": now_iso or datetime.now(timezone.utc).isoformat(),
            "kind": "objectiveWeight",
            "id": weight_objective_id,
            "previousWeight": None,
            "weight": weight,
        }]
    if not stage:
        return {"body": body, "kr_state": kr_state}
    identifier = str(fields["id"])
    kr_path, kr_bytes = storage.prepare_record_bytes(root, dict(fields), body, kinds=KR_KINDS)
    if used_paths is not None:
        n = 2
        while kr_path in used_paths or kr_path.exists():
            kr_path = kr_path.with_name(f"{kr_path.stem.rsplit('-', 1)[0] if n > 2 else kr_path.stem}-{n}{kr_path.suffix}")
            n += 1
        used_paths.add(kr_path)
    saved_kr, _ = parse_key_result(kr_path, kr_bytes)
    tx_ops: list[tuple[Any, ...]] = [(kr_path, None, kr_bytes)]
    entries: list[dict[str, Any]] = [
        tx_entry(root, kr_path, None, kr_bytes, record_kind="key_result", record_id=identifier),
    ]
    if kr_state:
        kr_s_path = state_store.state_path(root, "key_result", identifier)
        kr_s_bytes = state_store.serialize("key_result", identifier, kr_state)
        state_store.apply_revision(root, saved_kr, state_bytes=kr_s_bytes)
        tx_ops.append((kr_s_path, None, kr_s_bytes, kr_path))
        entries.append(tx_entry(
            root, kr_s_path, None, kr_s_bytes, record_kind="key_result", record_id=identifier, paired_path=kr_path,
        ))
    else:
        state_store.apply_revision(root, saved_kr, state_bytes=None)
    return {
        "body": body, "kr_state": kr_state, "kr_path": kr_path, "kr_bytes": kr_bytes,
        "saved_kr": saved_kr, "tx_ops": tx_ops, "entries": entries,
    }


def _validate_reason_text(reason: object) -> str:
    if reason is None:
        return ""
    if not isinstance(reason, str) or len(reason) > 600 or any(ord(c) < 32 for c in reason) or len(reason.splitlines()) > 1:
        raise ValueError("Опишите основание одной строкой до 600 символов.")
    return reason.strip()


def _validate_criterion_draft(raw: object, idx: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"Критерий #{idx + 1} должен быть объектом.")
    c_title = require_line(raw.get("title"), "название критерия")
    c_kind = raw.get("kind")
    c_primary = raw.get("primary", False)
    if c_kind not in ("numeric", "boolean") or type(c_primary) is not bool:
        raise ValueError("Выберите числовое условие или подтверждение да/нет.")
    c_period, c_mode = raw.get("period", "point"), raw.get("mode", "once")
    c_ratio, c_prop = raw.get("ratio", False), raw.get("proportional", False)
    if type(c_ratio) is not bool:
        raise ValueError("Укажите логическое значение ratio.")
    c_weight = weight_value(raw.get("weight"))
    c_short = normalize_short_label(raw["shortLabel"]) if "shortLabel" in raw else None
    c_baseline, c_monthly = raw.get("baseline"), raw.get("monthlyTargets")
    if c_kind == "boolean":
        if c_primary or any(raw.get(k) is not None for k in ("unit", "operator", "target", "baseline")):
            raise ValueError("Качественный критерий хранит подтверждение да/нет и его основание.")
        norm_monthly = validate_monthly_targets(c_monthly, kind=c_kind, period=str(c_period), ratio=c_ratio)
        is_prop = validate_proportional(c_prop, kind=c_kind, operator=None, target=None)
        c_unit: str | None = None
        c_op: str | None = None
        c_target: str | None = None
    else:
        c_unit = require_line(raw.get("unit"), "единицу измерения")
        c_op, c_target = check_comparison(raw.get("operator"), raw.get("target"))
        norm_monthly = validate_monthly_targets(c_monthly, kind=c_kind, period=str(c_period), ratio=c_ratio)
        if c_baseline is not None and not isinstance(c_baseline, Mapping):
            raise ValueError("Укажите значение базы, дату и ссылку на строку.")
        is_prop = validate_proportional(
            c_prop, kind=c_kind, operator=c_op, target=c_target,
            baseline=c_baseline if isinstance(c_baseline, Mapping) else None, monthly_targets=norm_monthly,
        )
    settings = options(c_kind, c_unit, c_target, period=str(c_period), mode=str(c_mode), ratio=c_ratio)
    return {
        "title": c_title, "kind": c_kind, "primary": c_primary, "unit": c_unit, "operator": c_op,
        "target": c_target, "weight": c_weight, "shortLabel": c_short,
        "baseline": dict(c_baseline) if isinstance(c_baseline, Mapping) else None,
        "monthlyTargets": norm_monthly or None, "proportional": is_prop,
        "settings": settings, "requestId": raw.get("requestId"),
    }


def _validate_criteria_list(criteria: object) -> list[dict[str, Any]]:
    if isinstance(criteria, (str, bytes, Mapping)) or not isinstance(criteria, Sequence):
        raise ValueError("Критерии должны быть переданы списком.")
    drafts = [_validate_criterion_draft(item, idx) for idx, item in enumerate(criteria)]
    if sum(1 for d in drafts if d["primary"]) > 1:
        raise ValueError("Основной может быть только один критерий КР.")
    with localcontext() as ctx:
        ctx.prec = 600
        if sum((Decimal(d["weight"]) for d in drafts if d["weight"] is not None), Decimal(0)) > Decimal("1"):
            raise ValueError("Сумма весов активных критериев превышает 1. Сначала уменьшите другой вес.")
    return drafts


def _build_criteria_events(
    root: Path, kr_id: str, drafts: Sequence[dict[str, Any]], *,
    request_id: str | None, actor: str, owner_confirmed: bool, reason: str, now_iso: str,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    replayed: dict[str, dict[str, Any]] = {}
    bindings: list[dict[str, Any]] = []
    for idx, d in enumerate(drafts):
        cid_key = d["requestId"] if isinstance(d.get("requestId"), str) and d["requestId"].strip() else f"{request_id or kr_id}:criterion:{idx}"
        cid = criterion_id(kr_id, cid_key)
        params: list[Any] = [d["title"], d["kind"], d["primary"], d["unit"], d["operator"], d["target"]]
        if d["weight"] is not None:
            params.append(["weight", d["weight"]])
        if d["settings"]["period"] != "point":
            params.append(d["settings"])
        if d["monthlyTargets"]:
            params.append(["monthlyTargets", sorted(d["monthlyTargets"].items())])
        if d["proportional"]:
            params.append(["proportional", True])
        if reason or owner_confirmed:
            params.append(["basis", reason or None, owner_confirmed, None, None, None])
        definition: dict[str, Any] = {
            **d["settings"], "id": cid, "event": "define", "kind": d["kind"], "title": d["title"],
            "unit": d["unit"], "operator": d["operator"], "target": d["target"], "primary": d["primary"],
            "changedAt": now_iso, "actor": actor, "ownerConfirmed": actor == "manual" or owner_confirmed,
        }
        if reason:
            definition["reason"] = reason
        if d["weight"] is not None:
            definition["weight"] = d["weight"]
        if d["monthlyTargets"]:
            definition["monthlyTargets"] = d["monthlyTargets"]
        if d["proportional"]:
            definition["proportional"] = True
        baseline_events: list[dict[str, Any]] = []
        if d["baseline"] is not None:
            base = d["baseline"]
            obs = check_observation(root, definition, base.get("value"), base.get("date"), base.get("source"),
                                    baseline=True, literal_span=base.get("literal_span"))
            checked = obs["source"]
            span = checked.get("literal_span")
            params.append([obs["value"], obs["date"], checked["id"], checked["ref"], checked["quote"], *([span] if span is not None else ())])
            baseline_events.append({"id": cid, "event": "baseline", **obs})
        definition["requestHash"] = _sha256_bytes(json.dumps(params, sort_keys=True).encode())
        raw_events = [definition, *baseline_events]
        if d.get("shortLabel"):
            raw_events.append({
                "id": cid, "event": "rename", "fromTitle": d["title"], "title": d["title"],
                "shortLabel": d["shortLabel"], "changedAt": now_iso, "actor": actor,
            })
            bindings.append({"resultId": kr_id, "criterionId": "primary" if d["primary"] else cid,
                             "owner": "result", "points": [], "shortLabel": d["shortLabel"]})
        for raw_ev in raw_events:
            ev = event_to_state(raw_ev)
            replay_event(replayed, ev)
            events.append(ev)
    return events, replayed, bindings


def _validate_outcome_input(
    outcome: object, *, kr_kind: str | None, objective_id: str | None, owner_confirmed: bool, reason: str,
) -> dict[str, Any] | None:
    if outcome is None and kr_kind is None:
        return None
    if objective_id is None:
        raise ValueError("Сроки и тип КР в плане можно задать только при привязке к цели плана.")
    if outcome is not None and not isinstance(outcome, Mapping):
        raise ValueError("Параметр outcome должен быть объектом.")
    raw = dict(outcome or {})
    unknown = set(raw) - _ALLOWED_OUTCOME_KEYS
    if unknown:
        raise ValueError(f"Неизвестные поля outcome: {', '.join(sorted(unknown))}")
    if kr_kind is not None and raw.get("mode") is not None and raw.get("mode") != kr_kind:
        raise ValueError("Тип КР krKind расходится с outcome.mode.")
    mode = kr_kind or raw.get("mode") or "deadline"
    if mode not in KR_OUTCOME_MODES:
        raise ValueError("Укажите корректный тип КР: deadline, monthly_metric или quarterly_metric.")
    if mode in ("monthly_metric", "quarterly_metric") and (raw.get("due") or raw.get("dueMonth") or raw.get("proposedMonth")):
        raise ValueError("Для ежемесячной или квартальной метрики срок сдачи (due, dueMonth, proposedMonth) запрещён.")
    out_reason = _validate_reason_text(raw.get("reason")) if "reason" in raw else reason
    out_confirmed = raw.get("ownerConfirmed", owner_confirmed)
    if type(out_confirmed) is not bool:
        raise ValueError("Укажите логическое значение ownerConfirmed.")
    return {
        "mode": mode, "start": raw.get("start") or None, "due": raw.get("due") or None,
        "dueMonth": raw.get("dueMonth") or None, "dueQuarter": raw.get("dueQuarter") or None,
        "completed": raw.get("completed") or None, "confirmedOnTime": bool(raw.get("confirmedOnTime", False)),
        "reason": out_reason, "ownerConfirmed": out_confirmed, "sources": list(raw.get("sources") or []),
        **({"date_basis": raw["date_basis"]} if "date_basis" in raw and raw["date_basis"] is not None else {}),
    }


def _validate_create_inputs(
    *, title: str, request_id: str | None, objective_id: str | None, objective: str | None,
    direction: str | None, kr_kind: str | None, unit: str | None, target: object,
    weight: str | int | float | None, context_project_id: str | None, task_ids: Sequence[str],
    outcome: Mapping[str, Any] | None, criteria: Sequence[Mapping[str, Any]],
    owner_confirmed: bool, reason: str, actor: str,
) -> dict[str, Any]:
    fields: dict[str, Any] = {"type": "key_result", "schema_version": 1, "title": require_line(title, "название результата")}
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора создания КР (manual или ai).")
    if type(owner_confirmed) is not bool:
        raise ValueError("Укажите логическое значение owner_confirmed.")
    clean_reason = _validate_reason_text(reason)
    if kr_kind not in _VALID_KR_KINDS:
        raise ValueError("Выберите тип КР: deadline, monthly_metric или quarterly_metric.")
    if objective_id is not None:
        if objective is not None or direction is not None:
            raise ValueError("Для цели по ID направление и название читаются из её карточки.")
        fields["objective_id"] = require_line(objective_id, "ID цели")
    else:
        fields["objective"] = require_line(objective, "цель")
        fields["direction"] = require_line(direction, "ID направления")
    norm_weight: str | None = None
    if weight is not None:
        if objective_id is None:
            raise ValueError("Вес КР можно указать только для КР цели плана.")
        if type(weight) is bool:
            raise ValueError("Вес КР должен быть числом от 0 до 1.")
        norm_weight = bounded_number(weight, 1)
    clean_project_id = require_line(context_project_id, "ID контекстного проекта") if context_project_id is not None else None
    if isinstance(task_ids, (str, bytes, Mapping)) or not isinstance(task_ids, Sequence):
        raise ValueError("Передайте список ID существующих задач.")
    ids = list(dict.fromkeys(require_line(k, "ID задачи") for k in task_ids))
    drafts = _validate_criteria_list(criteria)
    primary_draft = next((d for d in drafts if d["primary"]), None)
    if primary_draft is not None:
        if unit is not None and require_line(unit, "единицу измерения") != primary_draft["unit"]:
            raise ValueError("Единица измерения КР расходится с основным критерием.")
        if target is not None and parse_number(target) != primary_draft["target"]:
            raise ValueError("Целевое значение КР расходится с основным критерием.")
        fields.update(unit=primary_draft["unit"], target=primary_draft["target"])
    else:
        if unit is not None:
            fields["unit"] = require_line(unit, "единицу измерения")
        elif target is not None:
            raise ValueError("Для числового ориентира укажите единицу измерения.")
        if target is not None:
            fields["target"] = parse_number(target)
    norm_outcome = _validate_outcome_input(
        outcome, kr_kind=kr_kind, objective_id=objective_id, owner_confirmed=owner_confirmed, reason=clean_reason,
    )
    id_payload: dict[str, Any] = {
        "fields": fields, "taskIds": ids, "krKind": kr_kind, "outcome": norm_outcome,
        "criteria": [{k: v for k, v in d.items() if k != "requestId"} for d in drafts],
        "weight": norm_weight, "contextProjectId": clean_project_id,
        "ownerConfirmed": owner_confirmed, "reason": clean_reason, "actor": actor,
    }
    identifier = request_identity("key-result", request_id, fields, id_payload)
    fields["id"] = identifier
    fp = str(fields.get("creation_hash") or _sha256_bytes(json.dumps(id_payload, sort_keys=True).encode("utf-8")))
    return {
        "fields": fields, "ids": ids, "drafts": drafts, "norm_weight": norm_weight,
        "clean_project_id": clean_project_id, "norm_outcome": norm_outcome,
        "clean_reason": clean_reason, "identifier": identifier, "fp": fp,
    }


def _build_in_memory_receipt(
    root: Path, *, kr_path: Path, saved_kr: Record, parent: Objective | None, ids: list[str],
    tasks_info: list[dict[str, Any]], proj_receipt: list[dict[str, Any]], staged_criteria: dict[str, dict[str, Any]],
    norm_weight: str | None, outcome_event: dict[str, Any] | None, short_labels: Mapping[str, str],
) -> dict[str, Any]:
    crit_summary = summarize_criteria(root, saved_kr, [], True, criteria=staged_criteria)
    for c in crit_summary["criteria"]:
        key = "primary" if c.get("primary") else c["id"]
        if key in short_labels:
            c["shortLabel"] = short_labels[key]
    kr_kind = effective_kr_kind(outcome_event, list(staged_criteria.values()), saved_kr)
    result: dict[str, Any] = {
        "id": saved_kr["id"], "title": saved_kr["title"],
        "objective": parent["title"] if parent else saved_kr["objective"],
        "direction": parent["direction"] if parent else saved_kr["direction"],
        "unit": saved_kr["unit"], "objectiveId": saved_kr.get("objective_id"),
        "planId": parent["planId"] if parent else None, "path": kr_path.relative_to(root).as_posix(),
        "revision": saved_kr["revision"], "target": saved_kr.get("target"),
        "targetLine": saved_kr["field_lines"]["target"] if saved_kr.get("target") is not None else None,
        "measurement": None, "tasks": tasks_info, "tasksTotal": len(ids), "taskIds": ids,
        "history": [], "contextProjects": proj_receipt, **crit_summary,
        "weight": norm_weight, "taskWeights": {}, "krKind": kr_kind, "applied": True, "replayed": False,
    }
    if outcome_event is not None:
        result["outcome"] = {
            **{k: v for k, v in outcome_event.items() if k != "sources"},
            "sources": [observation_reference(root, s, records={}) for s in outcome_event.get("sources", ())],
        }
    return result


def _replay_result(root: Path, path: Path, record: Record, fp: str) -> dict[str, Any]:
    planning = plan_core.PlanStore(root, readiness_api)
    parent = next((o for o in iter_objectives(root) if o["id"] == record["objective_id"]), None) if record.get("objective_id") else None
    ids, _ = plan_core.membership(record["body"], root=root, record=record, card_path=path)
    tasks_by_id = {
        r["id"]: {"id": r["id"], "title": r["title"], "path": p.relative_to(root).as_posix(),
                  **({"project": r["project"]} if r.get("project") else {})}
        for p, _, r, _ in planning.entries("task", set(ids))
    } if ids else {}
    tasks_info = [tasks_by_id.get(k, {"id": k, "title": None, "path": None, "missing": True}) for k in ids]
    rows, _ = read_ledger(record, root=root)
    history = sorted((row for _, row in reversed(rows)), key=lambda row: row["date"])
    crit_summary = summarize_criteria(root, record, history, True)
    outcome_val = None
    if parent is not None:
        outcomes = plan_outcomes.outcome_events(root, parent["planId"])
        if entries := effective_history(outcomes.get("result/" + record["id"], ()), "changedOn"):
            outcome_val = plan_outcomes.project_outcome(root, entries)
    kr_kind = effective_kr_kind(outcome_val, crit_summary["criteria"], record)
    receipt: dict[str, Any] = {
        "id": record["id"], "title": record["title"],
        "objective": parent["title"] if parent else record["objective"],
        "direction": parent["direction"] if parent else record["direction"],
        "unit": record["unit"], "objectiveId": record.get("objective_id"),
        "planId": parent["planId"] if parent else None, "path": path.relative_to(root).as_posix(),
        "revision": record["revision"], "target": record.get("target"),
        "targetLine": record["field_lines"]["target"] if record.get("target") is not None else None,
        "measurement": latest_observation(history), "tasks": tasks_info, "tasksTotal": len(ids), "taskIds": ids,
        "history": history, "contextProjects": okr_links.context_projects(root, record),
        **crit_summary, **weight_fields(record, root=root), "krKind": kr_kind, "applied": True, "replayed": True,
    }
    if outcome_val is not None:
        receipt["outcome"] = outcome_val
    return {
        "tx_ops": [], "entries": [], "guards": [], "target_kind": "key_result", "target_id": record["id"],
        "summary": {"action": "okr.create", "title": record["title"], "objectiveId": record.get("objective_id"),
                    "planId": parent["planId"] if parent else None, "krKind": kr_kind, "replayed": True,
                    "updatedPaths": [], "entryCount": 0},
        "result": receipt, "request_fingerprint": fp,
    }


def _stage_create_tx(
    vault_root: Path, parsed: dict[str, Any], *,
    request_id: str | None, objective_id: str | None, owner_confirmed: bool, actor: str,
) -> dict[str, Any]:
    fields, ids, drafts = parsed["fields"], parsed["ids"], parsed["drafts"]
    norm_weight, clean_project_id, norm_outcome = parsed["norm_weight"], parsed["clean_project_id"], parsed["norm_outcome"]
    clean_reason, identifier, fp = parsed["clean_reason"], parsed["identifier"], parsed["fp"]

    planning = plan_core.PlanStore(vault_root, readiness_api)
    parent: Objective | None = None
    plan_record: Record | None = None
    if objective_id is not None:
        parent = next((o for o in iter_objectives(vault_root) if o["id"] == fields["objective_id"]), None)
        if parent is None:
            raise FileNotFoundError(f"Цель не найдена: {fields['objective_id']}")
        _, _, plan_record, _ = planning.find("plan", parent["planId"])
        if plan_core.closed_metadata(plan_record) is not None:
            raise storage.ConflictError("План закрыт. Выберите активный план.")
        okr_links.check_initiatives(vault_root, plan_record, ids)
        fields.update(objective=parent["title"], direction=parent["direction"])
        if norm_weight is not None:
            others = [weight_fields(kr, root=vault_root)["weight"] for _, _, kr, _ in iter_key_results(vault_root, {parent["id"]})]
            with localcontext() as ctx:
                ctx.prec = 600
                if Decimal(norm_weight) + sum((Decimal(w) for w in others if w is not None), Decimal(0)) > Decimal("1") + Decimal("1e-6"):
                    raise ValueError("Сумма весов КР в цели превышает 1.")

    dir_path = storage.find_record(vault_root, fields["direction"])
    area = storage.read_record(dir_path)
    if area["type"] != "direction":
        raise ValueError("Укажите ID существующего направления.")
    proj_rec: Record | None = None
    proj_path: Path | None = None
    if clean_project_id is not None:
        proj_path = storage.find_record(vault_root, clean_project_id)
        proj_rec = storage.read_record(proj_path)
        if proj_rec["type"] != "project":
            raise ValueError("Выберите существующий проект для контекста КР.")

    tasks_info: list[dict[str, Any]] = []
    for tid in ids:
        t_info = planning.task(tid)
        tasks_info.append({"id": t_info["id"], "title": t_info["title"], "path": t_info["path"],
                           **({"project": t_info["project"]} if t_info.get("project") else {})})

    now_iso = datetime.now(timezone.utc).isoformat()
    criteria_events, staged_criteria, new_bindings = _build_criteria_events(
        vault_root, identifier, drafts, request_id=request_id,
        actor=actor, owner_confirmed=owner_confirmed, reason=clean_reason, now_iso=now_iso,
    )
    outcome_event: dict[str, Any] | None = None
    if norm_outcome is not None:
        payload: dict[str, Any] = {
            "start": norm_outcome["start"], "mode": norm_outcome["mode"], "due": norm_outcome["due"],
            "dueQuarter": norm_outcome["dueQuarter"], "completed": norm_outcome["completed"],
            "confirmedOnTime": norm_outcome["confirmedOnTime"], "reason": norm_outcome["reason"],
            "actor": actor, "sources": norm_outcome["sources"], "changedOn": calendar_date.today().isoformat(),
            **({"dueMonth": norm_outcome["dueMonth"]} if norm_outcome["dueMonth"] is not None else {}),
            **({"ownerConfirmed": True} if norm_outcome["ownerConfirmed"] else {}),
            **({"date_basis": norm_outcome["date_basis"]} if "date_basis" in norm_outcome else {}),
        }
        outcome_event = plan_outcomes.prepare_outcome(vault_root, payload, {})

    proj_receipt: list[dict[str, Any]] = []
    if clean_project_id is not None and proj_path is not None and proj_rec is not None:
        proj_receipt.append({"id": clean_project_id, "title": proj_rec["title"], "path": proj_path.relative_to(vault_root).as_posix()})
    rendered = render_kr_card_and_state(
        vault_root, fields=fields, area_title=area["title"], dir_path=dir_path,
        parent_title=parent["title"] if parent else None,
        parent_path=(vault_root / parent["path"]) if parent else None,
        context_projects=proj_receipt, tasks=tasks_info, criteria_events=criteria_events,
        weight=norm_weight, weight_objective_id=parent["id"] if parent else None, now_iso=now_iso,
    )
    kr_path, saved_kr = rendered["kr_path"], rendered["saved_kr"]
    tx_ops: list[tuple[Any, ...]] = rendered["tx_ops"]
    entries: list[dict[str, Any]] = rendered["entries"]

    if parent is not None and plan_record is not None:
        plan_updates: dict[str, Any] = {}
        if outcome_event is not None:
            streams = dict(plan_outcomes.outcome_events(vault_root, plan_record["id"]))
            streams["result/" + identifier] = [outcome_event]
            plan_updates["outcomeHistory"] = streams
        if new_bindings:
            plan_updates["metricBindings"] = [*metric_bindings(vault_root, plan_record["id"]), *new_bindings]
        existing_order = read_plan_order(vault_root, plan_record["id"])
        res_map = dict(existing_order.get("resultOrder") or {})
        disk_krs = [kr["id"] for _, _, kr, _ in iter_key_results(vault_root, {parent["id"]})]
        obj_order = list(res_map.get(parent["id"]) or disk_krs)
        for kid in (*disk_krs, identifier):
            if kid not in obj_order:
                obj_order.append(kid)
        res_map[parent["id"]] = obj_order
        plan_updates["planOrder"] = {**existing_order, "resultOrder": res_map}
        p_s_path, p_s_before, p_s_after = state_store.prepare_domains(vault_root, "plan", plan_record["id"], plan_updates)
        if p_s_before != p_s_after:
            tx_ops.append((p_s_path, p_s_before, p_s_after))
            entries.append(tx_entry(vault_root, p_s_path, p_s_before, p_s_after, record_kind="plan", record_id=plan_record["id"]))

    short_labels = {b["criterionId"]: b["shortLabel"] for b in new_bindings if b.get("shortLabel")}
    receipt = _build_in_memory_receipt(
        vault_root, kr_path=kr_path, saved_kr=saved_kr, parent=parent, ids=ids, tasks_info=tasks_info,
        proj_receipt=proj_receipt, staged_criteria=staged_criteria, norm_weight=norm_weight,
        outcome_event=outcome_event, short_labels=short_labels,
    )
    return {
        "tx_ops": tx_ops, "entries": entries, "guards": tx_guards(entries),
        "target_kind": "key_result", "target_id": identifier,
        "summary": {"action": "okr.create", "title": saved_kr["title"], "objectiveId": saved_kr.get("objective_id"),
                    "planId": parent["planId"] if parent else None, "krKind": receipt["krKind"], "actor": actor,
                    "updatedPaths": [e["rel_path"] for e in entries], "entryCount": len(entries)},
        "result": receipt, "request_fingerprint": fp,
    }


def prepare_create_kr(
    root: Path | str, *, title: str, request_id: str | None = None, objective_id: str | None = None,
    objective: str | None = None, direction: str | None = None, kr_kind: str | None = None,
    unit: str | None = None, target: object = None, weight: str | int | float | None = None,
    context_project_id: str | None = None, task_ids: Sequence[str] = (),
    outcome: Mapping[str, Any] | None = None, criteria: Sequence[Mapping[str, Any]] = (),
    owner_confirmed: bool = False, reason: str = "", actor: str = "manual",
) -> dict[str, Any]:
    """Validate all inputs and stage unified KR creation without writing to disk."""
    vault_root = Path(root).expanduser().resolve()
    parsed = _validate_create_inputs(
        title=title, request_id=request_id, objective_id=objective_id, objective=objective,
        direction=direction, kr_kind=kr_kind, unit=unit, target=target, weight=weight,
        context_project_id=context_project_id, task_ids=task_ids, outcome=outcome,
        criteria=criteria, owner_confirmed=owner_confirmed, reason=reason, actor=actor,
    )
    identifier = parsed["identifier"]
    with storage.write_lock(vault_root):
        if request_id is not None:
            existing = next((row for row in iter_key_results(vault_root) if row[2]["id"] == identifier), None)
            if existing is not None:
                ex_path, _, ex_rec, _ = existing
                if ex_rec.get("creation_hash") != parsed["fields"]["creation_hash"]:
                    raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
                return _replay_result(vault_root, ex_path, ex_rec, parsed["fp"])
        if state_store.has_state(vault_root, "key_result", identifier):
            raise storage.ConflictError("Состояние карточки уже существует. Проверьте её ID.")
        return _stage_create_tx(
            vault_root, parsed, request_id=request_id, objective_id=objective_id,
            owner_confirmed=owner_confirmed, actor=actor,
        )


def create_kr(
    root: Path | str, *, title: str, request_id: str | None = None, objective_id: str | None = None,
    objective: str | None = None, direction: str | None = None, kr_kind: str | None = None,
    unit: str | None = None, target: object = None, weight: str | int | float | None = None,
    context_project_id: str | None = None, task_ids: Sequence[str] = (),
    outcome: Mapping[str, Any] | None = None, criteria: Sequence[Mapping[str, Any]] = (),
    owner_confirmed: bool = False, reason: str = "", actor: str = "manual",
) -> dict[str, Any]:
    """Atomically create a KR card and all associated state under a single write lock."""
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        prepared = prepare_create_kr(
            vault_root, title=title, request_id=request_id, objective_id=objective_id,
            objective=objective, direction=direction, kr_kind=kr_kind, unit=unit, target=target,
            weight=weight, context_project_id=context_project_id, task_ids=task_ids,
            outcome=outcome, criteria=criteria, owner_confirmed=owner_confirmed, reason=reason, actor=actor,
        )
        if prepared["tx_ops"]:
            storage.publish_transaction(vault_root, prepared["tx_ops"])
        return dict(prepared["result"])
