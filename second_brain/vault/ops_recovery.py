"""Recovery, reconciliation, and read-only audit for the local operation journal (Stage 1A.2)."""

from __future__ import annotations

from contextlib import contextmanager, suppress
import errno
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
from typing import Any, Callable, Collection, Iterator, Mapping, Sequence

from ..core import op_log, state_store, storage
from . import ops_visibility


class OpLogStorageUnavailableError(op_log.OpLogError):
    """Local op_log storage is unavailable before vault mutation (HTTP 503)."""


class OpLogOutcomeUnknownError(op_log.OpLogConflictError):
    """Vault mutation outcome cannot be proven safe without manual inspection (HTTP 409)."""


class OpLogVisibilityError(op_log.OpLogError, PermissionError):
    """Operation details or execution require authorized OwnerSession personal access (HTTP 403)."""


@contextmanager
def translate_op_log_errors() -> Iterator[None]:
    """Translate low-level op_log exceptions into vault/HTTP contract exceptions."""
    try:
        yield
    except op_log.OpLogBindingError as error:
        raise storage.ConflictError(str(error)) from error
    except (op_log.OpLogCorruptError, op_log.OpLogIntegrityError, op_log.OpLogPathError) as error:
        raise OpLogStorageUnavailableError(str(error)) from error


def sync_dir_path(path: Path) -> None:
    """Fsync parent directory where supported after receipt unlink."""
    if os.name == "nt":
        return
    try:
        fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise


def unlink_verified_receipt(receipt_file: Path, expected_nonce: str) -> bool:
    """Unlink only our own verified receipt file (never symlinks or foreign receipts)."""
    if os.path.islink(receipt_file):
        raise op_log.OpLogIntegrityError("Метка операции является символической ссылкой.")
    if not os.path.lexists(receipt_file):
        return False
    info = os.lstat(receipt_file)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise op_log.OpLogIntegrityError("Некорректный тип файла метки операции.")
    raw = receipt_file.read_bytes()
    op_log.parse_receipt_bytes(raw, expected_nonce=expected_nonce)
    receipt_file.unlink()
    sync_dir_path(receipt_file)
    return True


