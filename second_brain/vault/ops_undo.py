"""Read, diff, safe undo, detach, and GC services for the operation journal (Stage 1A.2)."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Mapping, Sequence

from ..core import op_log, state_store, storage
from ..okr import api as okr_api
from ..planning import api as planning
from . import ops_recovery, ops_visibility
from .lifecycle import references as lifecycle_refs


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utf8_chunk(raw: bytes, *, offset: int, limit: int) -> dict[str, Any]:
    total = len(raw)
    if offset >= total:
        return {"text": "", "offset": offset, "nextOffset": total, "limit": limit, "total": total, "truncated": False}
    start = offset
    while start < total and (raw[start] & 0xC0) == 0x80:
        start += 1
    end = min(total, start + limit)
    if end < total:
        while end > start and (raw[end] & 0xC0) == 0x80:
            end -= 1
        if end == start:
            end = start + 1
            while end < total and (raw[end] & 0xC0) == 0x80:
                end += 1
    return {
        "text": raw[start:end].decode("utf-8"),
        "offset": start,
        "nextOffset": end,
        "limit": limit,
        "total": total,
        "truncated": end < total,
    }


def _open_ro_db(root: Path, *, state_home: Path | str | None = None) -> tuple[sqlite3.Connection | None, str, Path]:
    binding, _, _ = op_log.compute_directory_binding(root)
    db_path = op_log.resolve_op_log_db_path(root, state_home=state_home)
    if not os.path.lexists(db_path):
        return None, binding, db_path
    conn = op_log.connect_op_log(db_path, readonly=True, expected_binding=binding, allow_binding_mismatch=True)
    return conn, binding, db_path


def _find_child_undo(conn: sqlite3.Connection, op_id: str) -> str | None:
    row = conn.execute(
        "SELECT op_id FROM operations WHERE undoes_op_id = ? AND status = 'COMMITTED' ORDER BY seq DESC LIMIT 1",
        (op_id,),
    ).fetchone()
    return str(row[0]) if row else None


def _check_no_vault_symlink(root: Path, rel_path: str) -> None:
    cur = root
    for part in Path(rel_path).parts:
        cur = cur / part
        if os.path.islink(cur):
            raise op_log.OpLogConflictError(f"Символическая ссылка в пути хранилища: {rel_path}")


def _verify_exact_case(root: Path, rel_path: str) -> bool:
    cur = root
    for part in Path(rel_path).parts:
        if not os.path.lexists(cur / part):
            return True
        if os.path.islink(cur / part) or part not in os.listdir(cur):
            return False
        cur = cur / part
    return True


def _build_diff_bytes(conn: sqlite3.Connection, entries: Sequence[Mapping[str, Any]]) -> bytes:
    chunks: list[str] = []
    for entry in entries:
        rel = str(entry["relPath"])
        b_raw = op_log.read_blob_verified(conn, entry["beforeSha"]) if entry.get("beforeSha") else None
        a_raw = op_log.read_blob_verified(conn, entry["afterSha"]) if entry.get("afterSha") else None
        b_lines = b_raw.decode("utf-8", errors="replace").splitlines(keepends=True) if b_raw is not None else []
        a_lines = a_raw.decode("utf-8", errors="replace").splitlines(keepends=True) if a_raw is not None else []
        diff_lines = list(difflib.unified_diff(b_lines, a_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}"))
        if diff_lines:
            chunks.append("".join(diff_lines))
    return ("\n".join(chunks)).encode("utf-8")


def _check_plan_guard(
    root: Path,
    plan_svc: planning.Planning,
    expected: Mapping[str, Any],
    affected_task_ids: set[str],
    conflicts: list[dict[str, Any]],
) -> None:
    plan_id = str(expected["id"])
    try:
        p_path, _, p_rec, _ = plan_svc.find("plan", plan_id)
    except (FileNotFoundError, ValueError, storage.ConflictError):
        conflicts.append({"code": "plan_missing", "relPath": expected.get("path"), "message": f"План «{plan_id}» не найден или повреждён."})
        return
    if planning.closed_metadata(p_rec) is not None:
        conflicts.append({"code": "plan_closed", "relPath": p_path.relative_to(root).as_posix(), "message": f"План «{p_rec['title']}» уже закрыт."})
        return
    parents = planning.parent_links(p_rec["body"], root=root, plan_id=plan_id)
    exp_links = expected.get("parentLinks") or {}
    cur_links = {str(k): str(v) for k, v in parents.items() if str(k) in affected_task_ids or str(v) in affected_task_ids}
    if cur_links != exp_links:
        conflicts.append({"code": "plan_hierarchy_changed", "relPath": p_path.relative_to(root).as_posix(), "message": "Иерархия задач в плане изменилась."})


def _check_parent_guard(
    root: Path,
    plan_svc: planning.Planning,
    expected: Mapping[str, Any],
    affected_task_ids: set[str],
    affected_project_ids: set[str],
    conflicts: list[dict[str, Any]],
) -> None:
    for pt in expected.get("parentTasks") or ():
        if str(pt["id"]) in affected_task_ids:
            continue
        try:
            _, _, rec, _ = plan_svc.find("task", str(pt["id"]))
        except (FileNotFoundError, ValueError, storage.ConflictError):
            conflicts.append({"code": "parent_missing", "relPath": pt.get("path"), "message": "Родительская задача не найдена."})
            continue
        if rec["revision"] != pt.get("revision"):
            conflicts.append({"code": "parent_state_changed", "relPath": pt.get("path"), "message": "Родительская задача изменилась после операции."})
    pp = expected.get("parentProject")
    if isinstance(pp, Mapping) and str(pp["id"]) not in affected_project_ids:
        try:
            p_path = storage.find_record(root, str(pp["id"]))
            p_rec = storage.read_record(p_path)
            state_store.apply_revision(root, p_rec)
            if p_rec.get("status") != pp.get("status"):
                conflicts.append({"code": "parent_project_changed", "relPath": pp.get("path"), "message": "Статус родительского проекта изменился."})
        except (FileNotFoundError, ValueError, storage.ConflictError):
            conflicts.append({"code": "parent_project_missing", "relPath": pp.get("path"), "message": "Родительский проект не найден."})


def _check_kr_guard(
    root: Path,
    kr_svc: okr_api.KeyResults,
    expected: Mapping[str, Any],
    affected_kr_ids: set[str],
    op_command: str,
    conflicts: list[dict[str, Any]],
) -> None:
    kr_id = str(expected["id"])
    try:
        _, _, kr_rec, _ = kr_svc.find(kr_id)
    except (FileNotFoundError, ValueError, storage.ConflictError):
        conflicts.append({"code": "kr_missing", "relPath": expected.get("path"), "message": "Ключевой результат не найден."})
        return
    if kr_rec.get("md_revision", kr_rec["revision"]) != expected.get("mdRevision"):
        conflicts.append({"code": "kr_markdown_changed", "relPath": expected.get("path"), "message": "Карточка или критерии КР изменились."})
    ledger_rows, _ = okr_api.read_ledger(kr_rec, root=root)
    if len(ledger_rows) != expected.get("measurementCount"):
        conflicts.append({"code": "kr_measurements_changed", "relPath": expected.get("path"), "message": "Появились новые измерения ключевого результата."})
    _, crit_events = okr_api.read_events(kr_rec, root=root)
    expected_crit = int(expected.get("criteriaEventCount", 0))
    if kr_id in affected_kr_ids and op_command == "close_with_cascade":
        expected_crit += len(expected.get("openCriteria") or ())
    if len(crit_events) != expected_crit:
        conflicts.append({"code": "kr_criteria_events_changed", "relPath": expected.get("path"), "message": "Критерии ключевого результата изменились после операции."})
    if kr_id not in affected_kr_ids and expected.get("revision") and kr_rec["revision"] != expected.get("revision"):
        conflicts.append({"code": "kr_state_changed", "relPath": expected.get("path"), "message": "Связанный ключевой результат изменился после операции."})


def _collect_plan_descendants(root: Path, plan_svc: planning.Planning, seed_ids: Sequence[str]) -> set[str]:
    children_by_parent: dict[str, list[str]] = {}
    for _, _, p_rec, _ in plan_svc.entries("plan"):
        if planning.closed_metadata(p_rec) is not None:
            continue
        for child_id, parent_id in planning.parent_links(p_rec["body"], root=root, plan_id=p_rec["id"]).items():
            children_by_parent.setdefault(str(parent_id), []).append(str(child_id))
    seen = set(seed_ids)
    stack = list(seed_ids)
    while stack:
        cur = stack.pop()
        for child_id in children_by_parent.get(cur, ()):
            if child_id not in seen:
                seen.add(child_id)
                stack.append(child_id)
    return seen


def _check_cascade_scope_guard(
    root: Path,
    plan_svc: planning.Planning,
    expected: Mapping[str, Any],
    affected_task_ids: set[str],
    remaining_task_ids: set[str],
    conflicts: list[dict[str, Any]],
) -> None:
    target_kind = expected.get("targetKind")
    target_id = str(expected.get("targetId", ""))
    if not expected.get("includeTasks", True):
        return
    all_tasks = {str(t_rec["id"]): t_rec for _, _, t_rec, _ in plan_svc.read_entries("task")}
    if target_kind == "task":
        seeds = [target_id] if target_id else sorted(affected_task_ids)
        for tid in _collect_plan_descendants(root, plan_svc, seeds) - affected_task_ids:
            t_rec = all_tasks.get(tid)
            if t_rec and not t_rec.get("completed") and t_rec.get("resolution") != "cancelled":
                conflicts.append({"code": "cascade_scope_changed", "relPath": None, "message": "У задачи появились новые открытые подзадачи."})
                break
    elif target_kind == "project":
        for tid, t_rec in all_tasks.items():
            if t_rec.get("project") == target_id and tid not in affected_task_ids and tid not in remaining_task_ids:
                if not t_rec.get("completed") and t_rec.get("resolution") != "cancelled":
                    conflicts.append({"code": "cascade_scope_changed", "relPath": None, "message": "В проекте появились новые открытые задачи."})
                    break
    elif target_kind == "key_result":
        try:
            kr_path, _, kr_rec, _ = okr_api.KeyResults(root).find(target_id)
        except (FileNotFoundError, ValueError, storage.ConflictError):
            return
        linked_ids, _ = planning.membership(kr_rec["body"], root=root, record=kr_rec, card_path=kr_path)
        for tid in _collect_plan_descendants(root, plan_svc, list(linked_ids)) - affected_task_ids:
            t_rec = all_tasks.get(tid)
            if t_rec and not t_rec.get("completed") and t_rec.get("resolution") != "cancelled":
                conflicts.append({"code": "cascade_scope_changed", "relPath": None, "message": "У ключевого результата появились новые открытые задачи."})
                break


def _verify_domain_guards(root: Path, op: Mapping[str, Any], conflicts: list[dict[str, Any]]) -> None:
    guards = op.get("guards") or ()
    plan_svc = planning.Planning(root)
    kr_svc = okr_api.KeyResults(root)
    entries = op.get("entries") or ()
    affected_task_ids = {str(e["recordId"]) for e in entries if e.get("recordKind") == "task" and e.get("recordId")}
    affected_project_ids = {str(e["recordId"]) for e in entries if e.get("recordKind") == "project" and e.get("recordId")}
    affected_kr_ids = {str(e["recordId"]) for e in entries if e.get("recordKind") == "key_result" and e.get("recordId")}
    op_command = str(op.get("command", ""))
    remaining_task_ids: set[str] = set()
    for g in guards:
        if g.get("guardType") == "remaining_open_tasks":
            for item in g.get("expected") or ():
                if item.get("taskId"):
                    remaining_task_ids.add(str(item["taskId"]))

    for g in guards:
        gtype = g.get("guardType")
        exp = g.get("expected")
        if gtype == "plan_state" and isinstance(exp, Mapping):
            _check_plan_guard(root, plan_svc, exp, affected_task_ids, conflicts)
        elif gtype == "parent_state" and isinstance(exp, Mapping):
            _check_parent_guard(root, plan_svc, exp, affected_task_ids, affected_project_ids, conflicts)
        elif gtype == "objective_state" and isinstance(exp, Mapping):
            try:
                obj = kr_svc.objective(str(exp["id"]))
                if obj["revision"] != exp.get("revision"):
                    conflicts.append({"code": "objective_changed", "relPath": exp.get("path"), "message": "Связанная цель изменилась после операции."})
            except (FileNotFoundError, ValueError, storage.ConflictError):
                conflicts.append({"code": "objective_missing", "relPath": exp.get("path"), "message": "Связанная цель не найдена."})
        elif gtype == "kr_metrics" and isinstance(exp, Mapping):
            _check_kr_guard(root, kr_svc, exp, affected_kr_ids, op_command, conflicts)
        elif gtype == "remaining_open_tasks" and isinstance(exp, list):
            for item in exp:
                tid = item.get("taskId")
                if not tid:
                    continue
                try:
                    _, _, t_rec, _ = plan_svc.find("task", str(tid))
                    if item.get("revision") and t_rec["revision"] != item["revision"]:
                        conflicts.append({"code": "remaining_task_changed", "relPath": item.get("path"), "message": "Связанная открытая задача изменилась."})
                except (FileNotFoundError, ValueError, storage.ConflictError):
                    conflicts.append({"code": "remaining_task_missing", "relPath": item.get("path"), "message": "Связанная открытая задача не найдена."})
        elif gtype == "source_revision" and isinstance(exp, Mapping):
            src_rel = exp.get("path")
            if isinstance(src_rel, str):
                try:
                    src_path = storage.inside_vault(root, src_rel)
                    if src_path.is_symlink() or not src_path.is_file() or (exp.get("sha256") and _sha256(src_path.read_bytes()) != exp["sha256"]):
                        conflicts.append({"code": "source_changed", "relPath": src_rel, "message": "Файл-основание изменился или удалён."})
                except (ValueError, OSError):
                    conflicts.append({"code": "source_changed", "relPath": src_rel, "message": "Не удалось проверить файл-основание."})
        elif gtype == "cascade_inputs" and isinstance(exp, Mapping):
            _check_cascade_scope_guard(root, plan_svc, exp, affected_task_ids, remaining_task_ids, conflicts)


def _evaluate_undo(
    root: Path,
    op_id: str,
    *,
    personal: bool,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    policy = ops_visibility.VaultVisibilityPolicy(root)
    conn, binding, _ = _open_ro_db(root, state_home=state_home)
    if conn is None:
        raise FileNotFoundError(f"Операция не найдена: {op_id}")
    try:
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        binding_mismatch = meta.get("directory_binding") != binding
        raw_op = op_log.get_operation(root, op_id, state_home=state_home, allow_binding_mismatch=True)
        if raw_op is None:
            raise FileNotFoundError(f"Операция не найдена: {op_id}")

        effective_private = policy.is_operation_private(raw_op)
        owner_review_required = effective_private and not personal
        conflicts: list[dict[str, Any]] = []
        inverse_plan: list[dict[str, Any]] = []

        if storage.tx_journal(root).exists() or storage.tx_journal(root).is_symlink():
            conflicts.append({"code": "pending_journal", "message": "Есть незавершённая файловая транзакция (PENDING_JOURNAL)."})
        if binding_mismatch:
            conflicts.append({"code": "binding_mismatch", "message": "Привязка журнала не совпадает с каталогом хранилища. Выполните ops detach."})
        pending_count = int(conn.execute("SELECT COUNT(*) FROM operations WHERE status='PREPARED' OR (status='INCOMPLETE' AND resolution IS NULL)").fetchone()[0])
        if pending_count > 0:
            conflicts.append({"code": "recovery_required", "message": "Сначала выполните восстановление незавершённых операций (ops recover)."})
        if raw_op["status"] != "COMMITTED":
            conflicts.append({"code": "invalid_status", "message": f"Отменить можно только подтверждённую операцию COMMITTED (сейчас: {raw_op['status']})."})
        if raw_op["command"] not in ("close_with_cascade", "ops.undo"):
            conflicts.append({"code": "unsupported_command", "message": f"Отмена не поддерживается для команды {raw_op['command']}."})
        child_undo = _find_child_undo(conn, op_id)
        if child_undo is not None:
            conflicts.append({"code": "already_undone", "message": f"Операция уже отменена ({child_undo}). Для возврата отмените {child_undo}."})
        if owner_review_required:
            conflicts.append({"code": "owner_review_required", "message": "Операция относится к личной области. Просмотр и отмена доступны только в веб-панели владельца."})

        entries = raw_op.get("entries") or ()
        all_entry_paths = {str(e["relPath"]) for e in entries}
        for entry in entries:
            rel = str(entry["relPath"])
            b_sha, a_sha = entry.get("beforeSha"), entry.get("afterSha")
            try:
                _check_no_vault_symlink(root, rel)
                if entry.get("pairedPath"):
                    _check_no_vault_symlink(root, str(entry["pairedPath"]))
                b_bytes = op_log.read_blob_verified(conn, b_sha) if b_sha is not None else None
                if a_sha is not None:
                    op_log.read_blob_verified(conn, a_sha)
            except (op_log.OpLogError, OSError) as error:
                conflicts.append({"code": "integrity_error", "relPath": rel, "message": str(error)})
                continue

            if not _verify_exact_case(root, rel):
                conflicts.append({"code": "case_mismatch", "relPath": rel, "message": f"Несовпадение регистра пути на диске: {rel}"})
                continue

            disk_path = storage.inside_vault(root, rel)
            if a_sha is None:
                if os.path.lexists(disk_path):
                    conflicts.append({"code": "unexpected_file", "relPath": rel, "message": f"Файл {rel} появился после удаления."})
                    continue
                cur_bytes = None
            else:
                if not disk_path.is_file() or disk_path.is_symlink():
                    conflicts.append({"code": "missing_file", "relPath": rel, "message": f"Ожидаемый файл отсутствует: {rel}"})
                    continue
                cur_bytes = disk_path.read_bytes()
                if _sha256(cur_bytes) != a_sha:
                    conflicts.append({"code": "file_modified", "relPath": rel, "message": f"Файл {rel} был изменён после операции."})
                    continue

            if b_sha is None and a_sha is not None and rel.endswith(".md") and entry.get("recordId"):
                refs = [r for r in lifecycle_refs.find_references(root, str(entry["recordId"])) if r["path"] not in all_entry_paths]
                if refs:
                    conflicts.append({"code": "incoming_links_exist", "relPath": rel, "message": f"На {rel} появились новые входящие ссылки ({len(refs)})."})
                    continue

            inverse_plan.append({
                "relPath": rel,
                "recordKind": entry.get("recordKind"),
                "recordId": entry.get("recordId"),
                "pairedPath": entry.get("pairedPath"),
                "beforeBytes": cur_bytes,
                "afterBytes": b_bytes,
                "action": "create" if cur_bytes is None else ("delete" if b_bytes is None else "update"),
            })

        if not owner_review_required and raw_op["status"] == "COMMITTED":
            _verify_domain_guards(root, raw_op, conflicts)

        can_undo = len(conflicts) == 0 and len(inverse_plan) > 0
        rev_src = [
            binding, op_id, raw_op["command"], child_undo,
            [(i["relPath"], _sha256(i["beforeBytes"]) if i["beforeBytes"] is not None else None, _sha256(i["afterBytes"]) if i["afterBytes"] is not None else None) for i in inverse_plan],
            raw_op.get("guards") or [],
            [c["code"] for c in conflicts],
        ]
        preview_rev = _sha256(json.dumps(rev_src, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        return {
            "opId": op_id,
            "targetCommand": raw_op["command"],
            "targetKind": raw_op["targetKind"],
            "canUndo": can_undo,
            "previewRevision": preview_rev,
            "conflicts": ops_visibility.redact_conflicts(conflicts, private=effective_private, include_personal=personal),
            "entryCount": len(entries),
            "preservedOriginals": [],
            "ownerReviewRequired": owner_review_required,
            "private": effective_private,
            "redacted": effective_private and not personal,
            "_rawOp": raw_op,
            "_inversePlan": inverse_plan,
        }
    finally:
        conn.close()


def _undo_request_fingerprint(op_id: str, apply_revision: str) -> str:
    return _sha256(
        json.dumps({"command": "ops.undo", "opId": op_id, "applyRevision": apply_revision}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )


def _inverse_guards(raw_op: Mapping[str, Any], inverse_plan: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    guards: list[dict[str, Any]] = []
    for item in inverse_plan:
        after_bytes = item["afterBytes"]
        if after_bytes is None:
            guards.append({"guard_type": "file_absent", "target_kind": item["recordKind"], "target_id": item["recordId"], "rel_path": item["relPath"], "expected": {"absent": True}})
        else:
            guards.append({"guard_type": "file_sha256", "target_kind": item["recordKind"], "target_id": item["recordId"], "rel_path": item["relPath"], "expected": {"sha256": _sha256(after_bytes), "byteLen": len(after_bytes)}})
    for g in raw_op.get("guards") or ():
        if g.get("guardType") not in ("file_sha256", "file_absent"):
            guards.append({
                "guard_type": g["guardType"], "target_kind": g.get("targetKind"),
                "target_id": g.get("targetId"), "rel_path": g.get("relPath"), "expected": g["expected"],
            })
    return guards


def ops_list(
    root: Path | str,
    *,
    personal: bool = False,
    limit: int = 20,
    offset: int = 0,
    status: str | None = None,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """List operations from the local operation journal without creating a missing database."""
    if type(personal) is not bool:
        raise ValueError("Параметр personal должен быть логическим значением.")
    vault_root = Path(root).expanduser().resolve()
    policy = ops_visibility.VaultVisibilityPolicy(vault_root)
    with ops_recovery.translate_op_log_errors():
        listing = op_log.list_operations(
            vault_root, state_home=state_home, limit=limit, offset=offset, status=status,
            visibility_policy=policy, include_personal=personal, allow_binding_mismatch=True,
        )
    recovery = ops_recovery.ops_recover(vault_root, apply=False, personal=personal, state_home=state_home)
    return {
        **listing,
        "pendingJournal": recovery["pendingJournal"],
        "preparedCount": len(recovery["prepared"]),
        "unresolvedIncompleteCount": recovery["unresolvedIncompleteCount"],
        "foreignReceiptCount": len(recovery["foreignReceipts"]),
        "needsRecovery": recovery["needsRecovery"],
    }


def ops_show(
    root: Path | str,
    op_id: str,
    *,
    personal: bool = False,
    diff: bool = False,
    limit: int = 16384,
    offset: int = 0,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Show one operation's safe metadata, guards, undoability, and optional UTF-8 chunked diff."""
    if type(personal) is not bool or type(diff) is not bool:
        raise ValueError("Параметры personal и diff должны быть логическими значениями.")
    if type(limit) is not int or not (1 <= limit <= 65536) or type(offset) is not int or offset < 0:
        raise ValueError("Параметры limit (1..65536) и offset (>=0) должны быть целыми числами.")
    if not isinstance(op_id, str) or not op_id.strip():
        raise ValueError("Укажите корректный op_id.")
    vault_root = Path(root).expanduser().resolve()
    policy = ops_visibility.VaultVisibilityPolicy(vault_root)
    with ops_recovery.translate_op_log_errors():
        op = op_log.get_operation(
            vault_root, op_id, state_home=state_home, visibility_policy=policy,
            include_personal=personal, allow_binding_mismatch=True,
        )
        if op is None:
            raise FileNotFoundError(f"Операция не найдена: {op_id}")
        preview = _evaluate_undo(vault_root, op_id, personal=personal, state_home=state_home)
    result: dict[str, Any] = {
        "operation": op,
        "canUndo": preview["canUndo"],
        "previewRevision": preview["previewRevision"],
        "conflicts": preview["conflicts"],
        "ownerReviewRequired": preview["ownerReviewRequired"],
    }
    if diff:
        if op.get("private") and not personal:
            result["diff"] = {
                "suppressed": True, "reason": "Содержимое скрыто политикой приватности.",
                "text": "", "offset": offset, "nextOffset": offset, "limit": limit, "total": 0, "truncated": False,
            }
        else:
            with ops_recovery.translate_op_log_errors():
                conn, _, _ = _open_ro_db(vault_root, state_home=state_home)
                if conn is None:
                    raise FileNotFoundError(f"Операция не найдена: {op_id}")
                try:
                    raw_diff = _build_diff_bytes(conn, op.get("entries") or ())
                finally:
                    conn.close()
            result["diff"] = {"suppressed": False, **_utf8_chunk(raw_diff, offset=offset, limit=limit)}
    return result


