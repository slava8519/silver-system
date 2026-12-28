"""Explicit planOrder persistence and krKind-banded board sorting."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
from pathlib import Path
from typing import Any

from ..core import state_store, storage
from ..work import api as plan_core
from .monthly_metrics import effective_kr_kind
from .okr_core import iter_key_results, iter_objectives, require_line, valid_revision
from .okr_criteria_events import tx_entry, tx_guards


KR_KIND_BAND_ORDER: dict[str, int] = {
    "monthly_metric": 0,
    "quarterly_metric": 1,
    "deadline": 2,
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_id_list(raw: object, label: str, *, allow_empty: bool = True) -> list[str]:
    if isinstance(raw, (str, bytes, Mapping)) or not isinstance(raw, Sequence):
        raise ValueError(f"Параметр {label} должен быть списком идентификаторов.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw:
        ident = require_line(item, f"ID в {label}")
        if ident in seen:
            raise ValueError(f"Повторяющийся ID в {label}: {ident}")
        seen.add(ident)
        cleaned.append(ident)
    if not allow_empty and not cleaned:
        raise ValueError(f"Список {label} не должен быть пустым.")
    return cleaned


def validate_plan_order(raw: object) -> dict[str, Any]:
    """Validate stored planOrder structure in Settings/State/plans/<plan_id>.json."""
    if not isinstance(raw, Mapping):
        raise storage.ConflictError("Проверьте порядок плана planOrder в состоянии плана.")
    result: dict[str, Any] = {}
    if "objectiveOrder" in raw and raw["objectiveOrder"] is not None:
        obj_raw = raw["objectiveOrder"]
        if not isinstance(obj_raw, list) or not all(isinstance(x, str) and x.strip() for x in obj_raw):
            raise storage.ConflictError("Проверьте порядок целей objectiveOrder в состоянии плана.")
        result["objectiveOrder"] = [str(x) for x in obj_raw]
    if "resultOrder" in raw and raw["resultOrder"] is not None:
        res_raw = raw["resultOrder"]
        if not isinstance(res_raw, Mapping):
            raise storage.ConflictError("Проверьте порядок КР resultOrder в состоянии плана.")
        clean_res: dict[str, list[str]] = {}
        for k, v in res_raw.items():
            if not isinstance(k, str) or not k.strip() or not isinstance(v, list) or not all(
                isinstance(x, str) and x.strip() for x in v
            ):
                raise storage.ConflictError("Проверьте порядок КР resultOrder в состоянии плана.")
            clean_res[k] = [str(x) for x in v]
        result["resultOrder"] = clean_res
    return result


def read_plan_order(root: Path, plan_id: str) -> dict[str, Any]:
    """Read planOrder from Settings/State/plans/<plan_id>.json, returning {} when absent."""
    present, raw = state_store.get_domain(root, "plan", plan_id, "planOrder")
    if not present or raw is None:
        return {}
    return validate_plan_order(raw)


def _result_kind(result: Mapping[str, Any], effective_kind_fn: Callable[..., str]) -> str:
    kind = result.get("krKind")
    if isinstance(kind, str) and kind in KR_KIND_BAND_ORDER:
        return kind
    return str(effective_kind_fn(result.get("outcome"), result.get("criteria"), result))


def sort_objective_results(
    results: Sequence[dict[str, Any]],
    result_order: Sequence[str] | None,
    *,
    effective_kind_fn: Callable[..., str] = effective_kr_kind,
) -> list[dict[str, Any]]:
    """Group one objective's KRs by krKind band and sort within each band by resultOrder."""
    rank = {str(kr_id): idx for idx, kr_id in enumerate(result_order or ())}
    fallback = len(rank)
    indexed = list(enumerate(results))
    indexed.sort(
        key=lambda pair: (
            KR_KIND_BAND_ORDER.get(_result_kind(pair[1], effective_kind_fn), 2),
            rank.get(str(pair[1].get("id", "")), fallback),
            pair[0],
        )
    )
    return [row for _, row in indexed]


def sort_plan_board(
    objectives: Sequence[dict[str, Any]],
    plan_order: Mapping[str, Any] | None,
    *,
    effective_kind_fn: Callable[..., str] = effective_kr_kind,
) -> list[dict[str, Any]]:
    """Sort objectives and KRs by planOrder when present; preserve legacy order untouched when absent."""
    if not isinstance(plan_order, Mapping):
        return list(objectives)
    obj_order = plan_order.get("objectiveOrder") or ()
    res_order_map = plan_order.get("resultOrder") or {}
    if not obj_order and not res_order_map:
        return list(objectives)
    obj_rank = {str(obj_id): idx for idx, obj_id in enumerate(obj_order)}
    fallback = len(obj_rank)
    indexed = list(enumerate(objectives))
    indexed.sort(key=lambda pair: (obj_rank.get(str(pair[1].get("id", "")), fallback), pair[0]))
    sorted_goals: list[dict[str, Any]] = []
    for _, goal in indexed:
        goal_id = str(goal.get("id", ""))
        sorted_goals.append({
            **goal,
            "results": sort_objective_results(
                goal.get("results", ()),
                res_order_map.get(goal_id) if isinstance(res_order_map, Mapping) else None,
                effective_kind_fn=effective_kind_fn,
            ),
        })
    return sorted_goals


