"""Local-only SQLite operation journal, verified blobs, receipts, and GC primitives."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3  # Preserved on module namespace for tests patching op_log.sqlite3.connect
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable
import uuid

from . import op_log_db, storage
from .op_log_db import (
    OpLogBindingError as OpLogBindingError,
    OpLogConflictError as OpLogConflictError,
    OpLogCorruptError as OpLogCorruptError,
    OpLogError as OpLogError,
    OpLogIntegrityError as OpLogIntegrityError,
    OpLogPathError as OpLogPathError,
    SCHEMA_VERSION as SCHEMA_VERSION,
    compute_directory_binding as compute_directory_binding,
    connect_op_log as connect_op_log,
    read_blob_verified as read_blob_verified,
    resolve_op_log_db_path as resolve_op_log_db_path,
)

RECEIPT_REL_DIR = "Settings/State/op_receipts"
OP_STATUSES = ("PREPARED", "COMMITTED", "ABORTED", "INCOMPLETE")
OP_INTERFACES = ("cli", "web", "mcp", "scheduled", "python")
OP_ACTORS, ENTRY_ACTIONS = ("manual", "ai"), ("create", "update", "delete")
GUARD_TYPES = (
    "file_sha256", "file_absent", "plan_state", "parent_state", "objective_state",
    "kr_metrics", "remaining_open_tasks", "cascade_inputs", "source_revision", "incoming_links_empty",
)
OP_RESOLUTIONS = ("replayed", "rolled_back", "keep_current")
DEFAULT_REPLAY_DAYS, DEFAULT_KEEP_COUNT, DEFAULT_KEEP_DAYS = 90, 200, 30
DEFAULT_MAX_OPERATIONS, DEFAULT_MAX_BYTES = 2000, 128 * 1024 * 1024

_sha256_bytes = op_log_db.sha256_bytes
_json_dumps = op_log_db.json_dumps
_utc_now = op_log_db.utc_now
_parse_utc = op_log_db.parse_utc


@runtime_checkable
class VisibilityPolicy(Protocol):
    def classify_operation(self, *, command: str, target_kind: str, target_id: str, entries: Sequence[Mapping[str, Any]]) -> bool: ...
    def redact_operation(self, op: Mapping[str, Any], *, include_personal: bool) -> dict[str, Any]: ...


def generate_nonce() -> str:
    return secrets.token_hex(32)


def validate_nonce(nonce: str) -> str:
    if not isinstance(nonce, str) or not op_log_db.HEX64_RE.fullmatch(nonce):
        raise OpLogIntegrityError("Некорректный nonce метки операции.")
    return nonce


def receipt_rel_path(nonce: str) -> str:
    return f"{RECEIPT_REL_DIR}/{validate_nonce(nonce)}.json"


def receipt_path(vault_root: Path | str, nonce: str) -> Path:
    return storage.inside_vault(Path(vault_root), receipt_rel_path(nonce))


def receipt_bytes(nonce: str) -> bytes:
    return json.dumps({"schema_version": SCHEMA_VERSION, "nonce": validate_nonce(nonce)}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def parse_receipt_bytes(raw: bytes, *, expected_nonce: str | None = None) -> str:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise OpLogIntegrityError("Повреждённый JSON метки операции.") from error
    if not isinstance(data, dict) or set(data.keys()) != {"schema_version", "nonce"} or type(data.get("schema_version")) is not int or data["schema_version"] != SCHEMA_VERSION:
        raise OpLogIntegrityError("Метка операции имеет некорректный формат или версию.")
    nonce = validate_nonce(data["nonce"])
    if expected_nonce is not None and nonce != expected_nonce:
        raise OpLogIntegrityError("Nonce метки операции не совпадает с намерением.")
    return nonce


def _is_original_exempt_entry(item: Mapping[str, Any]) -> bool:
    rel = str(item.get("rel_path") or item.get("relPath") or "")
    rkind = item.get("record_kind") or item.get("recordKind")
    return rkind == "inbox_original" or rel.startswith("Sources/Originals/")


def _is_exempt_entry_sha(rel: str, rkind: object, tkind: object, tid: object, sha: str) -> bool:
    if rkind == "inbox_original" or rel.startswith("Sources/Originals/"):
        return True
    return tkind == "inbox_batch" and rel.startswith(("Inbox/", "Archive/Inbox/")) and sha == tid


def _kept_entry_blob_shas(conn: sqlite3.Connection) -> set[str]:
    keep: set[str] = set()
    rows = conn.execute(
        "SELECT e.rel_path, e.record_kind, e.before_sha, e.after_sha, o.target_kind, o.target_id "
        "FROM entries e JOIN operations o ON o.op_id = e.op_id"
    ).fetchall()
    for rel, rkind, bsha, asha, tkind, tid in rows:
        rel_s = str(rel)
        if bsha is not None and not _is_exempt_entry_sha(rel_s, rkind, tkind, tid, str(bsha)):
            keep.add(str(bsha))
        if asha is not None and not _is_exempt_entry_sha(rel_s, rkind, tkind, tid, str(asha)):
            keep.add(str(asha))
    return keep


def _purge_exempt_original_blobs(conn: sqlite3.Connection, op_id: str) -> None:
    op_row = conn.execute("SELECT target_kind, target_id FROM operations WHERE op_id = ?", (op_id,)).fetchone()
    if op_row is None:
        return
    tkind, tid = str(op_row[0]), str(op_row[1])
    cands: set[str] = set()
    for rel, rkind, bsha, asha in conn.execute(
        "SELECT rel_path, record_kind, before_sha, after_sha FROM entries WHERE op_id = ?", (op_id,)
    ).fetchall():
        rel_s = str(rel)
        for sha in (bsha, asha):
            if sha is not None and _is_exempt_entry_sha(rel_s, rkind, tkind, tid, str(sha)):
                cands.add(str(sha))
    if not cands:
        return
    keep = op_log_db.draft_protected_blob_shas(conn) | _kept_entry_blob_shas(conn)
    for sha in sorted(cands - keep):
        conn.execute("DELETE FROM blobs WHERE sha256 = ?", (sha,))


def _apply_draft_prepare_tx(
    conn: sqlite3.Connection,
    *,
    binding: str,
    draft_id: str,
    generation: int,
    draft_commit: Mapping[str, Any],
    now_str: str,
) -> None:
    if not (op_log_db.table_exists(conn, "drafts") and op_log_db.table_exists(conn, "generations") and op_log_db.table_exists(conn, "decisions")):
        raise OpLogConflictError("Таблицы черновиков отсутствуют в локальной базе.")
    row = conn.execute("SELECT status, generation FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
    if row is None:
        raise OpLogConflictError(f"Черновик не найден: {draft_id}")
    cur_status, cur_gen = str(row[0]), int(row[1])
    if cur_status != "validated" or cur_gen != generation or cur_gen <= 0:
        raise OpLogConflictError(f"Черновик {draft_id} нельзя применить в состоянии {cur_status} (generation={cur_gen}).")
    gen_row = conn.execute("SELECT manifest_sha256 FROM generations WHERE draft_id = ? AND generation = ?", (draft_id, generation)).fetchone()
    if gen_row is None or str(gen_row[0]) != str(draft_commit["manifest_sha256"]):
        raise OpLogConflictError("Манифест поколения черновика изменился или отсутствует.")
    cur = conn.execute(
        "UPDATE drafts SET status='committing', updated_at=? WHERE draft_id=? AND status='validated' AND generation=?",
        (now_str, draft_id, generation),
    )
    if cur.rowcount != 1:
        raise OpLogConflictError("Состояние черновика изменилось перед фиксацией.")
    conn.execute(
        "INSERT INTO decisions (decision_id,binding,draft_id,generation,manifest_sha256,review_revision,decision,owner_actor,interface,session_id,decided_at,request_id,op_id,reason) "
        "VALUES (?,?,?,?,?,?,'approved',?,?,?,?,?,NULL,?)",
        (
            str(draft_commit["decision_id"]),
            binding,
            draft_id,
            generation,
            str(draft_commit["manifest_sha256"]),
            str(draft_commit["review_revision"]),
            str(draft_commit["owner_actor"]),
            str(draft_commit["interface"]),
            draft_commit.get("session_id"),
            now_str,
            draft_commit.get("request_id"),
            draft_commit.get("reason"),
        ),
    )


def prepare_operation(
    vault_root: Path | str, *, command: str, interface: str, actor: str, owner_confirmed: bool,
    target_kind: str, target_id: str, summary: Mapping[str, Any], entries: Sequence[Mapping[str, Any]],
    guards: Sequence[Mapping[str, Any]] = (), nonce: str | None = None, op_id: str | None = None,
    undoes_op_id: str | None = None, private: bool = False, visibility_policy: VisibilityPolicy | None = None,
    draft_id: str | None = None, generation: int | None = None, draft_commit: Mapping[str, Any] | None = None,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    if interface not in OP_INTERFACES or actor not in OP_ACTORS or type(owner_confirmed) is not bool or not entries:
        raise ValueError("Некорректные параметры операции журнала.")
    seen_paths: set[str] = set()
    for item in entries:
        rel_path = str(item["rel_path"])
        if rel_path in seen_paths:
            raise OpLogConflictError(f"Дублирующийся путь в операции: {rel_path}")
        if item["action"] not in ENTRY_ACTIONS:
            raise ValueError(f"Некорректное действие записи: {item['action']}")
        seen_paths.add(rel_path)
    is_private = bool(private) or any(bool(e.get("private")) for e in entries)
    if visibility_policy is not None:
        is_private = is_private or bool(visibility_policy.classify_operation(command=command, target_kind=target_kind, target_id=target_id, entries=entries))
    op_identifier, op_nonce, now_str = op_id or uuid.uuid4().hex, validate_nonce(nonce) if nonce is not None else generate_nonce(), _utc_now()
    with op_log_db.write_tx(vault_root, state_home=state_home) as (conn, binding, _):
        if draft_commit is not None:
            if not draft_id or type(generation) is not int:
                raise ValueError("Для фиксации черновика требуются draft_id и generation.")
            _apply_draft_prepare_tx(conn, binding=binding, draft_id=draft_id, generation=generation, draft_commit=draft_commit, now_str=now_str)
        seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM operations").fetchone()[0])
        conn.execute(
            "INSERT INTO operations (op_id,seq,schema_version,binding,status,nonce,command,interface,actor,owner_confirmed,"
            "target_kind,target_id,summary_json,private,draft_id,generation,undoes_op_id,created_at,committed_at) "
            "VALUES (?,?,?,?,'PREPARED',?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
            (op_identifier, seq, SCHEMA_VERSION, binding, op_nonce, command, interface, actor, int(owner_confirmed),
             target_kind, target_id, _json_dumps(dict(summary)), int(is_private), draft_id, generation, undoes_op_id, now_str),
        )
        exempt_shas: set[str] = set()
        if target_kind == "inbox_batch" and op_log_db.HEX64_RE.fullmatch(str(target_id)):
            exempt_shas.add(str(target_id))
        for item in entries:
            if _is_original_exempt_entry(item):
                for bk in ("before_bytes", "after_bytes"):
                    if item.get(bk) is not None:
                        exempt_shas.add(_sha256_bytes(item[bk]))
                for sk in ("before_sha", "after_sha"):
                    if item.get(sk):
                        exempt_shas.add(str(item[sk]))
        for idx, item in enumerate(entries):
            b_bytes, a_bytes = item.get("before_bytes"), item.get("after_bytes")
            skip = bool(item.get("skip_blob")) or _is_original_exempt_entry(item)
            if b_bytes is not None:
                b_dig = _sha256_bytes(b_bytes)
                b_sha: str | None = b_dig if (skip or b_dig in exempt_shas) else op_log_db.store_blob_in_tx(conn, b_bytes, now_str)
            else:
                b_sha = item.get("before_sha")
            if a_bytes is not None:
                a_dig = _sha256_bytes(a_bytes)
                a_sha: str | None = a_dig if (skip or a_dig in exempt_shas) else op_log_db.store_blob_in_tx(conn, a_bytes, now_str)
            else:
                a_sha = item.get("after_sha")
            conn.execute(
                "INSERT INTO entries (op_id,seq,rel_path,record_kind,record_id,action,before_sha,after_sha,paired_path,private) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (op_identifier, idx, str(item["rel_path"]), item.get("record_kind"), item.get("record_id"),
                 item["action"], b_sha, a_sha, item.get("paired_path"), int(bool(item.get("private", False)))),
            )
        for guard in guards:
            gtype = str(guard["guard_type"])
            if gtype not in GUARD_TYPES:
                raise ValueError(f"Неизвестный тип условия guard: {gtype}")
            conn.execute(
                "INSERT INTO guards (op_id,guard_type,target_kind,target_id,rel_path,expected_json) VALUES (?,?,?,?,?,?)",
                (op_identifier, gtype, guard.get("target_kind"), guard.get("target_id"), guard.get("rel_path"), _json_dumps(guard["expected"])),
            )
    return {"opId": op_identifier, "seq": seq, "nonce": op_nonce, "status": "PREPARED", "binding": binding, "private": is_private, "entryCount": len(entries), "createdAt": now_str}


def _reconcile_draft_on_op_transition(
    conn: sqlite3.Connection,
    *,
    op_id: str,
    draft_id: str | None,
    generation: int | None,
    target_status: str,
    now_str: str,
) -> None:
    if draft_id is None or not op_log_db.table_exists(conn, "drafts"):
        return
    if target_status == "COMMITTED":
        conn.execute(
            "UPDATE drafts SET status='committed', committed_op_id=?, updated_at=? WHERE draft_id=? AND status='committing'",
            (op_id, now_str, draft_id),
        )
        if op_log_db.table_exists(conn, "decisions") and generation is not None:
            conn.execute(
                "UPDATE decisions SET op_id=? WHERE draft_id=? AND generation=? AND decision='approved' AND op_id IS NULL",
                (op_id, draft_id, generation),
            )
    elif target_status == "ABORTED":
        conn.execute(
            "UPDATE drafts SET status='open', updated_at=? WHERE draft_id=? AND status='committing'",
            (now_str, draft_id),
        )
        if op_log_db.table_exists(conn, "decisions"):
            conn.execute("DELETE FROM decisions WHERE draft_id=? AND decision='approved'", (draft_id,))


def _transition_prepared(
    vault_root: Path | str, op_id: str, *, target_status: str, scope: str | None = None,
    request_id: str | None = None, request_fingerprint: str | None = None,
    receipt: Mapping[str, Any] | None = None, note: Mapping[str, Any] | None = None,
    replay_days: int = DEFAULT_REPLAY_DAYS, timestamp: str | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if replay_days < DEFAULT_REPLAY_DAYS:
        raise ValueError(f"Срок хранения квитанции повтора должен быть >= {DEFAULT_REPLAY_DAYS} дней.")
    with op_log_db.write_tx(vault_root, state_home=state_home) as (conn, _, _):
        row = conn.execute("SELECT seq, status, command, draft_id, generation FROM operations WHERE op_id = ?", (op_id,)).fetchone()
        if row is None:
            raise OpLogConflictError(f"Операция не найдена: {op_id}")
        seq, cur_status, command, draft_id, draft_gen = int(row[0]), str(row[1]), str(row[2]), row[3], row[4]
        if cur_status != "PREPARED":
            raise OpLogConflictError(f"Недопустимый переход состояния операции {op_id}: {cur_status} -> {target_status}")
        now_dt = _parse_utc(timestamp) if timestamp else datetime.now(timezone.utc)
        now_str, committed_at = _utc_now(now_dt), _utc_now(now_dt) if target_status == "COMMITTED" else None
        note_json = _json_dumps(dict(note)) if note is not None else None
        conn.execute(
            "UPDATE operations SET status=?, committed_at=COALESCE(?,committed_at), resolution_note_json=COALESCE(?,resolution_note_json) WHERE op_id=? AND status='PREPARED'",
            (target_status, committed_at, note_json, op_id),
        )
        _reconcile_draft_on_op_transition(
            conn, op_id=op_id, draft_id=str(draft_id) if draft_id is not None else None,
            generation=int(draft_gen) if draft_gen is not None else None, target_status=target_status, now_str=now_str,
        )
        if target_status == "COMMITTED":
            _purge_exempt_original_blobs(conn, op_id)
        replay_until: str | None = None
        if request_id is not None:
            replay_until = _utc_now(now_dt + timedelta(days=replay_days))
            req_scope, fp = scope or command, request_fingerprint or ""
            existing = conn.execute("SELECT request_fingerprint FROM requests WHERE scope=? AND request_id=?", (req_scope, request_id)).fetchone()
            if existing is not None and str(existing[0]) != fp:
                raise OpLogConflictError("Идентификатор запроса уже использован с другими данными.")
            conn.execute(
                "INSERT OR REPLACE INTO requests (scope,request_id,request_fingerprint,outcome,op_id,receipt_json,history_expired,created_at,replay_until) VALUES (?,?,?,?,?,?,0,?,?)",
                (req_scope, request_id, fp, target_status, op_id, _json_dumps(dict(receipt or {"opId": op_id, "status": target_status})), now_str, replay_until),
            )
    return {"opId": op_id, "seq": seq, "status": target_status, "committedAt": committed_at, "replayUntil": replay_until}


def commit_operation(
    vault_root: Path | str, op_id: str, *, scope: str | None = None, request_id: str | None = None,
    request_fingerprint: str | None = None, receipt: Mapping[str, Any] | None = None,
    replay_days: int = DEFAULT_REPLAY_DAYS, committed_at: str | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    return _transition_prepared(vault_root, op_id, target_status="COMMITTED", scope=scope, request_id=request_id, request_fingerprint=request_fingerprint, receipt=receipt, replay_days=replay_days, timestamp=committed_at, state_home=state_home)


def abort_operation(
    vault_root: Path | str, op_id: str, *, scope: str | None = None, request_id: str | None = None,
    request_fingerprint: str | None = None, receipt: Mapping[str, Any] | None = None,
    note: Mapping[str, Any] | None = None, replay_days: int = DEFAULT_REPLAY_DAYS, state_home: Path | str | None = None,
) -> dict[str, Any]:
    return _transition_prepared(vault_root, op_id, target_status="ABORTED", scope=scope, request_id=request_id, request_fingerprint=request_fingerprint, receipt=receipt, note=note, replay_days=replay_days, state_home=state_home)


def mark_incomplete(
    vault_root: Path | str, op_id: str, *, scope: str | None = None, request_id: str | None = None,
    request_fingerprint: str | None = None, receipt: Mapping[str, Any] | None = None,
    note: Mapping[str, Any] | None = None, replay_days: int = DEFAULT_REPLAY_DAYS, state_home: Path | str | None = None,
) -> dict[str, Any]:
    return _transition_prepared(vault_root, op_id, target_status="INCOMPLETE", scope=scope, request_id=request_id, request_fingerprint=request_fingerprint, receipt=receipt, note=note, replay_days=replay_days, state_home=state_home)


def resolve_incomplete(
    vault_root: Path | str, op_id: str, *, resolution: str, incident_id: str,
    note: Mapping[str, Any] | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if resolution not in OP_RESOLUTIONS or not isinstance(incident_id, str) or not incident_id.strip():
        raise ValueError("Укажите корректное resolution и непустой incident_id.")
    with op_log_db.write_tx(vault_root, state_home=state_home) as (conn, _, _):
        row = conn.execute("SELECT status, draft_id FROM operations WHERE op_id = ?", (op_id,)).fetchone()
        if row is None or str(row[0]) != "INCOMPLETE":
            raise OpLogConflictError(f"Операция {op_id} не находится в состоянии INCOMPLETE.")
        now_str = _utc_now()
        note_payload = dict(note or {})
        note_payload.setdefault("resolvedAt", now_str)
        conn.execute(
            "UPDATE operations SET resolution=?, resolution_incident_id=?, resolution_note_json=? WHERE op_id=? AND status='INCOMPLETE'",
            (resolution, incident_id.strip(), _json_dumps(note_payload), op_id),
        )
        draft_id = row[1]
        if resolution == "keep_current" and draft_id is not None and op_log_db.table_exists(conn, "drafts"):
            conn.execute(
                "UPDATE drafts SET status='conflicted', updated_at=? WHERE draft_id=? AND status='committing'",
                (now_str, str(draft_id)),
            )
            if op_log_db.table_exists(conn, "decisions"):
                conn.execute("DELETE FROM decisions WHERE draft_id=? AND decision='approved'", (str(draft_id),))
    return {"opId": op_id, "status": "INCOMPLETE", "resolution": resolution, "incidentId": incident_id.strip()}


def check_request(
    vault_root: Path | str, scope: str, request_id: str, request_fingerprint: str,
    *, state_home: Path | str | None = None, now: datetime | None = None,
) -> dict[str, Any] | None:
    with op_log_db.read_db(vault_root, state_home=state_home) as (conn, _, _):
        if conn is None:
            return None
        row = conn.execute(
            "SELECT request_fingerprint, outcome, op_id, receipt_json, history_expired, created_at, replay_until FROM requests WHERE scope=? AND request_id=?",
            (scope, request_id),
        ).fetchone()
        if row is None:
            return None
        if str(row[0]) != request_fingerprint:
            raise OpLogConflictError("Идентификатор запроса уже использован с другими данными.")
        if _utc_now(now) > str(row[6]):
            return None
        return {
            "scope": scope, "requestId": request_id, "outcome": str(row[1]),
            "opId": str(row[2]) if row[2] is not None else None,
            "receipt": json.loads(str(row[3])), "historyExpired": bool(row[4]),
            "createdAt": str(row[5]), "replayUntil": str(row[6]),
        }


def _row_to_op(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "opId": str(row[0]), "seq": int(row[1]), "schemaVersion": int(row[2]), "binding": str(row[3]),
        "status": str(row[4]), "nonce": str(row[5]), "command": str(row[6]), "interface": str(row[7]),
        "actor": str(row[8]), "ownerConfirmed": bool(row[9]), "targetKind": str(row[10]),
        "targetId": str(row[11]), "summary": json.loads(str(row[12])), "private": bool(row[13]),
        "draftId": row[14], "generation": row[15], "undoesOpId": row[16], "resolution": row[17],
        "resolutionIncidentId": row[18], "resolutionNote": json.loads(str(row[19])) if row[19] is not None else None,
        "createdAt": str(row[20]), "committedAt": row[21],
    }


_OP_SELECT = (
    "SELECT op_id, seq, schema_version, binding, status, nonce, command, interface, actor,"
    " owner_confirmed, target_kind, target_id, summary_json, private, draft_id,"
    " generation, undoes_op_id, resolution, resolution_incident_id, resolution_note_json, created_at, committed_at FROM operations"
)


def list_operations(
    vault_root: Path | str, *, state_home: Path | str | None = None, limit: int = 20, offset: int = 0,
    status: str | None = None, visibility_policy: VisibilityPolicy | None = None,
    include_personal: bool = False, allow_binding_mismatch: bool = False,
) -> dict[str, Any]:
    if type(limit) is not int or not (1 <= limit <= 100) or type(offset) is not int or offset < 0:
        raise ValueError("Параметры limit (1..100) и offset (>=0) должны быть целыми числами.")
    if status is not None and status not in OP_STATUSES:
        raise ValueError(f"Некорректный статус операции: {status}")
    with op_log_db.read_db(vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch) as (conn, binding, _):
        if conn is None:
            return {"items": [], "total": 0, "truncated": False, "limit": limit, "offset": offset, "bindingMismatch": False}
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        where, params = ("WHERE status = ?", (status,)) if status is not None else ("", ())
        total = int(conn.execute(f"SELECT COUNT(*) FROM operations {where}", params).fetchone()[0])
        rows = conn.execute(f"{_OP_SELECT} {where} ORDER BY seq DESC LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
        items = [visibility_policy.redact_operation(_row_to_op(r), include_personal=include_personal) if visibility_policy else _row_to_op(r) for r in rows]
        return {"items": items, "total": total, "truncated": offset + len(items) < total, "limit": limit, "offset": offset, "bindingMismatch": meta.get("directory_binding") != binding}


def get_operation(
    vault_root: Path | str, op_id: str, *, state_home: Path | str | None = None,
    visibility_policy: VisibilityPolicy | None = None, include_personal: bool = False,
    include_entries: bool = True, include_guards: bool = True, allow_binding_mismatch: bool = False,
) -> dict[str, Any] | None:
    with op_log_db.read_db(vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch) as (conn, _, _):
        if conn is None:
            return None
        row = conn.execute(f"{_OP_SELECT} WHERE op_id = ?", (op_id,)).fetchone()
        if row is None:
            return None
        op = _row_to_op(row)
        if include_entries:
            op["entries"] = [
                {"seq": int(r[0]), "relPath": str(r[1]), "recordKind": r[2], "recordId": r[3], "action": str(r[4]), "beforeSha": r[5], "afterSha": r[6], "pairedPath": r[7], "private": bool(r[8])}
                for r in conn.execute("SELECT seq,rel_path,record_kind,record_id,action,before_sha,after_sha,paired_path,private FROM entries WHERE op_id=? ORDER BY seq ASC", (op_id,)).fetchall()
            ]
        if include_guards:
            op["guards"] = [
                {"guardType": str(r[0]), "targetKind": r[1], "targetId": r[2], "relPath": r[3], "expected": json.loads(str(r[4]))}
                for r in conn.execute("SELECT guard_type,target_kind,target_id,rel_path,expected_json FROM guards WHERE op_id=? ORDER BY guard_id ASC", (op_id,)).fetchall()
            ]
        return visibility_policy.redact_operation(op, include_personal=include_personal) if visibility_policy else op


def detach_database(vault_root: Path | str, *, state_home: Path | str | None = None, apply: bool = False) -> dict[str, Any]:
    with op_log_db.read_db(vault_root, state_home=state_home, allow_binding_mismatch=True) as (conn, binding, db_path):
        if conn is None:
            return {"exists": False, "bindingMismatch": False, "dbPath": str(db_path), "archivedPath": None, "detached": False}
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        op_count = int(conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0])
        draft_count = 0
        active_draft_count = 0
        if op_log_db.table_exists(conn, "drafts"):
            draft_count = int(conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0])
            active_draft_count = int(conn.execute("SELECT COUNT(*) FROM drafts WHERE status NOT IN ('committed','discarded')").fetchone()[0])
    stored_binding = meta.get("directory_binding", "")
    archive_path = db_path.parent / f"operations.detached-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}.sqlite3"
    result = {
        "exists": True, "bindingMismatch": stored_binding != binding, "storedBinding": stored_binding, "currentBinding": binding,
        "operationCount": op_count, "draftCount": draft_count, "activeDraftCount": active_draft_count,
        "dbPath": str(db_path), "archivedPath": str(archive_path), "detached": False,
    }
    if not apply:
        return result
    os.chmod(db_path.parent, 0o700)
    os.replace(db_path, archive_path)
    os.chmod(archive_path, 0o600)
    op_log_db.sync_parent(archive_path)
    result["detached"] = True
    return result


def _validate_gc_bounds(keep_count: int, keep_days: int, max_operations: int, max_bytes: int) -> None:
    if any(type(v) is not int for v in (keep_count, keep_days, max_operations, max_bytes)) or keep_count < 0 or keep_days < 0 or max_operations < 1 or max_bytes < 1 or keep_count > max_operations:
        raise ValueError("Некорректные границы параметров очистки журнала операций.")


def _compute_gc_plan(
    conn: sqlite3.Connection, *, binding: str, keep_count: int, keep_days: int,
    max_operations: int, max_bytes: int, now_dt: datetime,
) -> dict[str, Any]:
    cutoff = _utc_now(now_dt - timedelta(days=keep_days))
    ops = conn.execute("SELECT op_id, seq, status, undoes_op_id, created_at, committed_at FROM operations ORDER BY seq ASC").fetchall()
    by_id = {str(r[0]): r for r in ops}
    children_by_parent: dict[str, list[str]] = {}
    for op_id, _, _, undoes_id, _, _ in ops:
        if undoes_id:
            children_by_parent.setdefault(str(undoes_id), []).append(str(op_id))
    protected: set[str] = {str(r[0]) for r in ([r for r in ops if str(r[2]) in ("COMMITTED", "ABORTED")][-keep_count:] if keep_count > 0 else ())}
    for op_id, _, status, _, created_at, committed_at in ops:
        if str(status) in ("PREPARED", "INCOMPLETE") or str(committed_at or created_at) >= cutoff:
            protected.add(str(op_id))
    stack = list(protected)
    while stack:
        row = by_id.get(stack.pop())
        if row and row[3] and str(row[3]) in by_id and str(row[3]) not in protected:
            protected.add(str(row[3]))
            stack.append(str(row[3]))
    entry_blobs: dict[str, set[str]] = {}
    op_meta = {str(r[0]): (str(r[1]), str(r[2])) for r in conn.execute("SELECT op_id, target_kind, target_id FROM operations").fetchall()}
    for op_id, rel, rkind, bsha, asha in conn.execute("SELECT op_id, rel_path, record_kind, before_sha, after_sha FROM entries").fetchall():
        tkind, tid = op_meta.get(str(op_id), ("", ""))
        b = entry_blobs.setdefault(str(op_id), set())
        if bsha is not None and not _is_exempt_entry_sha(str(rel), rkind, tkind, tid, str(bsha)):
            b.add(str(bsha))
        if asha is not None and not _is_exempt_entry_sha(str(rel), rkind, tkind, tid, str(asha)):
            b.add(str(asha))
    draft_shas = op_log_db.draft_protected_blob_shas(conn)
    blob_sizes = {str(s): int(n) for s, n in conn.execute("SELECT sha256, byte_len FROM blobs").fetchall()}
    ref_counts: dict[str, int] = {}
    for shas in entry_blobs.values():
        for sha in shas:
            ref_counts[sha] = ref_counts.get(sha, 0) + 1
    for sha in draft_shas:
        ref_counts[sha] = ref_counts.get(sha, 0) + 1
    live_bytes = sum(blob_sizes.get(sha, 0) for sha, cnt in ref_counts.items() if cnt > 0)
    remaining_ops, remaining_bytes, prune_set, prune_ids = len(ops), live_bytes, set(), []
    for op_id, _, _, _, _, _ in ops:
        if remaining_ops <= max_operations and remaining_bytes <= max_bytes:
            break
        oid = str(op_id)
        if oid in protected or oid in prune_set:
            continue
        group, queue = [], [oid]
        while queue:
            cur = queue.pop(0)
            if cur not in prune_set and cur not in protected and cur not in group:
                group.append(cur)
                queue.extend(children_by_parent.get(cur, ()))
        for member in group:
            prune_set.add(member)
            prune_ids.append(member)
            remaining_ops -= 1
            for sha in entry_blobs.get(member, ()):
                ref_counts[sha] -= 1
                if ref_counts[sha] == 0:
                    remaining_bytes -= blob_sizes.get(sha, 0)
    return {
        "totalOperations": len(ops), "protectedCount": len(protected), "pruneCount": len(prune_ids),
        "pruneOpIds": prune_ids, "remainingOperations": remaining_ops, "liveBlobBytes": live_bytes,
        "remainingBlobBytes": remaining_bytes, "freedLogicalBytes": live_bytes - remaining_bytes,
        "budgetExceeded": remaining_ops > max_operations or remaining_bytes > max_bytes,
        "previewRevision": hashlib.sha256(_json_dumps([binding, prune_ids, keep_count, keep_days, max_operations, max_bytes]).encode("utf-8")).hexdigest(),
    }


def plan_gc(
    vault_root: Path | str, *, state_home: Path | str | None = None,
    keep_count: int = DEFAULT_KEEP_COUNT, keep_days: int = DEFAULT_KEEP_DAYS,
    max_operations: int = DEFAULT_MAX_OPERATIONS, max_bytes: int = DEFAULT_MAX_BYTES, now: datetime | None = None,
) -> dict[str, Any]:
    _validate_gc_bounds(keep_count, keep_days, max_operations, max_bytes)
    with op_log_db.read_db(vault_root, state_home=state_home) as (conn, binding, _):
        if conn is None:
            return {
                "totalOperations": 0, "protectedCount": 0, "pruneCount": 0, "pruneOpIds": [], "remainingOperations": 0,
                "liveBlobBytes": 0, "remainingBlobBytes": 0, "freedLogicalBytes": 0, "freedDiskBytes": 0,
                "budgetExceeded": False, "previewRevision": None,
            }
        plan = _compute_gc_plan(conn, binding=binding, keep_count=keep_count, keep_days=keep_days, max_operations=max_operations, max_bytes=max_bytes, now_dt=now or datetime.now(timezone.utc))
        plan["freedDiskBytes"] = 0
        return plan


def apply_gc(
    vault_root: Path | str, *, apply_revision: str, state_home: Path | str | None = None,
    keep_count: int = DEFAULT_KEEP_COUNT, keep_days: int = DEFAULT_KEEP_DAYS,
    max_operations: int = DEFAULT_MAX_OPERATIONS, max_bytes: int = DEFAULT_MAX_BYTES,
    now: datetime | None = None, vacuum: bool = False,
) -> dict[str, Any]:
    _validate_gc_bounds(keep_count, keep_days, max_operations, max_bytes)
    db_path = resolve_op_log_db_path(vault_root, state_home=state_home)
    if not db_path.exists():
        raise OpLogConflictError("Журнал операций отсутствует.")
    size_before, now_dt = db_path.stat().st_size, now or datetime.now(timezone.utc)
    now_str = _utc_now(now_dt)
    with op_log_db.write_tx(vault_root, state_home=state_home) as (conn, binding, _):
        plan = _compute_gc_plan(conn, binding=binding, keep_count=keep_count, keep_days=keep_days, max_operations=max_operations, max_bytes=max_bytes, now_dt=now_dt)
        if plan["previewRevision"] != apply_revision:
            raise OpLogConflictError("План очистки журнала устарел. Повторите предпросмотр.")
        prune_ids: list[str] = plan["pruneOpIds"]
        if prune_ids:
            ph = ",".join("?" for _ in prune_ids)
            conn.execute(f"UPDATE requests SET outcome='history_expired', history_expired=1, op_id=NULL, receipt_json=? WHERE op_id IN ({ph})", (_json_dumps({"historyExpired": True}), *prune_ids))
            rows = conn.execute(f"SELECT op_id, undoes_op_id FROM operations WHERE op_id IN ({ph}) ORDER BY seq DESC", tuple(prune_ids)).fetchall()
            pending = {str(r[0]): (str(r[1]) if r[1] else None) for r in rows}
            while pending:
                parents_left = {p for p in pending.values() if p in pending}
                leaves = [oid for oid in pending if oid not in parents_left] or list(pending)
                for oid in leaves:
                    conn.execute("DELETE FROM operations WHERE op_id = ?", (oid,))
                    pending.pop(oid)
        conn.execute("DELETE FROM requests WHERE replay_until < ?", (now_str,))
        keep_shas = op_log_db.draft_protected_blob_shas(conn) | _kept_entry_blob_shas(conn)
        all_shas = {str(r[0]) for r in conn.execute("SELECT sha256 FROM blobs").fetchall()}
        dead_shas = sorted(all_shas - keep_shas)
        for idx in range(0, len(dead_shas), 500):
            batch = dead_shas[idx:idx + 500]
            conn.execute(f"DELETE FROM blobs WHERE sha256 IN ({','.join('?' for _ in batch)})", tuple(batch))
    if vacuum:
        conn = connect_op_log(db_path, readonly=False, expected_binding=binding)
        try:
            conn.execute("VACUUM;")
        finally:
            conn.close()
    plan["freedDiskBytes"] = max(0, size_before - db_path.stat().st_size)
    return plan
