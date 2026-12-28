"""Same-plan key result move between objectives (with optional direction change and index ordering)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from ..core import link_sections, state_store, storage
from ..work import api as plan_core
from .contracts import CardEntry, Objective
from .okr import KeyResults
from .okr_core import check_revision, check_write_base, parse_key_result, require_line, valid_revision
from .okr_criteria_events import tx_entry, tx_guards
from .okr_readiness import read_weights, weight_fields, weights_to_state
from .weight_history import link_history


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plain_decimal(value: Decimal) -> str:
    text = format(value, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"


def _direction_label(root: Path, direction_id: str, names: Mapping[str, str]) -> str:
    title = names.get(direction_id)
    return f"«{title}» ({direction_id})" if title else direction_id


def _replace_body_link(
    root: Path,
    lines: list[str],
    kr_dir: Path,
    *,
    old_rel: str,
    old_link: str | None,
    new_link: str,
    prefixes: tuple[str, ...],
    fallback_line: str,
    insert_after_heading: bool = False,
) -> None:
    for i, line in enumerate(lines):
        stripped = line.rstrip("\r\n")
        ending = line[len(stripped):]
        if old_link is not None and stripped in (old_link, *(p + old_link for p in prefixes if p)):
            lines[i] = line.replace(old_link, new_link, 1)
            return
        for start, end, norm in link_sections.extract_line_links(root, kr_dir, stripped):
            if norm != old_rel:
                continue
            before, after = stripped[:start], stripped[end:]
            if not after.strip() and before in prefixes:
                lines[i] = before + new_link + after + ending
                return
    newline = "\r\n" if any("\r\n" in ln for ln in lines) else "\n"
    if insert_after_heading:
        first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
        pos = (first + 1) if first is not None and lines[first].lstrip().startswith("# ") else 0
        lines[pos:pos] = [newline, fallback_line + newline]
        return
    tasks_idx = next((i for i, ln in enumerate(lines) if ln.rstrip("\r\n") == "## Связанные работы"), None)
    if tasks_idx is not None:
        prefix = [newline] if tasks_idx > 0 and lines[tasks_idx - 1].strip() else []
        lines[tasks_idx:tasks_idx] = [*prefix, fallback_line + newline, newline]
        return
    if lines and not lines[-1].endswith(("\r", "\n")):
        lines[-1] += newline
    if lines and lines[-1].strip():
        lines.append(newline)
    lines.append(fallback_line + newline)


def _rewrite_kr_card(
    root: Path,
    entry: CardEntry,
    *,
    source_goal: Objective,
    target_goal: Objective,
    direction_changed: bool,
    new_dir_title: str | None,
    new_dir_path: Path | None,
    legacy_weight_line: int | None,
) -> tuple[bytes, Any]:
    kr_path, _, kr_record, kr_header = entry
    updates: dict[str, Any] = {
        "objective_id": target_goal["id"],
        "objective": target_goal["title"],
    }
    if direction_changed:
        updates["direction"] = target_goal["direction"]
    new_header = storage.patch_header(kr_header, kr_record, updates)
    lines = kr_record["body"].splitlines(keepends=True)
    if legacy_weight_line is not None and 0 <= legacy_weight_line < len(lines):
        lines[legacy_weight_line] = ""

    old_obj_link = storage.markdown_link(
        kr_record["objective"], root / source_goal["path"], kr_path.parent,
    )
    new_obj_link = storage.markdown_link(
        target_goal["title"], root / target_goal["path"], kr_path.parent,
    )
    _replace_body_link(
        root,
        lines,
        kr_path.parent,
        old_rel=source_goal["path"],
        old_link=old_obj_link,
        new_link=new_obj_link,
        prefixes=("", "Цель плана — "),
        fallback_line="Цель плана — " + new_obj_link,
    )
    if direction_changed and new_dir_path is not None and new_dir_title is not None:
        old_dir_rel = ""
        old_dir_link: str | None = None
        try:
            old_dir_id = kr_record["direction"]
            if not old_dir_id:
                raise ValueError("Missing direction")
            old_dir_path = storage.find_record(root, old_dir_id)
            old_dir_rec = storage.read_record(old_dir_path)
            old_dir_rel = old_dir_path.relative_to(root).as_posix()
            old_dir_link = storage.markdown_link(old_dir_rec["title"], old_dir_path, kr_path.parent)
        except (FileNotFoundError, ValueError):
            pass
        new_dir_link = storage.markdown_link(new_dir_title, new_dir_path, kr_path.parent)
        _replace_body_link(
            root,
            lines,
            kr_path.parent,
            old_rel=old_dir_rel,
            old_link=old_dir_link,
            new_link=new_dir_link,
            prefixes=("", "Направление — "),
            fallback_line=new_dir_link,
            insert_after_heading=True,
        )
    updated_bytes = new_header + "".join(lines).encode("utf-8")
    saved_kr, _ = parse_key_result(kr_path, updated_bytes)
    return updated_bytes, saved_kr


def _compute_result_order(
    service: KeyResults,
    plan_id: str,
    result_id: str,
    source_obj_id: str,
    target_obj_id: str,
    index: int | None,
) -> tuple[dict[str, Any], int]:
    present, raw_order = state_store.get_domain(service.root, "plan", plan_id, "planOrder")
    if present and not isinstance(raw_order, dict):
        raise storage.ConflictError("Проверьте порядок плана planOrder в состоянии плана.")
    plan_order: dict[str, Any] = dict(raw_order) if isinstance(raw_order, dict) else {}
    raw_res_order = plan_order.get("resultOrder")
    if raw_res_order is not None and not isinstance(raw_res_order, dict):
        raise storage.ConflictError("Проверьте порядок КР resultOrder в состоянии плана.")
    result_order: dict[str, list[str]] = {
        str(k): [str(x) for x in v]
        for k, v in (raw_res_order or {}).items()
        if isinstance(v, list)
    }
    disk_source = [kr["id"] for _, _, kr, _ in service.entries({source_obj_id})]
    disk_target = disk_source if source_obj_id == target_obj_id else [
        kr["id"] for _, _, kr, _ in service.entries({target_obj_id})
    ]
    if source_obj_id != target_obj_id:
        src_base = list(result_order.get(source_obj_id) or disk_source)
        for rid in disk_source:
            if rid not in src_base:
                src_base.append(rid)
        result_order[source_obj_id] = [rid for rid in src_base if rid != result_id]

    dst_base = list(result_order.get(target_obj_id) or disk_target)
    for rid in disk_target:
        if rid not in dst_base:
            dst_base.append(rid)
    dst_clean = [rid for rid in dst_base if rid != result_id]
    if index is None:
        pos = len(dst_clean)
    else:
        pos = min(index, len(dst_clean))
    dst_clean.insert(pos, result_id)
    result_order[target_obj_id] = dst_clean
    plan_order["resultOrder"] = result_order
    return plan_order, pos


def _weight_warnings(
    service: KeyResults,
    *,
    result_id: str,
    moved_weight: str | None,
    source_goal: Objective,
    target_goal: Objective,
) -> tuple[str, str, list[str]]:
    source_obj_id = source_goal["id"]
    target_obj_id = target_goal["id"]
    source_others = [
        weight_fields(kr, root=service.root)["weight"]
        for _, _, kr, _ in service.entries({source_obj_id})
        if kr["id"] != result_id
    ]
    target_others = [
        weight_fields(kr, root=service.root)["weight"]
        for _, _, kr, _ in service.entries({target_obj_id})
        if kr["id"] != result_id
    ]
    with localcontext() as ctx:
        ctx.prec = 600
        src_sum = sum((Decimal(w) for w in source_others if w is not None), Decimal(0))
        dst_weights = [*target_others, moved_weight]
        dst_sum = sum((Decimal(w) for w in dst_weights if w is not None), Decimal(0))
        tol = Decimal("1e-6")
        warnings: list[str] = []
        if source_obj_id != target_obj_id and source_others and abs(src_sum - Decimal(1)) > tol:
            warnings.append(
                f"Сумма весов КР в исходной цели «{source_goal['title']}» ({source_obj_id}) "
                f"равна {_plain_decimal(src_sum)} (ожидается 1.0)."
            )
        if abs(dst_sum - Decimal(1)) > tol:
            warnings.append(
                f"Сумма весов КР в целевой цели «{target_goal['title']}» ({target_obj_id}) "
                f"равна {_plain_decimal(dst_sum)} (ожидается 1.0)."
            )
        return _plain_decimal(src_sum), _plain_decimal(dst_sum), warnings


def _build_move_tx(
    service: KeyResults,
    kr_entry: CardEntry,
    *,
    plan_id: str,
    plan_status: str,
    source_goal: Objective,
    target_goal: Objective,
    updated_kr_bytes: bytes,
    saved_kr: Any,
    kr_state_updates: Mapping[str, Any],
    plan_order: Mapping[str, Any],
    direction_changed: bool,
    moved_weight: str | None,
    target_pos: int,
    source_weight_sum: str,
    target_weight_sum: str,
    warnings: list[str],
    actor: str,
    fp: str,
) -> dict[str, Any]:
    kr_path, kr_before_bytes, kr_record, _ = kr_entry
    kr_id = kr_record["id"]
    kr_s_path, kr_s_before, kr_s_after = state_store.prepare_domains(
        service.root, "key_result", kr_id, kr_state_updates,
    )
    plan_s_path, plan_s_before, plan_s_after = state_store.prepare_domains(
        service.root, "plan", plan_id, {"planOrder": plan_order},
    )
    state_store.apply_revision(service.root, saved_kr, state_bytes=kr_s_after)
    check_write_base(service.root, kr_entry, kr_s_before)

    tx_ops: list[tuple[Any, ...]] = []
    entries: list[dict[str, Any]] = []
    kr_changed = updated_kr_bytes != kr_before_bytes
    if kr_changed:
        tx_ops.append((kr_path, kr_before_bytes, updated_kr_bytes))
        entries.append(tx_entry(service.root, kr_path, kr_before_bytes, updated_kr_bytes, record_kind="key_result", record_id=kr_id))
    if kr_s_before != kr_s_after:
        if kr_changed:
            tx_ops.append((kr_s_path, kr_s_before, kr_s_after, kr_path))
            entries.append(tx_entry(service.root, kr_s_path, kr_s_before, kr_s_after, record_kind="key_result", record_id=kr_id, paired_path=kr_path))
        else:
            tx_ops.append((kr_s_path, kr_s_before, kr_s_after))
            entries.append(tx_entry(service.root, kr_s_path, kr_s_before, kr_s_after, record_kind="key_result", record_id=kr_id))
    if plan_s_before != plan_s_after:
        tx_ops.append((plan_s_path, plan_s_before, plan_s_after))
        entries.append(tx_entry(service.root, plan_s_path, plan_s_before, plan_s_after, record_kind="plan", record_id=plan_id))

    receipt = service.summarize(kr_path, saved_kr, detailed=True, parent=target_goal)
    receipt["weight"] = moved_weight
    return {
        "tx_ops": tx_ops,
        "entries": entries,
        "guards": tx_guards(entries),
        "target_kind": "key_result",
        "target_id": kr_id,
        "summary": {
            "action": "okr.move",
            "planId": plan_id,
            "planStatus": plan_status,
            "fromObjectiveId": source_goal["id"],
            "toObjectiveId": target_goal["id"],
            "directionChanged": direction_changed,
            "index": target_pos,
            "actor": actor,
            "updatedPaths": [e["rel_path"] for e in entries],
            "entryCount": len(entries),
        },
        "result": {
            **receipt,
            "applied": True,
            "changed": bool(tx_ops),
            "planId": plan_id,
            "planStatus": plan_status,
            "fromObjectiveId": source_goal["id"],
            "toObjectiveId": target_goal["id"],
            "targetObjectiveId": target_goal["id"],
            "directionChanged": direction_changed,
            "fromDirection": kr_record["direction"],
            "toDirection": target_goal["direction"],
            "index": target_pos,
            "resultOrder": plan_order["resultOrder"],
            "sourceWeightSum": source_weight_sum,
            "targetWeightSum": target_weight_sum,
            "warnings": warnings,
            "updatedPaths": [e["rel_path"] for e in entries],
        },
        "request_fingerprint": fp,
    }


def _validate_move_args(
    result_id: str,
    target_objective_id: str,
    *,
    plan_id: str | None,
    revision: str,
    allow_direction_change: bool,
    index: int | None,
    preview: bool,
    token: str | None,
    actor: str,
) -> tuple[str, str, str | None]:
    clean_kr = require_line(result_id, "ID ключевого результата")
    clean_target = require_line(target_objective_id, "ID целевой цели")
    clean_plan = require_line(plan_id, "ID плана") if plan_id is not None else None
    valid_revision(revision)
    if type(allow_direction_change) is not bool:
        raise ValueError("Параметр allow_direction_change должен быть логическим значением.")
    if type(preview) is not bool or (preview and token is not None):
        raise ValueError("Передайте preview=true для проверки или token для записи.")
    if token is not None and (not isinstance(token, str) or not token.strip()):
        raise ValueError("Укажите корректный токен подтверждения.")
    if index is not None and (type(index) is not int or index < 0):
        raise ValueError("Индекс позиции КР должен быть неотрицательным целым числом.")
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора изменения.")
    return clean_kr, clean_target, clean_plan


def _resolve_direction_change(
    root: Path,
    source_dir: str,
    target_dir: str,
    allow_direction_change: bool,
) -> tuple[bool, Path | None, str | None]:
    if source_dir == target_dir:
        return False, None, None
    names = {
        r["id"]: r["title"]
        for r in storage.record_headers(root, ("direction",), {source_dir, target_dir})
    }
    if not allow_direction_change:
        raise ValueError(
            f"Целевая цель относится к другому направлению: "
            f"{_direction_label(root, source_dir, names)} → "
            f"{_direction_label(root, target_dir, names)}. "
            f"Передайте allow_direction_change=True."
        )
    new_dir_path = storage.find_record(root, target_dir)
    new_dir_rec = storage.read_record(new_dir_path)
    if new_dir_rec["type"] != "direction":
        raise ValueError("Укажите существующее направление целевой цели.")
    return True, new_dir_path, new_dir_rec["title"]


def _preview_or_noop_move(
    service: KeyResults,
    kr_entry: CardEntry,
    *,
    plan_id: str,
    plan_status: str,
    source_goal: Objective,
    target_goal: Objective,
    saved_kr: Any,
    moved_weight: str | None,
    plan_order: Mapping[str, Any],
    direction_changed: bool,
    source_dir: str,
    target_dir: str,
    target_pos: int,
    src_sum: str,
    dst_sum: str,
    warnings: list[str],
    preview: bool,
    preview_token: str,
    changed: bool,
    fp: str,
) -> dict[str, Any]:
    kr_path, _, kr_record, _ = kr_entry
    kr_id = kr_record["id"]
    summary = service.summarize(kr_path, saved_kr, detailed=True, parent=target_goal)
    if preview and moved_weight is not None:
        summary["weight"] = moved_weight
    result_payload: dict[str, Any] = {
        **summary,
        "revision": kr_record["revision"],
        "applied": not preview,
        "changed": changed,
        "planId": plan_id,
        "planStatus": plan_status,
        "fromObjectiveId": source_goal["id"],
        "toObjectiveId": target_goal["id"],
        "targetObjectiveId": target_goal["id"],
        "directionChanged": direction_changed,
        "fromDirection": source_dir,
        "toDirection": target_dir,
        "index": target_pos,
        "resultOrder": plan_order["resultOrder"],
        "sourceWeightSum": src_sum,
        "targetWeightSum": dst_sum,
        "warnings": warnings,
    }
    if preview:
        result_payload.update(preview=True, token=preview_token)
    else:
        result_payload["updatedPaths"] = []
    return {
        "tx_ops": [],
        "entries": [],
        "guards": [],
        "target_kind": "key_result",
        "target_id": kr_id,
        "summary": {
            "action": "okr.move", "planId": plan_id, "planStatus": plan_status,
            "fromObjectiveId": source_goal["id"], "toObjectiveId": target_goal["id"],
            **({"preview": True} if preview else {"updatedPaths": []}), "entryCount": 0,
        },
        "result": result_payload,
        "request_fingerprint": fp,
    }


def prepare_move_key_result(
    root: Path | str,
    result_id: str,
    target_objective_id: str,
    *,
    plan_id: str | None = None,
    revision: str,
    allow_direction_change: bool = False,
    index: int | None = None,
    preview: bool = False,
    token: str | None = None,
    actor: str = "manual",
) -> dict[str, Any]:
    """Validate and stage moving a bound key result to another objective within the same open plan."""
    kr_id, target_obj_id, explicit_plan_id = _validate_move_args(
        result_id, target_objective_id, plan_id=plan_id, revision=revision,
        allow_direction_change=allow_direction_change, index=index, preview=preview, token=token, actor=actor,
    )
    service = KeyResults(root)
    lock = storage.vault_lock(service.root, write=False) if preview else storage.write_lock(service.root)
    with lock:
        kr_entry = service.find(kr_id)
        _, kr_before_bytes, kr_record, _ = kr_entry
        source_obj_id = kr_record.get("objective_id")
        if not source_obj_id:
            raise storage.ConflictError("Ключевой результат не привязан к цели плана. Используйте okr-assign.")
        source_goal, target_goal = service.objective(source_obj_id), service.objective(target_obj_id)
        source_plan_id = source_goal["planId"]
        if explicit_plan_id is not None and explicit_plan_id != source_plan_id:
            raise storage.ConflictError("Ключевой результат не входит в выбранный план.")
        if target_goal["planId"] != source_plan_id:
            raise ValueError("Выберите целевую цель в том же плане.")
        _, plan_record = service.active_plan(source_plan_id, closed_message="План закрыт. Перенос КР невозможен.")
        plan_status = "draft" if plan_record.get("status") == "draft" else "active"
        check_revision(kr_record, revision)

        source_dir = require_line(kr_record["direction"], "направление КР")
        target_dir = target_goal["direction"]
        direction_changed, new_dir_path, new_dir_title = _resolve_direction_change(
            service.root, source_dir, target_dir, allow_direction_change,
        )
        fp = _sha256_bytes(json.dumps({
            "command": "okr.move", "planId": source_plan_id, "resultId": kr_id,
            "fromObjectiveId": source_obj_id, "targetObjectiveId": target_obj_id,
            "allowDirectionChange": allow_direction_change, "index": index, "actor": actor,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        preview_token = _sha256_bytes(json.dumps(
            [fp, kr_record["revision"], plan_record["revision"], source_goal["revision"], target_goal["revision"]],
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8"))
        if not preview and token is not None and token != preview_token:
            raise storage.ConflictError("Условия переноса КР изменились. Повторите предпросмотр.")

        weights = read_weights(kr_record, root=service.root)
        old_weight_entry = weights.pop(("objective", source_obj_id), None)
        moved_weight = old_weight_entry[1] if old_weight_entry is not None else None
        legacy_weight_line = old_weight_entry[0] if old_weight_entry is not None else None
        if moved_weight is not None:
            weights[("objective", target_obj_id)] = (None, moved_weight)
        plan_order, target_pos = _compute_result_order(
            service, source_plan_id, kr_id, source_obj_id, target_obj_id, index,
        )
        src_sum, dst_sum, warnings = _weight_warnings(
            service, result_id=kr_id, moved_weight=moved_weight,
            source_goal=source_goal, target_goal=target_goal,
        )
        updated_kr_bytes, saved_kr = _rewrite_kr_card(
            service.root, kr_entry, source_goal=source_goal, target_goal=target_goal,
            direction_changed=direction_changed, new_dir_title=new_dir_title,
            new_dir_path=new_dir_path, legacy_weight_line=legacy_weight_line,
        )
        if preview or (source_obj_id == target_obj_id and index is None):
            return _preview_or_noop_move(
                service, kr_entry, plan_id=source_plan_id, plan_status=plan_status,
                source_goal=source_goal, target_goal=target_goal,
                saved_kr=saved_kr if preview else kr_record, moved_weight=moved_weight,
                plan_order=plan_order, direction_changed=direction_changed,
                source_dir=source_dir, target_dir=target_dir, target_pos=target_pos,
                src_sum=src_sum, dst_sum=dst_sum, warnings=warnings, preview=preview,
                preview_token=preview_token, changed=(source_obj_id != target_obj_id or index is not None) if preview else False, fp=fp,
            )
        history = link_history(service.root, kr_id)
        if source_obj_id != target_obj_id or updated_kr_bytes != kr_before_bytes:
            history.append({
                "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "kind": "objectiveMove", "planId": source_plan_id, "planStatus": plan_status,
                "fromObjectiveId": source_obj_id, "toObjectiveId": target_obj_id,
                "weight": moved_weight, "actor": actor,
                **({"fromDirection": source_dir, "toDirection": target_dir} if direction_changed else {}),
            })
        kr_state_updates: dict[str, Any] = {"linksHistory": history}
        if old_weight_entry is not None or state_store.get_domain(service.root, "key_result", kr_id, "weights")[0]:
            kr_state_updates["weights"] = weights_to_state(weights)
        return _build_move_tx(
            service, kr_entry, plan_id=source_plan_id, plan_status=plan_status,
            source_goal=source_goal, target_goal=target_goal,
            updated_kr_bytes=updated_kr_bytes, saved_kr=saved_kr,
            kr_state_updates=kr_state_updates, plan_order=plan_order,
            direction_changed=direction_changed, moved_weight=moved_weight, target_pos=target_pos,
            source_weight_sum=src_sum, target_weight_sum=dst_sum,
            warnings=warnings, actor=actor, fp=fp,
        )


def move_key_result(
    root: Path | str,
    result_id: str,
    target_objective_id: str,
    *,
    plan_id: str | None = None,
    revision: str,
    allow_direction_change: bool = False,
    index: int | None = None,
    preview: bool = False,
    token: str | None = None,
    actor: str = "manual",
) -> dict[str, Any]:
    """Move an already-bound key result between objectives in the same open plan."""
    if preview:
        return dict(prepare_move_key_result(
            root, result_id, target_objective_id, plan_id=plan_id, revision=revision,
            allow_direction_change=allow_direction_change, index=index, preview=True, token=token, actor=actor,
        )["result"])
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        prepared = prepare_move_key_result(
            vault_root, result_id, target_objective_id, plan_id=plan_id, revision=revision,
            allow_direction_change=allow_direction_change, index=index, preview=False, token=token, actor=actor,
        )
        if prepared["tx_ops"]:
            storage.publish_transaction(vault_root, prepared["tx_ops"])
        return dict(prepared["result"])
