"""Atomic batch weight allocation for objective KRs and KR initiatives."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
from typing import Any

from ..core import state_store, storage
from ..work import api as plan_core
from .contracts import CardEntry
from .okr_core import (
    check_revision,
    check_write_base,
    iter_key_results,
    iter_objectives,
    require_line,
    valid_revision,
)
from ..core.api import build_file_guards as tx_guards, build_tx_entry as tx_entry
from .okr_readiness import bounded_number, plain_decimal, read_weights, weights_to_state
from .weight_history import link_history


_TOLERANCE = Decimal("1e-6")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_batch_items(
    items: object,
    *,
    allow_partial: bool,
) -> list[tuple[str, str | None]]:
    if isinstance(items, (str, bytes, Mapping)) or not isinstance(items, Sequence) or not items:
        raise ValueError("Передайте непустой список элементов [{id, weight}].")
    parsed: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for row in items:
        if not isinstance(row, Mapping) or "weight" not in row:
            raise ValueError("Каждый элемент весов должен содержать поля id и weight.")
        item_id = require_line(row.get("id"), "ID элемента")
        if item_id in seen:
            raise ValueError(f"Повторяющийся ID элемента в пакете весов: {item_id}")
        seen.add(item_id)
        raw_w = row["weight"]
        if raw_w is None:
            if not allow_partial:
                raise ValueError("Укажите вес от 0 до 1 для каждого элемента.")
            parsed.append((item_id, None))
        else:
            if type(raw_w) is bool:
                raise ValueError("Вес должен быть числом от 0 до 1.")
            parsed.append((item_id, bounded_number(raw_w, 1)))
    return parsed


def _validate_weight_sum(total: Decimal, *, allow_partial: bool) -> None:
    if allow_partial:
        if total > Decimal("1") + _TOLERANCE:
            raise ValueError(f"Сумма весов ({plain_decimal(total)}) превышает 1.")
        return
    if abs(total - Decimal("1")) > _TOLERANCE:
        raise ValueError(
            f"Сумма весов должна равняться 1.0 (получено {plain_decimal(total)})."
        )


def _plan_exclusions(plan_record: Mapping[str, Any], root: Path) -> tuple[set[str], set[str]]:
    excluded_krs: set[str] = set()
    excluded_tasks: set[str] = set()
    for dec in plan_core.decisions(plan_record, root=root):
        if dec.get("kind") == "key_result":
            excluded_krs.add(str(dec["id"]))
        elif dec.get("kind") == "task":
            excluded_tasks.add(str(dec["id"]))
    return excluded_krs, excluded_tasks


def _prepare_objective_weights(
    vault_root: Path,
    owner_id: str,
    parsed_items: list[tuple[str, str | None]],
    *,
    allow_partial: bool,
    revision: str | None,
    preview: bool,
    token: str | None,
    actor: str,
    fp: str,
) -> dict[str, Any]:
    goal = next((o for o in iter_objectives(vault_root) if o["id"] == owner_id), None)
    if goal is None:
        raise FileNotFoundError(f"Цель не найдена: {owner_id}")
    _, _, plan_record, _ = plan_core.PlanCards(vault_root).find("plan", goal["planId"])
    if plan_core.closed_metadata(plan_record) is not None:
        raise storage.ConflictError("План закрыт. Веса изменить нельзя.")
    if revision is not None and revision not in (goal["revision"], plan_record["revision"]):
        raise storage.ConflictError("Цель или план изменились. Перечитайте данные перед изменением весов.")

    kr_entries: dict[str, CardEntry] = {
        kr["id"]: (p, data, kr, header)
        for p, data, kr, header in iter_key_results(vault_root, {owner_id})
    }
    item_map = dict(parsed_items)
    unknown = [kid for kid in item_map if kid not in kr_entries]
    if unknown:
        raise ValueError(f"Указаны КР, не принадлежащие цели {owner_id}: {', '.join(unknown)}")

    excluded_krs, _ = _plan_exclusions(plan_record, vault_root)
    existing_weights: dict[str, Any] = {}
    token_parts: list[list[Any]] = []
    other_weights: list[str] = []
    for kid in sorted(kr_entries):
        _, _, kr_rec, _ = kr_entries[kid]
        weights = read_weights(kr_rec, root=vault_root)
        existing_weights[kid] = weights
        prev = weights.get(("objective", owner_id))
        prev_val = prev[1] if prev else None
        token_parts.append([kid, kr_rec["revision"], prev_val])
        if kid not in item_map and kid not in excluded_krs and prev_val is not None:
            other_weights.append(prev_val)

    with localcontext() as ctx:
        ctx.prec = 600
        total_sum = sum((Decimal(w) for _, w in parsed_items if w is not None), Decimal(0))
        total_sum += sum((Decimal(w) for w in other_weights), Decimal(0))
    _validate_weight_sum(total_sum, allow_partial=allow_partial)

    preview_token = _sha256_bytes(json.dumps(
        [fp, goal["revision"], plan_record["revision"], token_parts],
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8"))
    if not preview and token is not None and token != preview_token:
        raise storage.ConflictError("Условия распределения весов изменились. Повторите предпросмотр.")

    tx_ops: list[tuple[Any, ...]] = []
    entries: list[dict[str, Any]] = []
    revisions: dict[str, str] = {}
    result_items: list[dict[str, Any]] = []
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for kid, new_w in parsed_items:
        entry = kr_entries[kid]
        _, _, kr_rec, _ = entry
        weights = existing_weights[kid]
        key = ("objective", owner_id)
        prev = weights.get(key)
        prev_w = prev[1] if prev else None
        result_items.append({"id": kid, "previousWeight": prev_w, "weight": new_w})
        if prev_w == new_w:
            revisions[kid] = kr_rec["revision"]
            continue
        if preview:
            revisions[kid] = kr_rec["revision"]
            continue
        updated_weights = dict(weights)
        if new_w is None:
            updated_weights.pop(key, None)
        else:
            updated_weights[key] = (None, new_w)
        history = link_history(vault_root, kid)
        history.append({
            "updated": stamp, "kind": "objectiveWeight", "id": owner_id,
            "previousWeight": prev_w, "weight": new_w, "actor": actor,
        })
        s_path, s_before, s_after = state_store.prepare_domains(
            vault_root, "key_result", kid,
            {"weights": weights_to_state(updated_weights), "linksHistory": history},
        )
        check_write_base(vault_root, entry, s_before)
        if s_before != s_after:
            tx_ops.append((s_path, s_before, s_after))
            entries.append(tx_entry(vault_root, s_path, s_before, s_after, record_kind="key_result", record_id=kid))
            revisions[kid] = state_store.effective_revision(
                vault_root, "key_result", kid, kr_rec["md_revision"], state_bytes=s_after,
            )
        else:
            revisions[kid] = kr_rec["revision"]

    any_changed = any(row["previousWeight"] != row["weight"] for row in result_items)
    sum_str = plain_decimal(total_sum)
    if preview:
        return {
            "tx_ops": [], "entries": [], "guards": [],
            "target_kind": "objective", "target_id": owner_id,
            "summary": {"action": "okr.weights", "scope": "objective", "ownerId": owner_id,
                        "itemCount": len(parsed_items), "weightSum": sum_str, "preview": True, "entryCount": 0},
            "result": {
                "scope": "objective", "ownerId": owner_id, "items": result_items,
                "weightSum": sum_str, "allowPartial": allow_partial, "revision": goal["revision"],
                "revisions": revisions, "preview": True, "applied": False, "changed": any_changed,
                "token": preview_token,
            },
            "request_fingerprint": fp,
        }
    return {
        "tx_ops": tx_ops, "entries": entries, "guards": tx_guards(entries),
        "target_kind": "objective", "target_id": owner_id,
        "summary": {
            "action": "okr.weights", "scope": "objective", "ownerId": owner_id,
            "itemCount": len(parsed_items), "weightSum": sum_str, "allowPartial": allow_partial,
            "actor": actor, "updatedPaths": [e["rel_path"] for e in entries], "entryCount": len(entries),
        },
        "result": {
            "scope": "objective", "ownerId": owner_id, "items": result_items,
            "weightSum": sum_str, "allowPartial": allow_partial, "revision": goal["revision"],
            "revisions": revisions, "preview": False, "applied": True, "changed": bool(tx_ops),
            "updatedPaths": [e["rel_path"] for e in entries],
        },
        "request_fingerprint": fp,
    }


def _prepare_result_weights(
    vault_root: Path,
    owner_id: str,
    parsed_items: list[tuple[str, str | None]],
    *,
    allow_partial: bool,
    revision: str | None,
    preview: bool,
    token: str | None,
    actor: str,
    fp: str,
) -> dict[str, Any]:
    kr_entry = next((row for row in iter_key_results(vault_root) if row[2]["id"] == owner_id), None)
    if kr_entry is None:
        raise FileNotFoundError(f"Ключевой результат не найден: {owner_id}")
    kr_path, _, kr_rec, _ = kr_entry
    excluded_tasks: set[str] = set()
    parent_id = kr_rec.get("objective_id")
    if parent_id:
        goal = next((o for o in iter_objectives(vault_root) if o["id"] == parent_id), None)
        if goal is None:
            raise FileNotFoundError(f"Цель не найдена: {parent_id}")
        _, _, plan_record, _ = plan_core.PlanCards(vault_root).find("plan", goal["planId"])
        if plan_core.closed_metadata(plan_record) is not None:
            raise storage.ConflictError("План закрыт. Веса изменить нельзя.")
        _, excluded_tasks = _plan_exclusions(plan_record, vault_root)
    if revision is not None:
        check_revision(kr_rec, revision)

    task_ids, _ = plan_core.membership(kr_rec["body"], root=vault_root, record=kr_rec, card_path=kr_path)
    task_set = set(task_ids)
    item_map = dict(parsed_items)
    unknown = [tid for tid in item_map if tid not in task_set]
    if unknown:
        raise ValueError(f"Указаны задачи, не связанные с КР {owner_id}: {', '.join(unknown)}")

    cancelled_ids = {
        task["id"]
        for _, _, task, _ in plan_core.PlanCards(vault_root).entries("task", task_set - set(item_map))
        if storage.validate_resolution(task.get("resolution")) == "cancelled"
    }
    weights = read_weights(kr_rec, root=vault_root)
    other_weights = [
        weights[("task", tid)][1]
        for tid in task_ids
        if tid not in item_map and tid not in excluded_tasks and tid not in cancelled_ids and ("task", tid) in weights
    ]
    with localcontext() as ctx:
        ctx.prec = 600
        total_sum = sum((Decimal(w) for _, w in parsed_items if w is not None), Decimal(0))
        total_sum += sum((Decimal(w) for w in other_weights), Decimal(0))
    _validate_weight_sum(total_sum, allow_partial=allow_partial)

    preview_token = _sha256_bytes(json.dumps(
        [fp, kr_rec["revision"], [[tid, (weights.get(("task", tid)) or (None, None))[1]] for tid in sorted(task_ids)]],
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8"))
    if not preview and token is not None and token != preview_token:
        raise storage.ConflictError("Условия распределения весов изменились. Повторите предпросмотр.")

    updated_weights = dict(weights)
    result_items: list[dict[str, Any]] = []
    changed_rows: list[tuple[str, str | None, str | None]] = []
    for tid, new_w in parsed_items:
        key = ("task", tid)
        prev = weights.get(key)
        prev_w = prev[1] if prev else None
        result_items.append({"id": tid, "previousWeight": prev_w, "weight": new_w})
        if prev_w != new_w:
            changed_rows.append((tid, prev_w, new_w))
            if new_w is None:
                updated_weights.pop(key, None)
            else:
                updated_weights[key] = (None, new_w)

    sum_str = plain_decimal(total_sum)
    if preview or not changed_rows:
        return {
            "tx_ops": [], "entries": [], "guards": [],
            "target_kind": "key_result", "target_id": owner_id,
            "summary": {
                "action": "okr.weights", "scope": "key_result", "ownerId": owner_id,
                "itemCount": len(parsed_items), "weightSum": sum_str,
                **({"preview": True} if preview else {"updatedPaths": []}), "entryCount": 0,
            },
            "result": {
                "scope": "key_result", "ownerId": owner_id, "items": result_items,
                "weightSum": sum_str, "allowPartial": allow_partial, "revision": kr_rec["revision"],
                "revisions": {owner_id: kr_rec["revision"]},
                "preview": preview, "applied": not preview, "changed": bool(changed_rows) if preview else False,
                **({"token": preview_token} if preview else {"updatedPaths": []}),
            },
            "request_fingerprint": fp,
        }

    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    history = link_history(vault_root, owner_id)
    for tid, prev_w, new_w in changed_rows:
        history.append({
            "updated": stamp, "kind": "taskWeight", "id": tid,
            "previousWeight": prev_w, "weight": new_w, "actor": actor,
        })
    s_path, s_before, s_after = state_store.prepare_domains(
        vault_root, "key_result", owner_id,
        {"weights": weights_to_state(updated_weights), "linksHistory": history},
    )
    check_write_base(vault_root, kr_entry, s_before)
    entries = [tx_entry(vault_root, s_path, s_before, s_after, record_kind="key_result", record_id=owner_id)]
    new_rev = state_store.effective_revision(
        vault_root, "key_result", owner_id, kr_rec["md_revision"], state_bytes=s_after,
    )
    return {
        "tx_ops": [(s_path, s_before, s_after)],
        "entries": entries,
        "guards": tx_guards(entries),
        "target_kind": "key_result",
        "target_id": owner_id,
        "summary": {
            "action": "okr.weights", "scope": "key_result", "ownerId": owner_id,
            "itemCount": len(parsed_items), "weightSum": sum_str, "allowPartial": allow_partial,
            "actor": actor, "updatedPaths": [entries[0]["rel_path"]], "entryCount": len(entries),
        },
        "result": {
            "scope": "key_result", "ownerId": owner_id, "items": result_items,
            "weightSum": sum_str, "allowPartial": allow_partial, "revision": new_rev,
            "revisions": {owner_id: new_rev}, "preview": False, "applied": True,
            "changed": True, "updatedPaths": [entries[0]["rel_path"]],
        },
        "request_fingerprint": fp,
    }


def prepare_weights_batch(
    root: Path | str,
    scope: str,
    owner_id: str,
    items: Sequence[Mapping[str, Any]],
    *,
    allow_partial: bool = False,
    revision: str | None = None,
    preview: bool = False,
    token: str | None = None,
    actor: str = "manual",
) -> dict[str, Any]:
    """Validate and stage atomic batch weights update without writing to disk."""
    if scope not in ("objective", "key_result"):
        raise ValueError("Выберите область весов: objective или key_result.")
    clean_owner = require_line(owner_id, "ID владельца весов")
    if type(allow_partial) is not bool:
        raise ValueError("Укажите логическое значение allow_partial.")
    if type(preview) is not bool or (preview and token is not None):
        raise ValueError("Передайте preview=true для проверки или token для записи.")
    if token is not None and (not isinstance(token, str) or not token.strip()):
        raise ValueError("Укажите корректный токен подтверждения.")
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора изменения (manual или ai).")
    if revision is not None:
        valid_revision(revision)
    parsed_items = _parse_batch_items(items, allow_partial=allow_partial)
    fp = _sha256_bytes(json.dumps({
        "command": "okr.weights",
        "scope": scope,
        "ownerId": clean_owner,
        "items": [[k, w] for k, w in parsed_items],
        "allowPartial": allow_partial,
        "actor": actor,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))

    vault_root = Path(root).expanduser().resolve()
    lock = storage.vault_lock(vault_root, write=False) if preview else storage.write_lock(vault_root)
    with lock:
        if scope == "objective":
            return _prepare_objective_weights(
                vault_root, clean_owner, parsed_items, allow_partial=allow_partial,
                revision=revision, preview=preview, token=token, actor=actor, fp=fp,
            )
        return _prepare_result_weights(
            vault_root, clean_owner, parsed_items, allow_partial=allow_partial,
            revision=revision, preview=preview, token=token, actor=actor, fp=fp,
        )


def set_weights_batch(
    root: Path | str,
    scope: str,
    owner_id: str,
    items: Sequence[Mapping[str, Any]],
    *,
    allow_partial: bool = False,
    revision: str | None = None,
    preview: bool = False,
    token: str | None = None,
    actor: str = "manual",
) -> dict[str, Any]:
    """Atomically update all objective KR weights or KR initiative weights in one transaction."""
    if preview:
        return dict(prepare_weights_batch(
            root, scope, owner_id, items, allow_partial=allow_partial,
            revision=revision, preview=True, token=token, actor=actor,
        )["result"])
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        prepared = prepare_weights_batch(
            vault_root, scope, owner_id, items, allow_partial=allow_partial,
            revision=revision, preview=False, token=token, actor=actor,
        )
        if prepared["tx_ops"]:
            storage.publish_transaction(vault_root, prepared["tx_ops"])
        return dict(prepared["result"])
