"""Shared operation-journal helpers for draft_tx, ops_undo, ops_draft_commit, ops_cascade, and ops_okr."""

from __future__ import annotations

import difflib
import os
from pathlib import Path
import sqlite3
from typing import Any, Callable, Collection, Mapping, Sequence

from ..core import op_log, plan_transaction, primitives, storage
from ..search import api as search_api
from . import ops_recovery, ops_visibility


def utf8_chunk(raw: bytes, *, offset: int, limit: int) -> dict[str, Any]:
    """Return a UTF-8 code-point-aligned byte slice metadata payload."""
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


def build_unified_diff_payload(
    entries_bytes: Sequence[tuple[str, bytes | None, bytes | None]],
    *,
    offset: int,
    limit: int,
    suppressed: bool = False,
) -> dict[str, Any]:
    """Format a UTF-8 chunked unified diff or privacy-suppressed placeholder."""
    if suppressed:
        return {
            "suppressed": True,
            "reason": "Содержимое скрыто политикой приватности.",
            "text": "",
            "offset": offset,
            "nextOffset": offset,
            "limit": limit,
            "total": 0,
            "truncated": False,
        }
    chunks: list[str] = []
    for rel, before_raw, after_raw in entries_bytes:
        b_lines = before_raw.decode("utf-8", errors="replace").splitlines(keepends=True) if before_raw is not None else []
        a_lines = after_raw.decode("utf-8", errors="replace").splitlines(keepends=True) if after_raw is not None else []
        diff_lines = list(difflib.unified_diff(b_lines, a_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}"))
        if diff_lines:
            chunks.append("".join(diff_lines))
    return {"suppressed": False, **utf8_chunk(("\n".join(chunks)).encode("utf-8"), offset=offset, limit=limit)}


def check_no_vault_symlink(
    root: Path,
    rel_path: str,
    *,
    islink: Callable[[str | os.PathLike[str]], bool] = os.path.islink,
) -> None:
    """Reject any symlink component along rel_path inside root."""
    cur = root
    for part in Path(rel_path).parts:
        cur = cur / part
        if islink(cur):
            raise op_log.OpLogConflictError(f"Символическая ссылка в пути хранилища: {rel_path}")


def verify_exact_case(
    root: Path,
    rel_path: str,
    *,
    listdir: Callable[[str | os.PathLike[str]], list[str]] = os.listdir,
    islink: Callable[[str | os.PathLike[str]], bool] = os.path.islink,
) -> bool:
    """Return True when existing components of rel_path match exact filesystem casing without symlinks."""
    cur = root
    for part in Path(rel_path).parts:
        if not os.path.lexists(cur / part):
            return True
        if islink(cur / part) or part not in listdir(cur):
            return False
        cur = cur / part
    return True


def verify_exact_case_paths(
    root: Path,
    items: Sequence[str | Mapping[str, Any]],
    *,
    listdir: Callable[[str | os.PathLike[str]], list[str]] = os.listdir,
    islink: Callable[[str | os.PathLike[str]], bool] = os.path.islink,
) -> None:
    """Validate unique vault-internal paths have no symlinks and match exact casing on disk."""
    seen: set[str] = set()
    for item in items:
        rel_str = item if isinstance(item, str) else str(item.get("rel_path") if "rel_path" in item else item["relPath"])
        if rel_str in seen:
            raise op_log.OpLogConflictError(f"Повторяющийся путь в транзакции: {rel_str}")
        seen.add(rel_str)
        target = storage.inside_vault(root, rel_str)
        if islink(target):
            raise op_log.OpLogConflictError(f"Символическая ссылка в пути изменения: {rel_str}")
        if os.path.lexists(target):
            cur = root
            for part in Path(rel_str).parts:
                if islink(cur / part):
                    raise op_log.OpLogConflictError(f"Символическая ссылка в пути изменения: {rel_str}")
                if part not in listdir(cur):
                    raise op_log.OpLogConflictError(f"Несовпадение регистра имени файла на диске: {rel_str}")
                cur = cur / part


def validate_request_id(
    request_id: object,
    *,
    required: bool = False,
    message: str = "Некорректный идентификатор запроса request_id.",
) -> str | None:
    """Validate an optional or required single-line request_id (1..128 chars, no NUL)."""
    return primitives.validate_request_id(request_id, required=required, message=message)


def build_file_guards(
    entries: Sequence[Mapping[str, Any]],
    *,
    include_absent: bool = True,
) -> list[dict[str, Any]]:
    """Build canonical file_sha256 / file_absent op_log guards from transaction entries."""
    return plan_transaction.build_file_guards(entries, include_absent=include_absent)


def verify_source_revision_guard(
    root: Path,
    exp: Mapping[str, Any],
    conflicts: list[dict[str, Any]],
    *,
    require_sha: bool = True,
    include_path_in_message: bool = False,
) -> None:
    """Verify a stored source_revision guard against disk without mutating files."""
    src_rel = exp.get("path")
    if not isinstance(src_rel, str):
        if not require_sha:
            return
        src_rel = ""
    exp_sha = exp.get("sha256")
    suffix = f": {src_rel}" if include_path_in_message else ""
    dot = "" if include_path_in_message else "."
    try:
        src_path = storage.inside_vault(root, src_rel)
        sha_mismatch = (
            primitives.sha256_bytes(src_path.read_bytes()) != exp_sha
            if (require_sha or exp_sha)
            else False
        )
        if src_path.is_symlink() or not src_path.is_file() or sha_mismatch:
            conflicts.append({
                "code": "source_changed",
                "relPath": src_rel,
                "message": f"Файл-основание изменился или удалён{suffix}{dot}",
            })
    except (ValueError, OSError):
        conflicts.append({
            "code": "source_changed",
            "relPath": src_rel,
            "message": f"Не удалось проверить файл-основание{suffix}{dot}",
        })


def refresh_search_best_effort(vault_root: Path) -> str | None:
    """Best-effort post-commit search index refresh that never rolls back a committed write."""
    try:
        search_api.refresh_index(vault_root)
    except Exception as error:
        return str(error)
    return None


def replay_simple_receipt(
    cached: Mapping[str, Any],
    *,
    incomplete_msg: str,
    aborted_msg: str,
) -> dict[str, Any]:
    """Validate idempotent replay outcome for flat receipts (ops.undo / draft.commit)."""
    outcome = cached["outcome"]
    if outcome == "INCOMPLETE":
        raise ops_recovery.OpLogOutcomeUnknownError(incomplete_msg)
    if outcome == "ABORTED":
        raise op_log.OpLogConflictError(aborted_msg)
    receipt = dict(cached["receipt"])
    receipt["replayed"] = True
    receipt["replayUntil"] = cached["replayUntil"]
    return receipt


def replay_response(
    vault_root: Path,
    command: str,
    cached: Mapping[str, Any],
    *,
    interface: str,
    state_home: Path | str | None,
) -> dict[str, Any]:
    """Return a visibility-checked idempotent replay response for nested-operation receipts."""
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
    op_id, is_private = cached.get("opId"), False
    if op_id:
        op_row = op_log.get_operation(
            vault_root,
            op_id,
            state_home=state_home,
            visibility_policy=policy,
            include_personal=(interface == "web"),
            allow_binding_mismatch=True,
        )
        is_private = bool(op_row and op_row.get("private"))
    receipt = dict(cached["receipt"])
    if is_private and interface != "web":
        receipt = {
            "action": command,
            "dryRun": False,
            "redacted": True,
            "operation": dict(receipt.get("operation") or {}),
        }
    op_meta = dict(receipt.get("operation") or {})
    op_meta.update({
        "replayed": True,
        "historyExpired": cached["historyExpired"],
        "replayUntil": cached["replayUntil"],
    })
    receipt["operation"] = op_meta
    if "replayed" in receipt:
        receipt["replayed"] = True
    return receipt


def compact_receipt(
    command: str,
    result_payload: Mapping[str, Any],
    *,
    op_id: str,
    seq: int,
    request_id: str | None,
    entry_count: int,
    preview_confirmed: bool,
    private: bool,
) -> dict[str, Any]:
    """Build the stored idempotency receipt payload, redacting body fields when private."""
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
        return {"action": command, "dryRun": False, "redacted": True, "operation": op_meta}
    return {**result_payload, "operation": op_meta}


def run_journaled_op(
    vault_root: Path,
    *,
    check_scopes: Sequence[str],
    request_id: str | None,
    request_fingerprint: str,
    candidate_target_ids: Collection[str],
    interface: str,
    actor: str,
    owner_confirmed: bool,
    prepare_commit: Callable[[], dict[str, Any]],
    state_home: Path | str | None = None,
    tx_reason: str | None = None,
    before_commit: Callable[[dict[str, Any]], None] | None = None,
    on_commit_error: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Execute the shared 7-step journaled commit protocol under write_lock + error translation."""
    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        ops_recovery.reconcile_before_write(
            vault_root, candidate_target_ids=set(candidate_target_ids), state_home=state_home,
        )
        if request_id is not None:
            for scope in check_scopes:
                try:
                    cached = op_log.check_request(
                        vault_root, scope, request_id, request_fingerprint, state_home=state_home,
                    )
                except (op_log.OpLogPathError, op_log.OpLogCorruptError, sqlite3.Error, OSError) as error:
                    raise ops_recovery.OpLogStorageUnavailableError(str(error)) from error
                if cached is not None:
                    return replay_response(
                        vault_root, scope, cached, interface=interface, state_home=state_home,
                    )

        prepared = prepare_commit()
        tx_ops = list(prepared["tx_ops"])
        result_payload = dict(prepared["result"])
        if not tx_ops:
            return result_payload

        command = str(prepared["command"])
        entries = list(prepared["entries"])
        guards = list(prepared["guards"])
        target_kind = str(prepared["target_kind"])
        target_id = str(prepared["target_id"])
        summary = dict(prepared["summary"])
        preview_confirmed = bool(prepared.get("preview_confirmed", False))
        cand_paths = {str(e["rel_path"]) for e in entries} | set(prepared.get("extra_candidate_paths") or ())
        cand_targets = (
            {str(e["record_id"]) for e in entries if e.get("record_id")}
            | set(candidate_target_ids)
            | {target_id}
        )
        ops_recovery.check_incomplete_overlap(
            vault_root, candidate_paths=cand_paths, candidate_target_ids=cand_targets, state_home=state_home,
        )
        summary["entryCount"] = len(entries)
        if request_id is not None:
            summary["requestId"] = request_id
            summary["requestFingerprint"] = request_fingerprint

        def _pending_payload(op_id: str, seq: int) -> dict[str, Any]:
            return {
                **result_payload,
                "status": "applied_pending_history",
                "appliedPendingHistory": True,
                "opId": op_id,
                "warning": (
                    "Изменения применены в хранилище, но локальный журнал операций не успел зафиксировать запись. "
                    "Не повторяйте операцию; выполните ops recover --apply."
                ),
                "operation": {
                    "opId": op_id,
                    "seq": seq,
                    "status": "PREPARED",
                    "appliedPendingHistory": True,
                    "requestId": request_id,
                    "replayed": False,
                    "entryCount": len(entries),
                    "previewConfirmed": preview_confirmed,
                },
            }

        if before_commit is not None:
            before_commit(prepared)
        try:
            verify_exact_case_paths(vault_root, entries)
            outcome, pending_history = ops_recovery.commit_journaled_tx(
                vault_root,
                command=command,
                interface=interface,
                actor=actor,
                owner_confirmed=owner_confirmed,
                target_kind=target_kind,
                target_id=target_id,
                summary=summary,
                entries=entries,
                guards=guards,
                tx_ops=tx_ops,
                request_id=request_id,
                request_fingerprint=request_fingerprint,
                build_receipt=lambda oid, seq, priv: compact_receipt(
                    command,
                    result_payload,
                    op_id=oid,
                    seq=seq,
                    request_id=request_id,
                    entry_count=len(entries),
                    preview_confirmed=preview_confirmed,
                    private=priv,
                ),
                pending_history_payload=_pending_payload,
                tx_reason=tx_reason,
                state_home=state_home,
            )
        except BaseException:
            if on_commit_error is not None:
                on_commit_error(prepared)
            raise
        if pending_history:
            return outcome
        result: dict[str, Any] = {
            **result_payload,
            "operation": {
                "opId": outcome["opId"],
                "seq": outcome["seq"],
                "status": "COMMITTED",
                "committedAt": outcome["committedAt"],
                "requestId": request_id,
                "replayed": False,
                "replayUntil": outcome["replayUntil"],
                "entryCount": outcome["entryCount"],
                "previewConfirmed": preview_confirmed,
            },
        }
        if outcome["cleanupWarning"] is not None:
            result["warning"] = outcome["cleanupWarning"]
        return result