def prepare_okr_order(
    root: Path | str,
    plan_id: str,
    *,
    objective_order: Sequence[str] | None = None,
    objective_id: str | None = None,
    result_order: Sequence[str] | None = None,
    revision: str | None = None,
    actor: str = "manual",
) -> dict[str, Any]:
    """Validate and stage planOrder update in Settings/State/plans/<plan_id>.json without writing."""
    vault_root = Path(root).expanduser().resolve()
    clean_plan_id = require_line(plan_id, "ID плана")
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора изменения порядка (manual или ai).")
    if revision is not None:
        valid_revision(revision)
    if objective_order is None and objective_id is None and result_order is None:
        raise ValueError("Укажите порядок целей (objectiveOrder) или порядок КР цели (objectiveId и resultOrder).")
    if (objective_id is None) != (result_order is None):
        raise ValueError("Для изменения порядка КР укажите вместе objectiveId и resultOrder.")
    clean_obj_order = (
        _validate_id_list(objective_order, "objectiveOrder")
        if objective_order is not None
        else None
    )
    clean_obj_id = require_line(objective_id, "ID цели") if objective_id is not None else None
    clean_res_order = (
        _validate_id_list(result_order, "resultOrder")
        if result_order is not None
        else None
    )

    with storage.write_lock(vault_root):
        _, _, plan_record, _ = plan_core.PlanCards(vault_root).find("plan", clean_plan_id)
        if plan_core.closed_metadata(plan_record) is not None:
            raise storage.ConflictError("План закрыт. Порядок элементов изменить нельзя.")
        if revision is not None and plan_record["revision"] != revision:
            raise storage.ConflictError("План изменился. Перечитайте его перед изменением порядка.")

        plan_objectives = {o["id"]: o for o in iter_objectives(vault_root, {clean_plan_id})}
        if clean_obj_order is not None:
            unknown_objs = [oid for oid in clean_obj_order if oid not in plan_objectives]
            if unknown_objs:
                raise ValueError(f"Указаны цели, не принадлежащие плану {clean_plan_id}: {', '.join(unknown_objs)}")
        if clean_obj_id is not None and clean_res_order is not None:
            if clean_obj_id not in plan_objectives:
                raise ValueError(f"Цель {clean_obj_id} не принадлежит плану {clean_plan_id}.")
            obj_kr_ids = {kr["id"] for _, _, kr, _ in iter_key_results(vault_root, {clean_obj_id})}
            unknown_krs = [kid for kid in clean_res_order if kid not in obj_kr_ids]
            if unknown_krs:
                raise ValueError(f"Указаны КР, не принадлежащие цели {clean_obj_id}: {', '.join(unknown_krs)}")

        existing_order = read_plan_order(vault_root, clean_plan_id)
        updated_order: dict[str, Any] = dict(existing_order)
        if clean_obj_order is not None:
            updated_order["objectiveOrder"] = clean_obj_order
        if clean_obj_id is not None and clean_res_order is not None:
            res_map = dict(existing_order.get("resultOrder") or {})
            res_map[clean_obj_id] = clean_res_order
            updated_order["resultOrder"] = res_map

        fp = _sha256_bytes(json.dumps({
            "command": "okr.order",
            "planId": clean_plan_id,
            "objectiveOrder": clean_obj_order,
            "objectiveId": clean_obj_id,
            "resultOrder": clean_res_order,
            "actor": actor,
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))

        s_path, s_before, s_after = state_store.prepare_domains(
            vault_root, "plan", clean_plan_id, {"planOrder": updated_order},
        )
        if s_before == s_after:
            return {
                "tx_ops": [],
                "entries": [],
                "guards": [],
                "target_kind": "plan",
                "target_id": clean_plan_id,
                "summary": {
                    "action": "okr.order",
                    "planId": clean_plan_id,
                    "objectiveId": clean_obj_id,
                    "actor": actor,
                    "updatedPaths": [],
                    "entryCount": 0,
                },
                "result": {
                    "id": clean_plan_id,
                    "revision": plan_record["revision"],
                    "planOrder": updated_order,
                    "applied": True,
                    "changed": False,
                    "updatedPaths": [],
                },
                "request_fingerprint": fp,
            }

        new_rev = state_store.effective_revision(
            vault_root, "plan", clean_plan_id, plan_record["md_revision"], state_bytes=s_after,
        )
        entries = [tx_entry(vault_root, s_path, s_before, s_after, record_kind="plan", record_id=clean_plan_id)]
        return {
            "tx_ops": [(s_path, s_before, s_after)],
            "entries": entries,
            "guards": tx_guards(entries),
            "target_kind": "plan",
            "target_id": clean_plan_id,
            "summary": {
                "action": "okr.order",
                "planId": clean_plan_id,
                "objectiveId": clean_obj_id,
                "actor": actor,
                "updatedPaths": [entries[0]["rel_path"]],
                "entryCount": 1,
            },
            "result": {
                "id": clean_plan_id,
                "revision": new_rev,
                "planOrder": updated_order,
                "applied": True,
                "changed": True,
                "updatedPaths": [entries[0]["rel_path"]],
            },
            "request_fingerprint": fp,
        }


def set_okr_order(
    root: Path | str,
    plan_id: str,
    *,
    objective_order: Sequence[str] | None = None,
    objective_id: str | None = None,
    result_order: Sequence[str] | None = None,
    revision: str | None = None,
    actor: str = "manual",
) -> dict[str, Any]:
    """Atomically update planOrder for objectives or one objective's KRs."""
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        prepared = prepare_okr_order(
            vault_root,
            plan_id,
            objective_order=objective_order,
            objective_id=objective_id,
            result_order=result_order,
            revision=revision,
            actor=actor,
        )
        if prepared["tx_ops"]:
            storage.publish_transaction(vault_root, prepared["tx_ops"])
        return dict(prepared["result"])