def ops_undo(
    root: Path | str,
    op_id: str,
    *,
    apply_revision: str | None = None,
    request_id: str | None = None,
    personal: bool = False,
    interface: str = "python",
    actor: str = "manual",
    owner_confirmed: bool = False,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Preview (default) or apply a guarded inverse transaction for a COMMITTED operation."""
    if type(personal) is not bool or type(owner_confirmed) is not bool:
        raise ValueError("Параметры personal и owner_confirmed должны быть логическими значениями.")
    if not isinstance(op_id, str) or not op_id.strip():
        raise ValueError("Укажите корректный op_id.")
    if interface not in op_log.OP_INTERFACES or actor not in op_log.OP_ACTORS:
        raise ValueError("Некорректные значения interface или actor.")
    vault_root = Path(root).expanduser().resolve()

    if apply_revision is None:
        with ops_recovery.translate_op_log_errors():
            preview = _evaluate_undo(vault_root, op_id, personal=personal, state_home=state_home)
        return {k: v for k, v in preview.items() if not k.startswith("_")}

    if not isinstance(apply_revision, str) or not apply_revision.strip():
        raise ValueError("Укажите корректный apply_revision.")
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Для применения отмены требуется непустой request_id.")
    fp = _undo_request_fingerprint(op_id, apply_revision)

    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        ops_recovery.reconcile_before_write(vault_root, state_home=state_home)
        cached = op_log.check_request(vault_root, "ops.undo", request_id, fp, state_home=state_home)
        if cached is not None:
            if cached["outcome"] == "INCOMPLETE":
                raise ops_recovery.OpLogOutcomeUnknownError("Предыдущая попытка отмены завершилась в состоянии INCOMPLETE.")
            if cached["outcome"] == "ABORTED":
                raise op_log.OpLogConflictError("Предыдущая попытка отмены была прервана (ABORTED). Используйте новый request_id.")
            receipt = dict(cached["receipt"])
            receipt["replayed"] = True
            receipt["replayUntil"] = cached["replayUntil"]
            return receipt

        preview = _evaluate_undo(vault_root, op_id, personal=personal, state_home=state_home)
        if preview["ownerReviewRequired"]:
            raise ops_recovery.OpLogVisibilityError("Отмена операции с личными данными требует авторизованной панели владельца.")
        if not preview["canUndo"]:
            msg = preview["conflicts"][0]["message"] if preview["conflicts"] else "Отмена операции невозможна."
            raise op_log.OpLogConflictError(msg)
        if preview["previewRevision"] != apply_revision:
            raise op_log.OpLogConflictError("Состояние изменилось после предпросмотра отмены. Повторите предпросмотр.")

        raw_op, inverse_plan = preview["_rawOp"], preview["_inversePlan"]
        entries = [
            {"rel_path": it["relPath"], "record_kind": it["recordKind"], "record_id": it["recordId"],
             "action": it["action"], "before_bytes": it["beforeBytes"], "after_bytes": it["afterBytes"], "paired_path": it["pairedPath"]}
            for it in inverse_plan
        ]
        guards = _inverse_guards(raw_op, inverse_plan)
        summary = {"action": "ops.undo", "undoesOpId": op_id, "targetKind": raw_op["targetKind"], "entryCount": len(entries), "requestId": request_id, "requestFingerprint": fp}
        tx_ops = [
            (storage.inside_vault(vault_root, it["relPath"]), it["beforeBytes"], it["afterBytes"], storage.inside_vault(vault_root, it["pairedPath"]))
            if it["pairedPath"] is not None else
            (storage.inside_vault(vault_root, it["relPath"]), it["beforeBytes"], it["afterBytes"])
            for it in inverse_plan
        ]

        def _compact(oid: str, seq: int, _priv: bool) -> dict[str, Any]:
            return {"undone": True, "opId": oid, "seq": seq, "undoesOpId": op_id, "status": "COMMITTED", "requestId": request_id, "replayed": False, "entryCount": len(entries), "preservedOriginals": []}

        def _pending(oid: str, seq: int) -> dict[str, Any]:
            return {"undone": True, "status": "applied_pending_history", "appliedPendingHistory": True, "opId": oid, "seq": seq, "undoesOpId": op_id, "requestId": request_id, "replayed": False, "entryCount": len(entries), "preservedOriginals": [], "warning": "Отмена применена в хранилище, но журнал операций не подтвердил запись. Выполните ops recover --apply."}

        outcome, pending_history = ops_recovery.commit_journaled_tx(
            vault_root, command="ops.undo", interface=interface, actor=actor,
            owner_confirmed=owner_confirmed, target_kind=raw_op["targetKind"], target_id=raw_op["targetId"],
            summary=summary, entries=entries, guards=guards, tx_ops=tx_ops,
            request_id=request_id, request_fingerprint=fp,
            build_receipt=_compact, pending_history_payload=_pending,
            undoes_op_id=op_id, private=bool(raw_op.get("private")), state_home=state_home,
        )
        if pending_history:
            return outcome
        return {**_compact(outcome["opId"], outcome["seq"], False), "committedAt": outcome["committedAt"], "replayUntil": outcome["replayUntil"]}


def ops_detach(root: Path | str, *, apply: bool = False, state_home: Path | str | None = None) -> dict[str, Any]:
    """Preview or archive a mismatched local operations.sqlite3 after backup restore."""
    if type(apply) is not bool:
        raise ValueError("Параметр apply должен быть логическим значением.")
    vault_root = Path(root).expanduser().resolve()
    if apply and (storage.tx_journal(vault_root).exists() or storage.tx_journal(vault_root).is_symlink()):
        raise op_log.OpLogConflictError("Нельзя отсоединять журнал при наличии PENDING_JOURNAL.")
    with ops_recovery.translate_op_log_errors():
        return op_log.detach_database(vault_root, state_home=state_home, apply=apply)


def ops_gc(
    root: Path | str,
    *,
    apply_revision: str | None = None,
    keep_count: int = op_log.DEFAULT_KEEP_COUNT,
    keep_days: int = op_log.DEFAULT_KEEP_DAYS,
    max_operations: int = op_log.DEFAULT_MAX_OPERATIONS,
    max_bytes: int = op_log.DEFAULT_MAX_BYTES,
    vacuum: bool = False,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Plan or apply safe operation journal garbage collection."""
    vault_root = Path(root).expanduser().resolve()
    with ops_recovery.translate_op_log_errors():
        if apply_revision is None:
            return op_log.plan_gc(
                vault_root, state_home=state_home, keep_count=keep_count, keep_days=keep_days,
                max_operations=max_operations, max_bytes=max_bytes,
            )
        return op_log.apply_gc(
            vault_root, apply_revision=apply_revision, state_home=state_home, keep_count=keep_count,
            keep_days=keep_days, max_operations=max_operations, max_bytes=max_bytes, vacuum=vacuum,
        )
