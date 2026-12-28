"""Journaled OKR, plan lifecycle, scope, gantt outcome, readiness, and close operations."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Callable, Collection, Mapping, Sequence

from ..core import op_log, storage
from ..okr import api as okr_api
from ..planning import api as planning_api
from . import ops_okr_helpers, ops_recovery, ops_visibility
from .lifecycle import okr_lifecycle

_UNSET = object()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _validate_request_id(request_id: str | None) -> str | None:
    if request_id is None:
        return None
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128 or request_id.splitlines() != [request_id] or "\0" in request_id:
        raise ValueError("Некорректный идентификатор запроса request_id.")
    return request_id

def _fp(payload: Mapping[str, Any]) -> str:
    return _sha256_bytes(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8"))

def _normalize_command(raw_command: str) -> str:
    return {"okr.archive": "okr.delete", "plan.archive": "plan.delete"}.get(raw_command, raw_command)

def _normalize_entry(root: Path, entry: Mapping[str, Any]) -> dict[str, Any]:
    raw_path = entry["rel_path"] if "rel_path" in entry else entry["relPath"]
    rel_path = raw_path.relative_to(root).as_posix() if isinstance(raw_path, Path) else str(raw_path)
    before, after = entry.get("before_bytes", entry.get("beforeBytes")), entry.get("after_bytes", entry.get("afterBytes"))
    raw_paired = entry.get("paired_path", entry.get("pairedPath"))
    paired_path = raw_paired.relative_to(root).as_posix() if isinstance(raw_paired, Path) else (str(raw_paired) if raw_paired is not None else None)
    action = entry.get("action") or ("create" if before is None else ("delete" if after is None else "update"))
    rec_id = entry.get("record_id", entry.get("recordId"))
    return {"rel_path": rel_path, "record_kind": str(entry.get("record_kind", entry.get("recordKind")) or ""),
            "record_id": str(rec_id) if rec_id is not None else None, "action": str(action),
            "before_bytes": before, "after_bytes": after, "paired_path": paired_path}

def _normalize_guard(guard: Mapping[str, Any]) -> dict[str, Any]:
    raw_rel = guard.get("rel_path", guard.get("relPath"))
    return {"guard_type": str(guard.get("guard_type") or guard.get("guardType") or ""),
            "target_kind": guard.get("target_kind", guard.get("targetKind")), "target_id": guard.get("target_id", guard.get("targetId")),
            "rel_path": str(raw_rel) if raw_rel is not None else None, "expected": guard["expected"]}

def _verify_exact_case_paths(root: Path, entries: Sequence[Mapping[str, Any]]) -> None:
    seen: set[str] = set()
    for entry in entries:
        rel_str = str(entry["rel_path"])
        if rel_str in seen:
            raise op_log.OpLogConflictError(f"Повторяющийся путь в транзакции: {rel_str}")
        seen.add(rel_str)
        target = storage.inside_vault(root, rel_str)
        if os.path.islink(target):
            raise op_log.OpLogConflictError(f"Символическая ссылка в пути изменения: {rel_str}")
        if os.path.lexists(target):
            cur = root
            for part in Path(rel_str).parts:
                if os.path.islink(cur / part):
                    raise op_log.OpLogConflictError(f"Символическая ссылка в пути изменения: {rel_str}")
                if part not in os.listdir(cur):
                    raise op_log.OpLogConflictError(f"Несовпадение регистра имени файла на диске: {rel_str}")
                cur = cur / part


def _replay_response(
    vault_root: Path, command: str, cached: Mapping[str, Any], *, interface: str, state_home: Path | str | None,
) -> dict[str, Any]:
    outcome = cached["outcome"]
    if outcome == "INCOMPLETE":
        raise ops_recovery.OpLogOutcomeUnknownError("Предыдущая попытка с этим request_id завершилась в состоянии INCOMPLETE.")
    if outcome == "ABORTED":
        raise op_log.OpLogConflictError("Предыдущая попытка с этим request_id была прервана (ABORTED). Используйте новый request_id.")
    policy = ops_visibility.VaultVisibilityPolicy(vault_root)
    op_id, is_private = cached.get("opId"), False
    if op_id:
        op_row = op_log.get_operation(
            vault_root, op_id, state_home=state_home, visibility_policy=policy,
            include_personal=(interface == "web"), allow_binding_mismatch=True,
        )
        is_private = bool(op_row and op_row.get("private"))
    receipt = dict(cached["receipt"])
    if is_private and interface != "web":
        receipt = {"action": command, "dryRun": False, "redacted": True, "operation": dict(receipt.get("operation") or {})}
    op_meta = dict(receipt.get("operation") or {})
    op_meta.update({"replayed": True, "historyExpired": cached["historyExpired"], "replayUntil": cached["replayUntil"]})
    receipt["operation"] = op_meta
    if "replayed" in receipt:
        receipt["replayed"] = True
    return receipt


def _compact_receipt(
    command: str, result_payload: Mapping[str, Any], *, op_id: str, seq: int,
    request_id: str | None, entry_count: int, preview_confirmed: bool, private: bool,
) -> dict[str, Any]:
    op_meta = {"opId": op_id, "seq": seq, "status": "COMMITTED", "requestId": request_id,
               "replayed": False, "entryCount": entry_count, "previewConfirmed": preview_confirmed}
    return {"action": command, "dryRun": False, "redacted": True, "operation": op_meta} if private else {**result_payload, "operation": op_meta}


def commit_prepared_okr_op(
    root: Path | str, *, command: str | None, prepare_fn: Callable[[], dict[str, Any]],
    request_payload: Mapping[str, Any], candidate_target_ids: Collection[str] = (),
    check_scopes: Sequence[str] = (), interface: str = "python", actor: str = "manual",
    owner_confirmed: bool = False, request_id: str | None = None,
    state_home: Path | str | None = None, tx_reason: str | None = None,
) -> dict[str, Any]:
    """Run receipt commit protocol over a prepared OKR/plan domain change."""
    if interface not in op_log.OP_INTERFACES:
        raise ValueError(f"Некорректный интерфейс вызова: {interface}")
    req_id = _validate_request_id(request_id)
    vault_root = Path(root).expanduser().resolve()
    fp = _fp({"command": command, **dict(request_payload)})
    scopes = tuple(check_scopes) if check_scopes else ((command,) if command else ())

    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        ops_recovery.reconcile_before_write(vault_root, candidate_target_ids=set(candidate_target_ids), state_home=state_home)
        if req_id is not None:
            for scope in scopes:
                try:
                    cached = op_log.check_request(vault_root, scope, req_id, fp, state_home=state_home)
                except (op_log.OpLogPathError, op_log.OpLogCorruptError, sqlite3.Error, OSError) as error:
                    raise ops_recovery.OpLogStorageUnavailableError(str(error)) from error
                if cached is not None:
                    return _replay_response(vault_root, scope, cached, interface=interface, state_home=state_home)

        prepared = prepare_fn()
        summary = dict(prepared.get("summary") or {})
        resolved_cmd = _normalize_command(str(command or summary.get("action") or ""))
        if not resolved_cmd:
            raise ValueError("Не определена команда операции для журнала.")
        summary.setdefault("action", resolved_cmd)
        tx_ops = list(prepared.get("tx_ops") or prepared.get("txOps") or ())
        if not tx_ops:
            return dict(prepared["result"])

        entries = [_normalize_entry(vault_root, e) for e in prepared["entries"]]
        guards = [_normalize_guard(g) for g in (prepared.get("guards") or ())]
        case_rename = prepared.get("case_rename")
        target_kind, target_id = str(prepared["target_kind"]), str(prepared["target_id"])
        cand_targets = {e["record_id"] for e in entries if e.get("record_id")} | set(candidate_target_ids) | {target_id}
        cand_paths = {e["rel_path"] for e in entries}
        if case_rename is not None:
            cand_paths.add(case_rename[0].relative_to(vault_root).as_posix())
        ops_recovery.check_incomplete_overlap(
            vault_root, candidate_paths=cand_paths, candidate_target_ids=cand_targets, state_home=state_home,
        )
        preview_confirmed = bool(summary.get("previewConfirmed", False))
        summary["entryCount"] = len(entries)
        if req_id is not None:
            summary["requestId"], summary["requestFingerprint"] = req_id, fp
        result_payload = dict(prepared["result"])

        def _pending_payload(op_id: str, seq: int) -> dict[str, Any]:
            return {
                **result_payload, "status": "applied_pending_history", "appliedPendingHistory": True, "opId": op_id,
                "warning": "Изменения применены в хранилище, но локальный журнал операций не успел зафиксировать запись. Не повторяйте операцию; выполните ops recover --apply.",
                "operation": {"opId": op_id, "seq": seq, "status": "PREPARED", "appliedPendingHistory": True,
                              "requestId": req_id, "replayed": False, "entryCount": len(entries), "previewConfirmed": preview_confirmed},
            }

        if case_rename is not None:
            ops_okr_helpers.prepare_case_rename(vault_root, case_rename[0], case_rename[1], entries, _verify_exact_case_paths)
            ops_okr_helpers.apply_case_rename(case_rename[0], case_rename[1])
        try:
            _verify_exact_case_paths(vault_root, entries)
            outcome, pending_history = ops_recovery.commit_journaled_tx(
                vault_root, command=resolved_cmd, interface=interface, actor=actor, owner_confirmed=owner_confirmed,
                target_kind=target_kind, target_id=target_id, summary=summary, entries=entries, guards=guards,
                tx_ops=tx_ops, request_id=req_id, request_fingerprint=fp,
                build_receipt=lambda oid, seq, priv: _compact_receipt(
                    resolved_cmd, result_payload, op_id=oid, seq=seq, request_id=req_id,
                    entry_count=len(entries), preview_confirmed=preview_confirmed, private=priv,
                ),
                pending_history_payload=_pending_payload, tx_reason=tx_reason, state_home=state_home,
            )
        except BaseException:
            if case_rename is not None:
                old_case_path, new_case_path = case_rename
                if not new_case_path.is_symlink() and os.path.lexists(new_case_path) and new_case_path.name in os.listdir(new_case_path.parent):
                    ops_okr_helpers.apply_case_rename(new_case_path, old_case_path)
            raise
        if pending_history:
            return outcome
        result = {
            **result_payload,
            "operation": {
                "opId": outcome["opId"], "seq": outcome["seq"], "status": "COMMITTED",
                "committedAt": outcome["committedAt"], "requestId": req_id, "replayed": False,
                "replayUntil": outcome["replayUntil"], "entryCount": outcome["entryCount"], "previewConfirmed": preview_confirmed,
            },
        }
        if outcome["cleanupWarning"] is not None:
            result["warning"] = outcome["cleanupWarning"]
        return result


def okr_create(
    root: Path | str, *, title: str, request_id: str | None = None, objective_id: str | None = None, objective: str | None = None,
    direction: str | None = None, kr_kind: str | None = None, unit: str | None = None, target: float | int | None = None,
    weight: float | int | None = None, context_project_id: str | None = None, task_ids: Sequence[str] = (),
    outcome: Mapping[str, Any] | None = None, criteria: Sequence[Mapping[str, Any]] = (), owner_confirmed: bool = False,
    reason: str = "", actor: str = "manual", interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled okr.create over okr.api.prepare_create_kr."""
    cand = tuple(x for x in (objective_id, context_project_id, *task_ids) if isinstance(x, str) and x)
    req = {"title": title, "objectiveId": objective_id, "objective": objective, "direction": direction, "krKind": kr_kind, "unit": unit,
           "target": target, "weight": weight, "contextProjectId": context_project_id, "taskIds": list(task_ids), "outcome": outcome,
           "criteria": list(criteria), "ownerConfirmed": owner_confirmed, "reason": reason, "actor": actor}
    return commit_prepared_okr_op(
        root, command="okr.create", candidate_target_ids=cand, interface=interface, actor=actor,
        owner_confirmed=owner_confirmed, request_id=request_id, state_home=state_home, request_payload=req,
        prepare_fn=lambda: okr_api.prepare_create_kr(
            root, title=title, request_id=request_id, objective_id=objective_id, objective=objective, direction=direction,
            kr_kind=kr_kind, unit=unit, target=target, weight=weight, context_project_id=context_project_id, task_ids=task_ids,
            outcome=outcome, criteria=criteria, owner_confirmed=owner_confirmed, reason=reason, actor=actor,
        ),
    )

