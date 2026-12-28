"""Read, diff, safe undo, detach, and GC services for the operation journal (Stage 1A.2/1A.3)."""

from __future__ import annotations

from contextlib import suppress
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping, Sequence

from ..core import op_log, storage
from . import ops_recovery, ops_undo_drafts, ops_visibility
from .lifecycle import references as lifecycle_refs

SUPPORTED_UNDO_COMMANDS = frozenset({
    "close_with_cascade", "draft.commit", "ops.undo",
    "okr.create", "okr.delete", "okr.rename", "okr.move", "okr.order",
    "okr.weights", "okr.criterion_rename", "okr.criterion_delete",
    "plan.scope", "plan.activate", "plan.rename", "plan.delete",
    "plan.carryover", "gantt.outcome", "task.readiness", "plan.close",
})
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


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


def _is_original_entry(entry: Mapping[str, Any]) -> bool:
    rel = str(entry.get("relPath") or entry.get("rel_path") or "")
    return rel.startswith("Sources/Originals/") or entry.get("recordKind") == "inbox_original"


def _read_op_blob(
    conn: sqlite3.Connection, root: Path, target_kind: str, target_id: str,
    rel: str, sha: str, preserved_originals: Sequence[str],
) -> bytes:
    if target_kind == "inbox_batch" and rel.startswith(("Sources/Originals/", "Inbox/", "Archive/Inbox/")) and sha == target_id:
        return ops_undo_drafts.resolve_original_bytes(root, sha, preserved_originals)
    return op_log.read_blob_verified(conn, sha)


def _inbox_undo_tx_args(
    vault_root: Path, raw_op: Mapping[str, Any], inverse_plan: Sequence[Mapping[str, Any]], preserved_originals: Sequence[str],
) -> tuple[dict[Path, str] | None, str | None]:
    if raw_op.get("targetKind") != "inbox_batch":
        return None, None
    has_archive_create = any(it["relPath"].startswith("Archive/Inbox/") and it["action"] == "create" for it in inverse_plan)
    tx_reasons: dict[Path, str] = {}
    for it in inverse_plan:
        rel, act = str(it["relPath"]), str(it["action"])
        p = storage.inside_vault(vault_root, rel)
        if rel.startswith("Inbox/"):
            tx_reasons[p] = "undo_inbox_consume" if act == "create" else ("inbox_archive_move" if has_archive_create else "inbox_consume_original_verified")
        elif rel.startswith("Archive/Inbox/"):
            tx_reasons[p] = "undo_inbox_consume" if act == "delete" else "inbox_archive_move"
        elif rel.startswith("Sources/Arrivals/"):
            tx_reasons[p] = "undo_inbox_consume" if act == "delete" else "inbox_arrival"
        elif act == "delete" and rel.startswith(("Sources/Processed/", "Settings/State/receipts/", "Settings/State/history_links/")):
            tx_reasons[p] = "undo_inbox_consume"
    tid = str(raw_op.get("targetId") or "")
    orig_hash = Path(preserved_originals[0]).stem if preserved_originals else (tid if _HEX64_RE.fullmatch(tid) else None)
    return (tx_reasons or None), orig_hash


