"""Journaled 7-step close_with_cascade orchestration over projects.api.plan_close_with_cascade."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Mapping, Sequence

from ..core import op_log, storage
from ..projects import api as projects_api
from . import ops_recovery, ops_visibility


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_request_id(request_id: str | None) -> str | None:
    if request_id is None:
        return None
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128 or request_id.splitlines() != [request_id] or "\0" in request_id:
        raise ValueError("Некорректный идентификатор запроса request_id.")
    return request_id


def _request_fingerprint(
    *,
    target_kind: str,
    target_id: str,
    resolution: str,
    date: str | None,
    reason: str | None,
    source: Mapping[str, Any] | None,
    actor: str,
    owner_confirmed: bool,
    revision: str | None,
    include_project: bool,
    include_tasks: bool,
    include_criteria: bool,
    force_project: bool,
    task_ids: Sequence[str] | None,
    preview_revision: str | None,
) -> str:
    payload = {
        "command": "close_with_cascade",
        "targetKind": target_kind,
        "targetId": target_id,
        "resolution": resolution,
        "date": date,
        "reason": reason,
        "source": dict(source) if source is not None else None,
        "actor": actor,
        "ownerConfirmed": owner_confirmed,
        "revision": revision,
        "includeProject": include_project,
        "includeTasks": include_tasks,
        "includeCriteria": include_criteria,
        "forceProject": force_project,
        "taskIds": list(task_ids) if task_ids is not None else None,
        "previewRevision": preview_revision,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(raw)


def _verify_exact_case_paths(root: Path, changes: Sequence[Mapping[str, Any]]) -> None:
    seen: set[str] = set()
    for ch in changes:
        rel_str = str(ch["relPath"])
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


def _build_entries_and_guards(
    planned: Mapping[str, Any],
    *,
    target_kind: str,
    target_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    guards: list[dict[str, Any]] = []
    for ch in planned["changes"]:
        before_bytes = ch["beforeBytes"]
        after_bytes = ch["afterBytes"]
        entries.append({
            "rel_path": ch["relPath"],
            "record_kind": ch["recordKind"],
            "record_id": ch["recordId"],
            "action": ch["action"],
            "before_bytes": before_bytes,
            "after_bytes": after_bytes,
            "paired_path": ch["pairedPath"],
        })
        if after_bytes is None:
            guards.append({
                "guard_type": "file_absent",
                "target_kind": ch["recordKind"],
                "target_id": ch["recordId"],
                "rel_path": ch["relPath"],
                "expected": {"absent": True},
            })
        else:
            guards.append({
                "guard_type": "file_sha256",
                "target_kind": ch["recordKind"],
                "target_id": ch["recordId"],
                "rel_path": ch["relPath"],
                "expected": {"sha256": _sha256_bytes(after_bytes), "byteLen": len(after_bytes)},
            })

    raw_guards = planned["guards"]
    for plan_info in raw_guards.get("plans", ()):
        guards.append({
            "guard_type": "plan_state",
            "target_kind": "plan",
            "target_id": plan_info["id"],
            "rel_path": plan_info["path"],
            "expected": plan_info,
        })
    parent_info = raw_guards.get("parent", {})
    if parent_info.get("parentTasks") or parent_info.get("parentProject") or parent_info.get("parentObjective"):
        guards.append({
            "guard_type": "parent_state",
            "target_kind": target_kind,
            "target_id": target_id,
            "rel_path": None,
            "expected": parent_info,
        })
    for obj in raw_guards.get("objectives", ()):
        guards.append({
            "guard_type": "objective_state",
            "target_kind": "objective",
            "target_id": obj["id"],
            "rel_path": obj["path"],
            "expected": obj,
        })
    seen_kr_ids: set[str] = set()
    kr_guard = raw_guards.get("keyResult")
    if kr_guard is not None:
        seen_kr_ids.add(str(kr_guard["id"]))
        guards.append({
            "guard_type": "kr_metrics",
            "target_kind": "key_result",
            "target_id": kr_guard["id"],
            "rel_path": kr_guard["path"],
            "expected": kr_guard,
        })
    for linked_kr in raw_guards.get("linkedKeyResults") or ():
        lkr_id = str(linked_kr["id"])
        if lkr_id in seen_kr_ids:
            continue
        seen_kr_ids.add(lkr_id)
        guards.append({
            "guard_type": "kr_metrics",
            "target_kind": "key_result",
            "target_id": lkr_id,
            "rel_path": linked_kr["path"],
            "expected": linked_kr,
        })
    if raw_guards.get("remainingOpenTasks"):
        guards.append({
            "guard_type": "remaining_open_tasks",
            "target_kind": target_kind,
            "target_id": target_id,
            "rel_path": None,
            "expected": raw_guards["remainingOpenTasks"],
        })
    guards.append({
        "guard_type": "cascade_inputs",
        "target_kind": target_kind,
        "target_id": target_id,
        "rel_path": None,
        "expected": raw_guards["inputs"],
    })
    for src in raw_guards.get("sources", ()):
        guards.append({
            "guard_type": "source_revision",
            "target_kind": "source",
            "target_id": None,
            "rel_path": src["path"],
            "expected": src,
        })
    return entries, guards


def _replay_response(
    vault_root: Path,
    cached: Mapping[str, Any],
    *,
    interface: str,
    state_home: Path | str | None,
) -> dict[str, Any]:
    outcome = cached["outcome"]
    if outcome == "INCOMPLETE":
        raise ops_recovery.OpLogOutcomeUnknownError(
            "Предыдущая попытка с этим request_id завершилась в состоянии INCOMPLETE."
        )
    if outcome == "ABORTED":
        raise op_log.OpLogConflictError(
            "Предыдущая попытка с этим request_id была прервана (ABORTED). Используйте новый request_id."
        )
    policy = ops_visibility.VaultVisibilityPolicy(vault_root)
    op_id = cached.get("opId")
    is_private = False
    if op_id:
        op_row = op_log.get_operation(
            vault_root, op_id, state_home=state_home,
            visibility_policy=policy, include_personal=(interface == "web"),
            allow_binding_mismatch=True,
        )
        is_private = bool(op_row and op_row.get("private"))
    receipt = dict(cached["receipt"])
    if is_private and interface != "web":
        receipt = {
            "action": "close_with_cascade",
            "dryRun": False,
            "redacted": True,
            "operation": dict(receipt.get("operation") or {}),
        }
    op_meta = dict(receipt.get("operation") or {})
    op_meta["replayed"] = True
    op_meta["historyExpired"] = cached["historyExpired"]
    op_meta["replayUntil"] = cached["replayUntil"]
    receipt["operation"] = op_meta
    return receipt


def _compact_receipt(
    planned: Mapping[str, Any],
    *,
    op_id: str,
    seq: int,
    request_id: str | None,
    entry_count: int,
    preview_confirmed: bool,
    private: bool,
) -> dict[str, Any]:
    op_meta = {
        "opId": op_id,
        "seq": seq,
        "status": "COMMITTED",
        "requestId": request_id,
        "replayed": False,
        "entryCount": entry_count,
        "previewConfirmed": preview_confirmed,
    }
    if private:
        return {
            "action": "close_with_cascade",
            "dryRun": False,
            "redacted": True,
            "operation": op_meta,
        }
    res = dict(planned["result"])
    res["operation"] = op_meta
    return res


def close_with_cascade(
    root: Path | str,
    *,
    target_kind: str,
    target_id: str,
    resolution: str = "measured",
    date: str | None = None,
    reason: str | None = None,
    source: dict[str, Any] | None = None,
    actor: str = "manual",
    owner_confirmed: bool = True,
    revision: str | None = None,
    include_project: bool = True,
    include_tasks: bool = True,
    include_criteria: bool = True,
    force_project: bool = False,
    task_ids: list[str] | None = None,
    dry_run: bool = False,
    preview_revision: str | None = None,
    request_id: str | None = None,
    interface: str = "python",
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Close a project, key result, or task with journaled 7-step commit protocol and op_log guards."""
    if interface not in op_log.OP_INTERFACES:
        raise ValueError(f"Некорректный интерфейс вызова: {interface}")
    req_id = _validate_request_id(request_id)
    if preview_revision is not None and (not isinstance(preview_revision, str) or not preview_revision.strip()):
        raise ValueError("Некорректный токен preview_revision.")
    vault_root = Path(root).expanduser().resolve()

    if dry_run:
        planned = projects_api.plan_close_with_cascade(
            vault_root, target_kind=target_kind, target_id=target_id, resolution=resolution,
            date=date, reason=reason, source=source, actor=actor, owner_confirmed=owner_confirmed,
            revision=revision, include_project=include_project, include_tasks=include_tasks,
            include_criteria=include_criteria, force_project=force_project, task_ids=task_ids,
            dry_run=True, preview_revision=preview_revision,
        )
        return dict(planned["preview"])

    fp = _request_fingerprint(
        target_kind=target_kind, target_id=target_id, resolution=resolution, date=date,
        reason=reason, source=source, actor=actor, owner_confirmed=owner_confirmed,
        revision=revision, include_project=include_project, include_tasks=include_tasks,
        include_criteria=include_criteria, force_project=force_project, task_ids=task_ids,
        preview_revision=preview_revision,
    )

    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        ops_recovery.reconcile_before_write(vault_root, candidate_target_ids={target_id}, state_home=state_home)

        if req_id is not None:
            try:
                cached = op_log.check_request(vault_root, "close_with_cascade", req_id, fp, state_home=state_home)
            except (op_log.OpLogPathError, op_log.OpLogCorruptError, sqlite3.Error, OSError) as error:
                raise ops_recovery.OpLogStorageUnavailableError(str(error)) from error
            if cached is not None:
                return _replay_response(vault_root, cached, interface=interface, state_home=state_home)

        planned = projects_api.plan_close_with_cascade(
            vault_root, target_kind=target_kind, target_id=target_id, resolution=resolution,
            date=date, reason=reason, source=source, actor=actor, owner_confirmed=owner_confirmed,
            revision=revision, include_project=include_project, include_tasks=include_tasks,
            include_criteria=include_criteria, force_project=force_project, task_ids=task_ids,
            dry_run=False, preview_revision=preview_revision,
        )
        tx_ops = planned["txOps"]
        if not tx_ops:
            return dict(planned["result"])

        _verify_exact_case_paths(vault_root, planned["changes"])
        cand_paths = {str(ch["relPath"]) for ch in planned["changes"]}
        cand_targets = {str(ch["recordId"]) for ch in planned["changes"] if ch.get("recordId")} | {target_id}
        ops_recovery.check_incomplete_overlap(
            vault_root, candidate_paths=cand_paths, candidate_target_ids=cand_targets, state_home=state_home,
        )
        entries, guards = _build_entries_and_guards(planned, target_kind=target_kind, target_id=target_id)
        summary: dict[str, Any] = {
            "action": "close_with_cascade", "resolution": planned["status"], "targetKind": target_kind,
            "targetTitle": planned["target"].get("title"), "updatedPaths": planned["result"]["updatedPaths"],
            "entryCount": len(entries), "previewConfirmed": planned["previewConfirmed"],
        }
        if planned.get("source") is not None:
            summary["source"] = planned["source"]
        if req_id is not None:
            summary["requestId"] = req_id
            summary["requestFingerprint"] = fp

        def _pending_payload(op_id: str, seq: int) -> dict[str, Any]:
            return {
                **planned["result"], "status": "applied_pending_history", "appliedPendingHistory": True, "opId": op_id,
                "warning": "Изменения применены в хранилище, но локальный журнал операций не успел зафиксировать запись. Не повторяйте операцию; выполните ops recover --apply.",
                "operation": {"opId": op_id, "seq": seq, "status": "PREPARED", "appliedPendingHistory": True, "requestId": req_id, "replayed": False, "entryCount": len(entries), "previewConfirmed": planned["previewConfirmed"]},
            }

        outcome, pending_history = ops_recovery.commit_journaled_tx(
            vault_root, command="close_with_cascade", interface=interface, actor=actor,
            owner_confirmed=owner_confirmed, target_kind=target_kind, target_id=target_id,
            summary=summary, entries=entries, guards=guards, tx_ops=tx_ops,
            request_id=req_id, request_fingerprint=fp,
            build_receipt=lambda oid, seq, priv: _compact_receipt(
                planned, op_id=oid, seq=seq, request_id=req_id, entry_count=len(entries),
                preview_confirmed=planned["previewConfirmed"], private=priv,
            ),
            pending_history_payload=_pending_payload, state_home=state_home,
        )
        if pending_history:
            return outcome
        result = {
            **planned["result"],
            "operation": {
                "opId": outcome["opId"], "seq": outcome["seq"], "status": "COMMITTED",
                "committedAt": outcome["committedAt"], "requestId": req_id, "replayed": False,
                "replayUntil": outcome["replayUntil"], "entryCount": outcome["entryCount"],
                "previewConfirmed": planned["previewConfirmed"],
            },
        }
        if outcome["cleanupWarning"] is not None:
            result["warning"] = outcome["cleanupWarning"]
        return result