def _remove_okr_card(
    root: Path | str, identifier: str, revision: str, *, mode: str, cascade_results: bool = False, reassign_to: str | None = None,
    preview: bool = False, token: str | None = None, force: bool = False, actor: str = "manual",
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    channel = "owner_web" if interface == "web" else "cli"
    if preview:
        vault = Path(root).expanduser().resolve()
        with storage.vault_lock(vault, write=False):
            return dict(okr_lifecycle.prepare_okr_removal(
                vault, identifier, revision, mode=mode, cascade_results=cascade_results, reassign_to=reassign_to,
                preview=True, token=token, require_token=True, force=force, actor=actor, channel=channel,
            )["preview"])
    return commit_prepared_okr_op(
        root, command=None, check_scopes=("plan.delete", "okr.delete"),
        prepare_fn=lambda: okr_lifecycle.prepare_okr_removal(
            root, identifier, revision, mode=mode, cascade_results=cascade_results, reassign_to=reassign_to,
            preview=False, token=token, require_token=True, force=force, actor=actor, channel=channel,
        ),
        request_payload={"id": identifier, "revision": revision, "mode": mode, "cascadeResults": cascade_results, "reassignTo": reassign_to, "force": force, "actor": actor},
        candidate_target_ids=tuple(x for x in (identifier, reassign_to) if x), interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def delete_okr_card(
    root: Path | str, identifier: str, revision: str, *, cascade_results: bool = False, reassign_to: str | None = None,
    preview: bool = False, token: str | None = None, force: bool = False, actor: str = "manual",
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled delete for plan, objective, or key_result."""
    return _remove_okr_card(root, identifier, revision, mode="delete", cascade_results=cascade_results, reassign_to=reassign_to,
                            preview=preview, token=token, force=force, actor=actor, request_id=request_id, interface=interface, state_home=state_home)

def archive_okr_card(
    root: Path | str, identifier: str, revision: str, *, cascade_results: bool = False, reassign_to: str | None = None,
    preview: bool = False, token: str | None = None, force: bool = False, actor: str = "manual",
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled archive for plan, objective, or key_result."""
    return _remove_okr_card(root, identifier, revision, mode="archive", cascade_results=cascade_results, reassign_to=reassign_to,
                            preview=preview, token=token, force=force, actor=actor, request_id=request_id, interface=interface, state_home=state_home)

def okr_rename(
    root: Path | str, identifier: str, *, kind: str, title: str, revision: str, result_id: str | None = None,
    actor: str = "manual", sync_filename: bool = False, request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled okr.rename with optional atomic sync_filename + link rewrites."""
    vault = Path(root).expanduser().resolve()
    def _prepare() -> dict[str, Any]:
        service = okr_api.KeyResults(vault)
        target_id = ops_okr_helpers.validate_okr_sync_filename(vault, service, kind=kind, target_id=identifier, result_id=result_id) if sync_filename else identifier
        prepared = okr_api.prepare_rename(service, identifier, kind=kind, title=title, revision=revision, result_id=result_id, actor=actor, sync_filename=sync_filename)
        return ops_okr_helpers.stage_sync_filename_on_prepared(vault, prepared, record_kind=kind, target_id=target_id, target_title=title) if (sync_filename and kind in ("objective", "key_result")) else prepared
    return commit_prepared_okr_op(
        vault, command="okr.rename", prepare_fn=_prepare, candidate_target_ids=tuple(x for x in (identifier, result_id) if x),
        request_payload={"id": identifier, "kind": kind, "title": title, "resultId": result_id, "actor": actor, "syncFilename": sync_filename},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def okr_move(
    root: Path | str, result_id: str, target_objective_id: str, *, plan_id: str | None = None, revision: str,
    allow_direction_change: bool = False, index: int | None = None, preview: bool = False, token: str | None = None,
    actor: str = "manual", request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled okr.move over okr.api.prepare_move_key_result."""
    if preview:
        return dict(okr_api.prepare_move_key_result(root, result_id, target_objective_id, plan_id=plan_id, revision=revision, allow_direction_change=allow_direction_change, index=index, preview=True, token=token, actor=actor)["result"])
    return commit_prepared_okr_op(
        root, command="okr.move", candidate_target_ids=tuple(x for x in (result_id, target_objective_id, plan_id) if x),
        prepare_fn=lambda: okr_api.prepare_move_key_result(root, result_id, target_objective_id, plan_id=plan_id, revision=revision, allow_direction_change=allow_direction_change, index=index, preview=False, token=token, actor=actor),
        request_payload={"resultId": result_id, "targetObjectiveId": target_objective_id, "planId": plan_id, "allowDirectionChange": allow_direction_change, "index": index, "actor": actor},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def okr_order(
    root: Path | str, plan_id: str, *, objective_order: Sequence[str] | None = None, objective_id: str | None = None,
    result_order: Sequence[str] | None = None, revision: str | None = None, actor: str = "manual",
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled okr.order over okr.api.prepare_okr_order."""
    return commit_prepared_okr_op(
        root, command="okr.order", candidate_target_ids=tuple(x for x in (plan_id, objective_id) if x),
        prepare_fn=lambda: okr_api.prepare_okr_order(root, plan_id, objective_order=objective_order, objective_id=objective_id, result_order=result_order, revision=revision, actor=actor),
        request_payload={"planId": plan_id, "objectiveOrder": list(objective_order) if objective_order is not None else None,
                         "objectiveId": objective_id, "resultOrder": list(result_order) if result_order is not None else None, "actor": actor},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def okr_weights(
    root: Path | str, scope: str, owner_id: str, items: Sequence[Mapping[str, Any]], *, allow_partial: bool = False,
    revision: str | None = None, preview: bool = False, token: str | None = None, actor: str = "manual",
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled okr.weights over okr.api.prepare_weights_batch."""
    if preview:
        return dict(okr_api.prepare_weights_batch(root, scope, owner_id, items, allow_partial=allow_partial, revision=revision, preview=True, token=token, actor=actor)["result"])
    return commit_prepared_okr_op(
        root, command="okr.weights", candidate_target_ids=(owner_id,),
        prepare_fn=lambda: okr_api.prepare_weights_batch(root, scope, owner_id, items, allow_partial=allow_partial, revision=revision, preview=False, token=token, actor=actor),
        request_payload={"scope": scope, "ownerId": owner_id, "items": list(items), "allowPartial": allow_partial, "actor": actor},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def okr_criterion_rename(
    root: Path | str, kr_id: str, criterion_id: str, *, title: str, short_label: object = _UNSET, revision: str,
    actor: str = "manual", request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled okr.criterion_rename over okr.api.prepare_rename_criterion."""
    kw: dict[str, Any] = {"short_label": short_label} if short_label is not _UNSET else {}
    return commit_prepared_okr_op(
        root, command="okr.criterion_rename", candidate_target_ids=(kr_id,),
        prepare_fn=lambda: okr_api.prepare_rename_criterion(okr_api.KeyResults(root), kr_id, criterion_id, title=title, revision=revision, actor=actor, **kw),
        request_payload={"krId": kr_id, "criterionId": criterion_id, "title": title, "shortLabel": None if short_label is _UNSET else short_label, "actor": actor},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def okr_criterion_delete(
    root: Path | str, kr_id: str, criterion_id: str, *, revision: str, preview: bool = False, token: str | None = None,
    actor: str = "manual", request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled okr.criterion_delete over okr.api.prepare_delete_criterion."""
    if preview:
        return dict(okr_api.prepare_delete_criterion(okr_api.KeyResults(root), kr_id, criterion_id, revision=revision, preview=True, token=token, actor=actor)["result"])
    return commit_prepared_okr_op(
        root, command="okr.criterion_delete", candidate_target_ids=(kr_id,),
        prepare_fn=lambda: okr_api.prepare_delete_criterion(okr_api.KeyResults(root), kr_id, criterion_id, revision=revision, preview=False, token=token, actor=actor),
        request_payload={"krId": kr_id, "criterionId": criterion_id, "actor": actor},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def plan_scope(
    root: Path | str, identifier: str, revision: str, *, kind: str | None = None, row_id: str | None = None,
    reason: str | None = None, preview: bool = False, token: str | None = None, actor: str = "ai",
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled plan.scope over planning.api.prepare_plan_edit(action='set_scope')."""
    if preview:
        return dict(planning_api.prepare_plan_edit(root, "set_scope", identifier, revision, kind=kind, row_id=row_id, reason=reason, preview=True, token=token, actor=actor)["result"])
    return commit_prepared_okr_op(
        root, command="plan.scope", candidate_target_ids=tuple(x for x in (identifier, row_id) if x),
        prepare_fn=lambda: planning_api.prepare_plan_edit(root, "set_scope", identifier, revision, kind=kind, row_id=row_id, reason=reason, preview=False, token=token, actor=actor),
        request_payload={"id": identifier, "kind": kind, "rowId": row_id, "reason": reason, "actor": actor},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def plan_activate(
    root: Path | str, identifier: str, *, revision: str, request_id: str | None = None, as_of: str | None = None,
    actor: str = "manual", interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled plan.activate over planning.api.prepare_activate_plan."""
    return commit_prepared_okr_op(
        root, command="plan.activate", candidate_target_ids=(identifier,),
        prepare_fn=lambda: planning_api.prepare_activate_plan(root, identifier, revision=revision, request_id=request_id, as_of=as_of),
        request_payload={"id": identifier, "revision": revision, "asOf": as_of},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def plan_rename(
    root: Path | str, identifier: str, *, title: str, period: object = _UNSET, preview: bool = False,
    token: str | None = None, revision: str | None = None, sync_filename: bool = False, actor: str = "manual",
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled plan.rename with optional atomic sync_filename + link rewrites."""
    vault = Path(root).expanduser().resolve()
    kw: dict[str, Any] = {"period": period} if period is not _UNSET else {}
    if preview:
        res = planning_api.prepare_rename_plan(vault, identifier, title=title, preview=True, token=token, revision=revision, **kw)
        if not sync_filename:
            return res
        from .lifecycle.rename_move import sync_card_filename
        synced = sync_card_filename(vault, res["id"], res["revision"], new_title=title, dry_run=True)
        return {**res, "from": synced["from"], "to": synced["to"], "affectedLinks": synced["affectedLinks"], "syncFilename": True}
    def _prepare() -> dict[str, Any]:
        prepared = planning_api.prepare_rename_plan(vault, identifier, title=title, preview=False, token=token, revision=revision, **kw)
        return ops_okr_helpers.stage_sync_filename_on_prepared(vault, prepared, record_kind="plan", target_id=str(prepared["target_id"]), target_title=title) if sync_filename else prepared
    return commit_prepared_okr_op(
        vault, command="plan.rename", prepare_fn=_prepare,
        request_payload={"id": identifier, "title": title, "period": None if period is _UNSET else period, "syncFilename": sync_filename},
        candidate_target_ids=(identifier,), interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def gantt_outcome(
    root: Path | str, plan_id: str, owner_key: str, *, mode: str, revision: str, due: str | None = None,
    completed: object = _UNSET, confirmed_on_time: bool = False, reason: str = "", due_quarter: str | None = None,
    actor: str = "manual", sources: list[dict[str, Any]] | None = None, start: object = _UNSET, due_month: str | None = None,
    proposed_month: str | None = None, clear_proposal: bool = False, clear_deadline: bool = False,
    customer_decision: bool = False, owner_confirmed: bool = False, date_basis: Mapping[str, Any] | None = None,
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled gantt.outcome over planning.api.prepare_set_outcome."""
    kw: dict[str, Any] = {k: v for k, v in (("completed", completed), ("start", start)) if v is not _UNSET}
    return commit_prepared_okr_op(
        root, command="gantt.outcome", candidate_target_ids=(plan_id,),
        prepare_fn=lambda: planning_api.prepare_set_outcome(
            root, plan_id, owner_key, revision=revision, mode=mode, due=due, confirmed_on_time=confirmed_on_time,
            reason=reason, due_quarter=due_quarter, actor=actor, sources=sources, due_month=due_month, proposed_month=proposed_month,
            clear_proposal=clear_proposal, clear_deadline=clear_deadline, customer_decision=customer_decision, owner_confirmed=owner_confirmed, date_basis=date_basis, **kw,
        ),
        request_payload={"planId": plan_id, "ownerKey": owner_key, "mode": mode, "due": due, "confirmedOnTime": confirmed_on_time, "reason": reason,
                         "dueQuarter": due_quarter, "actor": actor, "sources": list(sources) if sources is not None else None, "dueMonth": due_month,
                         "proposedMonth": proposed_month, "clearProposal": clear_proposal, "clearDeadline": clear_deadline,
                         "customerDecision": customer_decision, "ownerConfirmed": owner_confirmed, "dateBasis": date_basis, **kw},
        interface=interface, actor=actor, owner_confirmed=owner_confirmed, request_id=request_id, state_home=state_home,
    )

def task_readiness(
    root: Path | str, task_id: str, *, value: str | int | float, date: str, kind: str, revision: str, actor: str = "manual",
    reason: str | None = None, source: object = None, sources: Sequence[object] | None = None, work_event_id: str | None = None,
    owner_confirmed: bool = False, count: Sequence[int] | None = None, from_gantt: bool = False,
    request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled task.readiness over okr.api.prepare_readiness."""
    return commit_prepared_okr_op(
        root, command="task.readiness", candidate_target_ids=(task_id,),
        prepare_fn=lambda: okr_api.prepare_readiness(
            root, task_id, value=value, date=date, kind=kind, revision=revision, actor=actor, reason=reason, source=source,
            sources=sources, work_event_id=work_event_id, owner_confirmed=owner_confirmed, count=count, from_gantt=from_gantt,
        ),
        request_payload={"taskId": task_id, "value": value, "date": date, "kind": kind, "actor": actor, "reason": reason, "source": source,
                         "sources": list(sources) if sources is not None else None, "workEventId": work_event_id, "ownerConfirmed": owner_confirmed,
                         "count": list(count) if count is not None else None, "fromGantt": from_gantt},
        interface=interface, actor=actor, owner_confirmed=owner_confirmed, request_id=request_id, state_home=state_home,
    )

def plan_close(
    root: Path | str, identifier: str, revision: str | None = None, *, as_of: str | None = None,
    actor: str = "manual", request_id: str | None = None, interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled plan.close over planning.api.prepare_close."""
    return commit_prepared_okr_op(
        root, command="plan.close", candidate_target_ids=(identifier,),
        prepare_fn=lambda: planning_api.prepare_close(root, identifier, revision, as_of=as_of, request_id=request_id),
        request_payload={"id": identifier, "revision": revision, "asOf": as_of},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )

def plan_carryover(
    root: Path | str, source_plan_id: str, *, period: str, title: str | None = None, target_plan_id: str | None = None,
    selection: Sequence[Mapping[str, Any]] | None = None, exclude_task_statuses: Sequence[str] | None = None,
    preview: bool = False, token: str | None = None, actor: str = "manual", request_id: str | None = None,
    interface: str = "python", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Journaled plan.carryover over planning.api.prepare_carryover."""
    if preview:
        return dict(planning_api.prepare_carryover(
            root, source_plan_id, period=period, title=title, target_plan_id=target_plan_id, selection=selection,
            exclude_task_statuses=exclude_task_statuses, preview=True, token=token, request_id=request_id, actor=actor,
        )["result"])
    return commit_prepared_okr_op(
        root, command="plan.carryover", candidate_target_ids=tuple(x for x in (target_plan_id, source_plan_id) if x),
        prepare_fn=lambda: planning_api.prepare_carryover(
            root, source_plan_id, period=period, title=title, target_plan_id=target_plan_id, selection=selection,
            exclude_task_statuses=exclude_task_statuses, preview=False, token=token, request_id=request_id, actor=actor,
        ),
        request_payload={"sourcePlanId": source_plan_id, "period": period, "title": title, "targetPlanId": target_plan_id,
                         "selection": [dict(o) for o in selection] if selection is not None else None,
                         "excludeTaskStatuses": list(exclude_task_statuses) if exclude_task_statuses is not None else None, "actor": actor},
        interface=interface, actor=actor, request_id=request_id, state_home=state_home,
    )