def _build_diff_bytes(
    conn: sqlite3.Connection, entries: Sequence[Mapping[str, Any]],
    *, root: Path | None = None, target_kind: str = "", target_id: str = "",
) -> bytes:
    chunks: list[str] = []
    for entry in entries:
        if _is_original_entry(entry):
            continue
        rel = str(entry["relPath"])
        b_raw: bytes | None = None
        a_raw: bytes | None = None
        with suppress(op_log.OpLogError, storage.ConflictError, OSError):
            if entry.get("beforeSha"):
                b_raw = _read_op_blob(conn, root or Path("."), target_kind, target_id, rel, str(entry["beforeSha"]), ()) if root else op_log.read_blob_verified(conn, entry["beforeSha"])
            if entry.get("afterSha"):
                a_raw = _read_op_blob(conn, root or Path("."), target_kind, target_id, rel, str(entry["afterSha"]), ()) if root else op_log.read_blob_verified(conn, entry["afterSha"])
        b_lines = b_raw.decode("utf-8", errors="replace").splitlines(keepends=True) if b_raw is not None else []
        a_lines = a_raw.decode("utf-8", errors="replace").splitlines(keepends=True) if a_raw is not None else []
        diff_lines = list(difflib.unified_diff(b_lines, a_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}"))
        if diff_lines:
            chunks.append("".join(diff_lines))
    return ("\n".join(chunks)).encode("utf-8")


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
        is_inbox_batch = raw_op.get("targetKind") == "inbox_batch"
        target_id = str(raw_op.get("targetId") or "")
        conflicts: list[dict[str, Any]] = []
        inverse_plan: list[dict[str, Any]] = []
        preserved_originals: list[str] = []
        original_preserved = False

        if storage.tx_journal(root).exists() or storage.tx_journal(root).is_symlink():
            conflicts.append({"code": "pending_journal", "message": "Есть незавершённая файловая транзакция (PENDING_JOURNAL)."})
        if binding_mismatch:
            conflicts.append({"code": "binding_mismatch", "message": "Привязка журнала не совпадает с каталогом хранилища. Выполните ops detach."})
        pending_count = int(conn.execute("SELECT COUNT(*) FROM operations WHERE status='PREPARED' OR (status='INCOMPLETE' AND resolution IS NULL)").fetchone()[0])
        if pending_count > 0:
            conflicts.append({"code": "recovery_required", "message": "Сначала выполните восстановление незавершённых операций (ops recover)."})
        if raw_op["status"] != "COMMITTED":
            conflicts.append({"code": "invalid_status", "message": f"Отменить можно только подтверждённую операцию COMMITTED (сейчас: {raw_op['status']})."})
        if raw_op["command"] not in SUPPORTED_UNDO_COMMANDS:
            conflicts.append({"code": "unsupported_command", "message": f"Отмена не поддерживается для команды {raw_op['command']}."})
        child_undo = _find_child_undo(conn, op_id)
        if child_undo is not None:
            conflicts.append({"code": "already_undone", "message": f"Операция уже отменена ({child_undo}). Для возврата отмените {child_undo}."})
        if owner_review_required:
            conflicts.append({"code": "owner_review_required", "message": "Операция относится к личной области. Просмотр и отмена доступны только в веб-панели владельца."})
        elif is_inbox_batch and raw_op["status"] == "COMMITTED":
            inbox_meta = ops_undo_drafts.verify_inbox_batch_undo_guards(root, raw_op, conflicts)
            preserved_originals = list(inbox_meta["preservedOriginals"])
            original_preserved = bool(inbox_meta["originalPreserved"])

        entries = raw_op.get("entries") or ()
        all_entry_paths = {str(e["relPath"]) for e in entries}
        renamed_or_moved_ids = {
            str(e["recordId"])
            for e in entries
            if e.get("recordId") and e.get("beforeSha") is not None and e.get("afterSha") is None
        }
        for entry in entries:
            if _is_original_entry(entry):
                continue
            rel = str(entry["relPath"])
            b_sha, a_sha = entry.get("beforeSha"), entry.get("afterSha")
            try:
                _check_no_vault_symlink(root, rel)
                if entry.get("pairedPath"):
                    _check_no_vault_symlink(root, str(entry["pairedPath"]))
                b_bytes = _read_op_blob(conn, root, str(raw_op["targetKind"]), target_id, rel, str(b_sha), preserved_originals) if b_sha is not None else None
                if a_sha is not None:
                    _read_op_blob(conn, root, str(raw_op["targetKind"]), target_id, rel, str(a_sha), preserved_originals)
            except (op_log.OpLogError, storage.ConflictError, OSError) as error:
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

            if not is_inbox_batch and b_sha is None and a_sha is not None and rel.endswith(".md") and entry.get("recordId"):
                rec_id = str(entry["recordId"])
                is_rename_or_archive = rec_id in renamed_or_moved_ids
                refs = [r for r in lifecycle_refs.find_references(root, rec_id) if r["path"] not in all_entry_paths]
                blocking_refs: list[dict[str, Any]] = []
                for ref in refs:
                    reasons = [part.strip() for part in str(ref.get("reason") or "").split(";") if part.strip()]
                    if is_rename_or_archive:
                        if any(r in ("markdown link", "wiki link", "report evidence", "source citation") for r in reasons):
                            blocking_refs.append(ref)
                    else:
                        ref_id = ref.get("id")
                        plan_state_rel = f"Settings/State/plans/{ref_id}.json" if ref.get("type") == "plan" and ref_id else None
                        if plan_state_rel and plan_state_rel in all_entry_paths and reasons and all(r.startswith("state ") for r in reasons):
                            continue
                        blocking_refs.append(ref)
                if blocking_refs:
                    conflicts.append({"code": "incoming_links_exist", "relPath": rel, "message": f"На {rel} появились новые входящие ссылки ({len(blocking_refs)})."})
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
            ops_undo_drafts.verify_domain_guards(root, raw_op, conflicts, state_home=state_home)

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
            "preservedOriginals": preserved_originals,
            "originalPreserved": original_preserved,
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
                    raw_diff = _build_diff_bytes(
                        conn, op.get("entries") or (), root=vault_root,
                        target_kind=str(op.get("targetKind") or ""), target_id=str(op.get("targetId") or ""),
                    )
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
        preserved_originals = list(preview.get("preservedOriginals") or ())
        original_preserved = bool(preview.get("originalPreserved"))
        is_inbox_batch = raw_op.get("targetKind") == "inbox_batch"
        target_id = str(raw_op.get("targetId") or "")
        entries = [
            {
                "rel_path": it["relPath"], "record_kind": it["recordKind"], "record_id": it["recordId"],
                "action": it["action"], "before_bytes": it["beforeBytes"], "after_bytes": it["afterBytes"],
                "paired_path": it["pairedPath"],
                **({"skip_blob": True} if (is_inbox_batch and it["relPath"].startswith(("Inbox/", "Archive/Inbox/")) and (
                    (it["beforeBytes"] is not None and _sha256(it["beforeBytes"]) == target_id)
                    or (it["afterBytes"] is not None and _sha256(it["afterBytes"]) == target_id)
                )) else {}),
            }
            for it in inverse_plan
        ]
        guards = _inverse_guards(raw_op, inverse_plan)
        summary = {"action": "ops.undo", "undoesOpId": op_id, "targetKind": raw_op["targetKind"], "entryCount": len(entries), "requestId": request_id, "requestFingerprint": fp}
        inverse_paths = {it["relPath"] for it in inverse_plan}
        tx_ops = [
            (storage.inside_vault(vault_root, it["relPath"]), it["beforeBytes"], it["afterBytes"], storage.inside_vault(vault_root, it["pairedPath"]))
            if (
                it["pairedPath"] is not None
                and it["relPath"].startswith("Settings/State/")
                and not it["pairedPath"].startswith("Settings/State/")
                and it["pairedPath"] in inverse_paths
            ) else
            (storage.inside_vault(vault_root, it["relPath"]), it["beforeBytes"], it["afterBytes"])
            for it in inverse_plan
        ]
        tx_reasons, tx_original_hash = _inbox_undo_tx_args(vault_root, raw_op, inverse_plan, preserved_originals)

        def _compact(oid: str, seq: int, _priv: bool) -> dict[str, Any]:
            return {
                "undone": True, "opId": oid, "seq": seq, "undoesOpId": op_id, "status": "COMMITTED",
                "requestId": request_id, "replayed": False, "entryCount": len(entries),
                "preservedOriginals": preserved_originals, "originalPreserved": original_preserved,
            }

        def _pending(oid: str, seq: int) -> dict[str, Any]:
            return {
                "undone": True, "status": "applied_pending_history", "appliedPendingHistory": True,
                "opId": oid, "seq": seq, "undoesOpId": op_id, "requestId": request_id, "replayed": False,
                "entryCount": len(entries), "preservedOriginals": preserved_originals, "originalPreserved": original_preserved,
                "warning": "Отмена применена в хранилище, но журнал операций не подтвердил запись. Выполните ops recover --apply.",
            }

        outcome, pending_history = ops_recovery.commit_journaled_tx(
            vault_root, command="ops.undo", interface=interface, actor=actor,
            owner_confirmed=owner_confirmed, target_kind=raw_op["targetKind"], target_id=raw_op["targetId"],
            summary=summary, entries=entries, guards=guards, tx_ops=tx_ops,
            request_id=request_id, request_fingerprint=fp,
            build_receipt=_compact, pending_history_payload=_pending,
            undoes_op_id=op_id, private=bool(raw_op.get("private")),
            tx_original_hash=tx_original_hash, tx_reasons=tx_reasons, state_home=state_home,
        )
        if pending_history:
            return outcome
        res = {**_compact(outcome["opId"], outcome["seq"], False), "committedAt": outcome["committedAt"], "replayUntil": outcome["replayUntil"]}
        if raw_op["targetKind"] in ("weekly_review", "inbox_batch"):
            search_warn = ops_undo_drafts.refresh_search_after_undo(vault_root)
            if search_warn:
                res["searchWarning"] = search_warn
        return res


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