def _scan_op_receipts(root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rel_dir = state_store.OP_RECEIPTS_REL_DIR
    receipt_dir = root / rel_dir
    if not os.path.lexists(receipt_dir):
        return [], []
    if os.path.islink(receipt_dir) or not receipt_dir.is_dir():
        return [], [{"relPath": rel_dir, "error": "Каталог меток операций повреждён или является ссылкой."}]
    receipts_found: list[dict[str, Any]] = []
    unreadable: list[dict[str, Any]] = []
    try:
        with os.scandir(receipt_dir) as stream:
            dir_entries = sorted(stream, key=lambda item: item.name)
    except OSError:
        return [], [{"relPath": rel_dir, "error": "Не удалось прочитать каталог меток операций."}]
    for entry in dir_entries:
        if entry.name == ".DS_Store" and not entry.is_symlink():
            continue
        ep = Path(entry.path)
        rel_path = f"{rel_dir}/{entry.name}"
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
            unreadable.append({"relPath": rel_path, "error": "Некорректная запись или ссылка в каталоге меток."})
            continue
        if not entry.name.endswith(".json"):
            receipts_found.append({"relPath": rel_path, "path": ep, "nonce": None, "valid": False, "error": "Неожиданное расширение метки."})
            continue
        stem = entry.name[:-5]
        try:
            op_log.validate_nonce(stem)
        except op_log.OpLogIntegrityError:
            receipts_found.append({"relPath": rel_path, "path": ep, "nonce": None, "valid": False, "error": "Некорректное имя метки операции."})
            continue
        try:
            raw = ep.read_bytes()
            nonce = op_log.parse_receipt_bytes(raw, expected_nonce=stem)
            receipts_found.append({"relPath": rel_path, "path": ep, "nonce": nonce, "valid": True, "error": None})
        except OSError:
            unreadable.append({"relPath": rel_path, "error": "Не удалось прочитать файл метки операции."})
        except op_log.OpLogIntegrityError as error:
            receipts_found.append({"relPath": rel_path, "path": ep, "nonce": stem, "valid": False, "error": str(error)})
    return receipts_found, unreadable


def _load_op_rows(conn: sqlite3.Connection, rows: Sequence[Sequence[Any]]) -> list[dict[str, Any]]:
    loaded: list[dict[str, Any]] = []
    for r in rows:
        op_id = str(r[0])
        entries = [
            {
                "seq": int(er[0]), "relPath": str(er[1]), "recordKind": er[2], "recordId": er[3],
                "action": str(er[4]), "beforeSha": er[5], "afterSha": er[6],
                "pairedPath": er[7], "private": bool(er[8]),
            }
            for er in conn.execute(
                "SELECT seq,rel_path,record_kind,record_id,action,before_sha,after_sha,paired_path,private "
                "FROM entries WHERE op_id=? ORDER BY seq ASC",
                (op_id,),
            ).fetchall()
        ]
        guards = [
            {
                "guardType": str(gr[0]), "targetKind": gr[1], "targetId": gr[2],
                "relPath": gr[3], "expected": json.loads(str(gr[4])),
            }
            for gr in conn.execute(
                "SELECT guard_type,target_kind,target_id,rel_path,expected_json "
                "FROM guards WHERE op_id=? ORDER BY guard_id ASC",
                (op_id,),
            ).fetchall()
        ]
        loaded.append({
            "opId": op_id, "seq": int(r[1]), "schemaVersion": int(r[2]), "binding": str(r[3]),
            "status": str(r[4]), "nonce": str(r[5]), "command": str(r[6]), "interface": str(r[7]),
            "actor": str(r[8]), "ownerConfirmed": bool(r[9]), "targetKind": str(r[10]),
            "targetId": str(r[11]), "summary": json.loads(str(r[12])), "private": bool(r[13]),
            "draftId": r[14], "generation": r[15], "undoesOpId": r[16], "resolution": r[17],
            "resolutionIncidentId": r[18],
            "resolutionNote": json.loads(str(r[19])) if r[19] is not None else None,
            "createdAt": str(r[20]), "committedAt": r[21],
            "entries": entries, "guards": guards,
        })
    return loaded


def _read_db_snapshot(root: Path, *, state_home: Path | str | None = None) -> dict[str, Any]:
    try:
        binding, _, _ = op_log.compute_directory_binding(root)
        db_path = op_log.resolve_op_log_db_path(root, state_home=state_home)
    except op_log.OpLogError as error:
        return {"exists": False, "binding": None, "bindingMismatch": False, "dbError": str(error), "ops": [], "committedByNonce": {}}
    if not os.path.lexists(db_path):
        return {"exists": False, "binding": binding, "bindingMismatch": False, "dbError": None, "ops": [], "committedByNonce": {}}
    cols = (
        "op_id,seq,schema_version,binding,status,nonce,command,interface,actor,"
        "owner_confirmed,target_kind,target_id,summary_json,private,draft_id,"
        "generation,undoes_op_id,resolution,resolution_incident_id,resolution_note_json,created_at,committed_at"
    )
    try:
        conn = op_log.connect_op_log(db_path, readonly=True, expected_binding=binding, allow_binding_mismatch=True)
    except (op_log.OpLogError, sqlite3.Error, OSError) as error:
        return {"exists": True, "binding": binding, "bindingMismatch": False, "dbError": str(error), "ops": [], "committedByNonce": {}}
    try:
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        mismatch = meta.get("directory_binding") != binding
        pending_rows = conn.execute(
            f"SELECT {cols} FROM operations WHERE status IN ('PREPARED','INCOMPLETE') ORDER BY seq ASC"
        ).fetchall()
        committed_rows = conn.execute(
            f"SELECT {cols} FROM operations WHERE status = 'COMMITTED' ORDER BY seq ASC"
        ).fetchall()
        pending_ops = _load_op_rows(conn, pending_rows)
        committed_by_nonce = {str(r[5]): op for r, op in zip(committed_rows, _load_op_rows(conn, committed_rows))}
        return {
            "exists": True, "binding": binding, "bindingMismatch": mismatch, "dbError": None,
            "ops": pending_ops, "committedByNonce": committed_by_nonce,
        }
    except (sqlite3.Error, ValueError, TypeError) as error:
        return {"exists": True, "binding": binding, "bindingMismatch": False, "dbError": str(error), "ops": [], "committedByNonce": {}}
    finally:
        conn.close()


def _inspect_recovery_state(root: Path, *, state_home: Path | str | None = None) -> dict[str, Any]:
    journal = storage.tx_journal(root)
    pending_journal = journal.exists() or journal.is_symlink()
    receipts_found, unreadable_receipts = _scan_op_receipts(root)
    db = _read_db_snapshot(root, state_home=state_home)
    receipt_by_nonce = {r["nonce"]: r for r in receipts_found if r.get("nonce")}
    prepared_ops = [op for op in db["ops"] if op["status"] == "PREPARED"]
    incomplete_ops = [op for op in db["ops"] if op["status"] == "INCOMPLETE"]
    unresolved_incomplete = [op for op in incomplete_ops if op.get("resolution") is None]
    leftover_committed: list[tuple[dict[str, Any], dict[str, Any]]] = []
    known_nonces: set[str] = set()
    if not db["bindingMismatch"] and not db["dbError"]:
        known_nonces = {op["nonce"] for op in db["ops"]} | set(db["committedByNonce"].keys())
        for r in receipts_found:
            nonce = r.get("nonce")
            if r["valid"] and nonce in db["committedByNonce"]:
                leftover_committed.append((db["committedByNonce"][nonce], r))
    foreign_receipts = [
        r for r in receipts_found
        if db["bindingMismatch"] or db["dbError"] or not db["exists"] or not r["valid"] or r["nonce"] not in known_nonces
    ]
    prepared_actions: list[tuple[dict[str, Any], str, dict[str, Any] | None]] = []
    for op in prepared_ops:
        rec = receipt_by_nonce.get(op["nonce"])
        if pending_journal:
            act = "pending_journal"
        elif db["bindingMismatch"] or db["dbError"]:
            act = "blocked_binding_mismatch"
        elif rec is not None and rec["valid"]:
            act = "finalize_committed"
        else:
            act = "mark_incomplete"
        prepared_actions.append((op, act, rec))
    rev_payload = [
        db["binding"], pending_journal, db["bindingMismatch"], db["dbError"],
        [(op["opId"], op["status"], op.get("resolution")) for op in db["ops"]],
        [r["relPath"] for r in receipts_found],
        [u["relPath"] for u in unreadable_receipts],
    ]
    preview_rev = hashlib.sha256(
        json.dumps(rev_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "pendingJournal": pending_journal, "db": db, "receipts": receipts_found,
        "unreadableReceipts": unreadable_receipts, "preparedActions": prepared_actions,
        "incompleteOps": incomplete_ops, "unresolvedIncomplete": unresolved_incomplete,
        "leftoverCommitted": leftover_committed, "foreignReceipts": foreign_receipts,
        "previewRevision": preview_rev,
    }


def _apply_pending_journal_recovery(vault_root: Path) -> str | None:
    journal = storage.tx_journal(vault_root)
    if not (journal.exists() or journal.is_symlink()):
        return None
    try:
        with storage.write_lock(vault_root):
            pass
    except storage.ConflictError as error:
        return str(error)
    return None


def _apply_prepared_and_leftover(
    vault_root: Path,
    state: dict[str, Any],
    *,
    state_home: Path | str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    actions_taken: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if state["pendingJournal"] or state["db"]["bindingMismatch"] or state["db"]["dbError"]:
        return actions_taken, warnings
    with storage.write_lock(vault_root):
        for op, act, rec in state["preparedActions"]:
            if act == "finalize_committed" and rec is not None:
                summary = op.get("summary") or {}
                req_id = summary.get("requestId") if isinstance(summary, Mapping) else None
                req_fp = summary.get("requestFingerprint") if isinstance(summary, Mapping) else None
                op_log.commit_operation(
                    vault_root, op["opId"], scope=op["command"],
                    request_id=req_id if isinstance(req_id, str) and req_id else None,
                    request_fingerprint=req_fp if isinstance(req_fp, str) else None,
                    receipt={"opId": op["opId"], "status": "COMMITTED", "recovered": True},
                    state_home=state_home,
                )
                try:
                    unlink_verified_receipt(rec["path"], op["nonce"])
                except (OSError, op_log.OpLogIntegrityError) as error:
                    warnings.append({"code": "receipt_cleanup_failed", "message": str(error)})
                actions_taken.append({"opId": op["opId"], "action": "finalized_committed"})
            elif act == "mark_incomplete":
                reason = "corrupt_receipt" if rec is not None and not rec["valid"] else "missing_receipt"
                op_log.mark_incomplete(
                    vault_root, op["opId"],
                    note={"reason": reason, "recoveredAt": True},
                    state_home=state_home,
                )
                actions_taken.append({"opId": op["opId"], "action": "marked_incomplete", "reason": reason})
        for op, rec in state["leftoverCommitted"]:
            try:
                if unlink_verified_receipt(rec["path"], op["nonce"]):
                    actions_taken.append({"opId": op["opId"], "action": "cleaned_leftover_receipt"})
            except (OSError, op_log.OpLogIntegrityError) as error:
                warnings.append({"code": "receipt_cleanup_failed", "message": str(error)})
    return actions_taken, warnings


def _resolve_keep_current_target(
    state: dict[str, Any],
    *,
    incident_id: str,
    op_id: str | None,
) -> dict[str, Any]:
    unresolved = state["unresolvedIncomplete"]
    if op_id is not None:
        matches = [op for op in unresolved if op["opId"] == op_id]
    else:
        matches = [op for op in unresolved if op["opId"] == incident_id]
        if not matches and len(unresolved) == 1:
            matches = list(unresolved)
    if not matches:
        raise op_log.OpLogConflictError("Подходящая незавершённая операция (INCOMPLETE) не найдена.")
    if len(matches) > 1:
        raise op_log.OpLogConflictError("Найдено несколько операций INCOMPLETE. Укажите op_id.")
    return dict(matches[0])


def _format_recovery_response(
    vault_root: Path,
    state: dict[str, Any],
    *,
    personal: bool,
    applied: bool,
    actions_taken: Sequence[Mapping[str, Any]],
    warnings: Sequence[Mapping[str, Any]],
    resolved_info: Mapping[str, Any] | None = None,
    conflict_error: str | None = None,
) -> dict[str, Any]:
    policy = ops_visibility.VaultVisibilityPolicy(vault_root)
    prepared_out = [
        {
            "operation": policy.redact_operation(op, include_personal=personal),
            "plannedAction": act,
            "receipt": {"relPath": rec["relPath"], "valid": rec["valid"]} if rec else None,
        }
        for op, act, rec in state["preparedActions"]
    ]
    incomplete_out = [
        policy.redact_operation(op, include_personal=personal)
        for op in state["incompleteOps"]
    ]
    leftover_out = [
        {"opId": op["opId"], "relPath": rec["relPath"]}
        for op, rec in state["leftoverCommitted"]
    ]
    foreign_out = [
        {"relPath": rec["relPath"], "valid": rec["valid"], "error": rec.get("error")}
        for rec in state["foreignReceipts"]
    ]
    needs_recovery = bool(
        state["pendingJournal"]
        or state["preparedActions"]
        or state["unresolvedIncomplete"]
        or state["leftoverCommitted"]
        or state["db"]["bindingMismatch"]
        or state["db"]["dbError"]
        or state["unreadableReceipts"]
    )
    return {
        "applied": applied,
        "needsRecovery": needs_recovery,
        "pendingJournal": state["pendingJournal"],
        "bindingMismatch": state["db"]["bindingMismatch"],
        "dbError": state["db"]["dbError"],
        "previewRevision": state["previewRevision"],
        "prepared": prepared_out,
        "incomplete": incomplete_out,
        "unresolvedIncompleteCount": len(state["unresolvedIncomplete"]),
        "leftoverReceipts": leftover_out,
        "foreignReceipts": foreign_out,
        "unreadableReceipts": state["unreadableReceipts"],
        "actionsTaken": [dict(a) for a in actions_taken],
        "warnings": [dict(w) for w in warnings],
        **({"resolved": dict(resolved_info)} if resolved_info is not None else {}),
        **({"conflictError": conflict_error} if conflict_error is not None else {}),
    }


def ops_recover(
    root: Path | str,
    *,
    apply: bool = False,
    resolution: str | None = None,
    incident_id: str | None = None,
    preview_revision: str | None = None,
    op_id: str | None = None,
    personal: bool = False,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Inspect or apply safe recovery for PENDING_JOURNAL, PREPARED/INCOMPLETE ops, and receipts."""
    if type(apply) is not bool or type(personal) is not bool:
        raise ValueError("Параметры apply и personal должны быть логическими значениями.")
    if resolution is not None:
        if resolution != "keep_current":
            raise ValueError("Для ручного разрешения поддерживается только resolution='keep_current'.")
        if not isinstance(incident_id, str) or not incident_id.strip():
            raise ValueError("Для keep_current укажите непустой incident_id.")
        if not isinstance(preview_revision, str) or not preview_revision.strip():
            raise ValueError("Для keep_current укажите preview_revision.")

    vault_root = Path(root).expanduser().resolve()
    actions_taken: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    conflict_error: str | None = None
    resolved_info: dict[str, Any] | None = None

    if resolution == "keep_current":
        assert isinstance(incident_id, str)
        clean_incident = incident_id.strip()
        with storage.write_lock(vault_root), translate_op_log_errors():
            state = _inspect_recovery_state(vault_root, state_home=state_home)
            if state["pendingJournal"]:
                raise op_log.OpLogConflictError("Сначала завершите восстановление незавершённого журнала файлов.")
            if state["db"]["dbError"]:
                raise OpLogStorageUnavailableError(state["db"]["dbError"])
            if state["db"]["bindingMismatch"]:
                raise storage.ConflictError("Привязка журнала не совпадает с каталогом хранилища.")
            if state["previewRevision"] != preview_revision:
                raise op_log.OpLogConflictError("Состояние восстановления изменилось. Повторите предпросмотр.")
            target_op = _resolve_keep_current_target(state, incident_id=clean_incident, op_id=op_id)
            resolved_info = op_log.resolve_incomplete(
                vault_root, target_op["opId"], resolution="keep_current",
                incident_id=clean_incident, note={"manualVerification": True},
                state_home=state_home,
            )
            actions_taken.append({"opId": target_op["opId"], "action": "resolved_keep_current"})
        post = _inspect_recovery_state(vault_root, state_home=state_home)
        return _format_recovery_response(
            vault_root, post, personal=personal, applied=True,
            actions_taken=actions_taken, warnings=warnings, resolved_info=resolved_info,
        )

    if apply:
        conflict_error = _apply_pending_journal_recovery(vault_root)
        if conflict_error is not None:
            warnings.append({"code": "pending_journal_conflict", "message": conflict_error})
        else:
            state = _inspect_recovery_state(vault_root, state_home=state_home)
            taken, step_warnings = _apply_prepared_and_leftover(vault_root, state, state_home=state_home)
            actions_taken.extend(taken)
            warnings.extend(step_warnings)

    final_state = _inspect_recovery_state(vault_root, state_home=state_home)
    return _format_recovery_response(
        vault_root, final_state, personal=personal, applied=apply,
        actions_taken=actions_taken, warnings=warnings, conflict_error=conflict_error,
    )


def _op_paths_and_targets(op: Mapping[str, Any]) -> tuple[set[str], set[str]]:
    paths: set[str] = set()
    targets: set[str] = set()
    if op.get("targetId"):
        targets.add(str(op["targetId"]))
    for entry in op.get("entries") or ():
        if entry.get("relPath"):
            paths.add(str(entry["relPath"]))
        if entry.get("pairedPath"):
            paths.add(str(entry["pairedPath"]))
        if entry.get("recordId"):
            targets.add(str(entry["recordId"]))
    for guard in op.get("guards") or ():
        if guard.get("relPath"):
            paths.add(str(guard["relPath"]))
        if guard.get("targetId"):
            targets.add(str(guard["targetId"]))
    return paths, targets


def reconcile_before_write(
    root: Path,
    *,
    candidate_paths: Collection[str] = (),
    candidate_target_ids: Collection[str] = (),
    state_home: Path | str | None = None,
) -> None:
    """Reconcile PREPARED/leftover receipts and block overlapping unresolved INCOMPLETE ops under write_lock."""
    try:
        op_log.resolve_op_log_db_path(root, state_home=state_home)
    except op_log.OpLogPathError as error:
        raise OpLogStorageUnavailableError(str(error)) from error
    state = _inspect_recovery_state(root, state_home=state_home)
    if state["pendingJournal"]:
        raise OpLogOutcomeUnknownError("Обнаружен незавершённый журнал записи. Выполните восстановление.")
    if state["db"]["dbError"]:
        raise OpLogStorageUnavailableError(f"Локальный журнал операций недоступен или повреждён: {state['db']['dbError']}")
    if state["db"]["bindingMismatch"]:
        raise storage.ConflictError("Привязка локального журнала операций не совпадает с каталогом. Выполните ops detach.")
    if state["preparedActions"] or state["leftoverCommitted"]:
        _apply_prepared_and_leftover(root, state, state_home=state_home)
        state = _inspect_recovery_state(root, state_home=state_home)
    if state["preparedActions"]:
        raise OpLogOutcomeUnknownError("В локальном журнале остались несогласованные намерения (PREPARED).")
    cand_paths = set(candidate_paths)
    cand_targets = set(candidate_target_ids)
    for op in state["unresolvedIncomplete"]:
        op_paths, op_targets = _op_paths_and_targets(op)
        if not op_paths and not op_targets:
            raise OpLogOutcomeUnknownError("Есть незавершённая операция (INCOMPLETE) с неопределённой областью. Выполните ops recover.")
        if (cand_paths and op_paths.intersection(cand_paths)) or (cand_targets and op_targets.intersection(cand_targets)) or (not cand_paths and not cand_targets):
            raise OpLogOutcomeUnknownError("Есть незавершённая операция (INCOMPLETE), затрагивающая эти данные. Выполните ops recover.")


def check_incomplete_overlap(
    root: Path,
    *,
    candidate_paths: Collection[str],
    candidate_target_ids: Collection[str],
    state_home: Path | str | None = None,
) -> None:
    """Verify no unresolved INCOMPLETE operation overlaps the planned changes or guards."""
    state = _inspect_recovery_state(root, state_home=state_home)
    cand_paths = set(candidate_paths)
    cand_targets = set(candidate_target_ids)
    for op in state["unresolvedIncomplete"]:
        op_paths, op_targets = _op_paths_and_targets(op)
        if (not op_paths and not op_targets) or op_paths.intersection(cand_paths) or op_targets.intersection(cand_targets):
            raise OpLogOutcomeUnknownError("Есть незавершённая операция (INCOMPLETE), пересекающаяся с этим изменением. Выполните ops recover.")


def is_cleanly_aborted(root: Path, tx_ops: Sequence[tuple[Any, ...]], receipt_file: Path) -> bool:
    """Return True only when no tx_journal, no receipt, and all files still match their before bytes."""
    if storage.tx_journal(root).exists() or storage.tx_journal(root).is_symlink():
        return False
    if os.path.lexists(receipt_file):
        return False
    for item in tx_ops:
        path, before = item[0], item[1]
        if before is None:
            if os.path.lexists(path):
                return False
        else:
            if os.path.islink(path) or not path.is_file() or path.read_bytes() != before:
                return False
    return True


def commit_journaled_tx(
    vault_root: Path,
    *,
    command: str,
    interface: str,
    actor: str,
    owner_confirmed: bool,
    target_kind: str,
    target_id: str,
    summary: Mapping[str, Any],
    entries: Sequence[Mapping[str, Any]],
    guards: Sequence[Mapping[str, Any]],
    tx_ops: Sequence[tuple[Any, ...]],
    request_id: str | None,
    request_fingerprint: str,
    build_receipt: Callable[[str, int, bool], dict[str, Any]],
    pending_history_payload: Callable[[str, int], dict[str, Any]],
    undoes_op_id: str | None = None,
    draft_id: str | None = None,
    generation: int | None = None,
    draft_commit: Mapping[str, Any] | None = None,
    private: bool = False,
    tx_reason: str | None = None,
    tx_original_hash: str | None = None,
    tx_reasons: Mapping[Path, str] | None = None,
    state_home: Path | str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Execute Steps 4-7 of the receipt commit protocol under caller's write_lock."""
    nonce = op_log.generate_nonce()
    receipt_p = op_log.receipt_path(vault_root, nonce)
    receipt_b = op_log.receipt_bytes(nonce)
    if os.path.lexists(receipt_p):
        raise op_log.OpLogConflictError("Временная метка операции уже существует.")
    policy = ops_visibility.VaultVisibilityPolicy(vault_root)
    try:
        prep = op_log.prepare_operation(
            vault_root, command=command, interface=interface, actor=actor,
            owner_confirmed=owner_confirmed, target_kind=target_kind, target_id=target_id,
            summary=summary, entries=entries, guards=guards, nonce=nonce,
            undoes_op_id=undoes_op_id, draft_id=draft_id, generation=generation,
            draft_commit=draft_commit, private=private, visibility_policy=policy, state_home=state_home,
        )
    except (op_log.OpLogPathError, op_log.OpLogCorruptError, op_log.OpLogBindingError, sqlite3.Error, OSError) as error:
        raise OpLogStorageUnavailableError(f"Локальный журнал операций недоступен до изменения файлов: {error}") from error
    op_id, seq = prep["opId"], prep["seq"]
    try:
        tx_kwargs: dict[str, Any] = {}
        if tx_reason is not None:
            tx_kwargs["reason"] = tx_reason
        if tx_original_hash is not None:
            tx_kwargs["original_hash"] = tx_original_hash
        if tx_reasons is not None:
            tx_kwargs["reasons"] = tx_reasons
        storage.publish_transaction(vault_root, [*tx_ops, (receipt_p, None, receipt_b)], **tx_kwargs)
    except BaseException:
        if is_cleanly_aborted(vault_root, tx_ops, receipt_p):
            with suppress(Exception):
                op_log.abort_operation(vault_root, op_id, scope=command, request_id=request_id, request_fingerprint=request_fingerprint, note={"reason": "publish_rolled_back"}, state_home=state_home)
            raise
        with suppress(Exception):
            op_log.mark_incomplete(vault_root, op_id, scope=command, request_id=request_id, request_fingerprint=request_fingerprint, note={"reason": "publish_outcome_unknown"}, state_home=state_home)
        raise OpLogOutcomeUnknownError("Публикация операции прервалась с неопределённым исходом. Не повторяйте команду; выполните ops recover.")
    try:
        if storage.tx_journal(vault_root).exists() or storage.tx_journal(vault_root).is_symlink():
            raise op_log.OpLogIntegrityError("Незавершённый журнал транзакции остался после публикации.")
        if os.path.islink(receipt_p) or not receipt_p.is_file():
            raise op_log.OpLogIntegrityError("Отсутствует метка подтверждённой публикации.")
        op_log.parse_receipt_bytes(receipt_p.read_bytes(), expected_nonce=nonce)
        compact = build_receipt(op_id, seq, prep["private"])
        committed = op_log.commit_operation(
            vault_root, op_id, scope=command, request_id=request_id, request_fingerprint=request_fingerprint,
            receipt=compact, replay_days=op_log.DEFAULT_REPLAY_DAYS, state_home=state_home,
        )
    except (op_log.OpLogError, sqlite3.Error, OSError):
        return pending_history_payload(op_id, seq), True
    cleanup_warning: str | None = None
    try:
        unlink_verified_receipt(receipt_p, nonce)
    except (OSError, op_log.OpLogIntegrityError) as error:
        cleanup_warning = f"Не удалось удалить временную метку операции: {error}"
    return {"opId": op_id, "seq": seq, "committedAt": committed["committedAt"], "replayUntil": committed["replayUntil"], "entryCount": prep["entryCount"], "cleanupWarning": cleanup_warning}, False


def audit_ops_state(root: Path, report: Any, *, state_home: Path | str | None = None) -> None:
    """Read-only vault_check audit for unresolved PREPARED/INCOMPLETE ops and foreign op_receipts."""
    state = _inspect_recovery_state(root, state_home=state_home)
    receipts_anchor = root / state_store.OP_RECEIPTS_REL_DIR
    db = state["db"]
    if db["dbError"]:
        report.emit("error", "op_log.corrupt", receipts_anchor, 0, "Локальный журнал операций повреждён или недоступен.", group="op_log:corrupt")
    elif db["bindingMismatch"]:
        report.emit("error", "op_log.binding_mismatch", receipts_anchor, 0, "Привязка локального журнала операций не совпадает с каталогом хранилища. Выполните ops detach.", group="op_log:binding")
    for op, _, _ in state["preparedActions"]:
        report.emit("error", "op_log.prepared", receipts_anchor, 0, "В локальном журнале осталось несогласованное намерение (PREPARED). Выполните ops recover.", group=f"op_log:prepared:{op['opId']}")
    for op in state["unresolvedIncomplete"]:
        report.emit("error", "op_log.incomplete", receipts_anchor, 0, "В локальном журнале есть незавершённая операция (INCOMPLETE). Требуется ручная проверка (ops recover).", group=f"op_log:incomplete:{op['opId']}")
    for _, rec in state["leftoverCommitted"]:
        report.emit("warn", "op_log.leftover_receipt", root / rec["relPath"], 0, "Осталась техническая метка уже завершённой операции. Выполните ops recover --apply.", group=f"op_log:leftover:{rec['relPath']}")
    for rec in state["foreignReceipts"]:
        report.emit("warn", "op_log.foreign_receipt", root / rec["relPath"], 0, "Обнаружена чужая или несвязанная техническая метка операции.", group=f"op_log:foreign:{rec['relPath']}")
