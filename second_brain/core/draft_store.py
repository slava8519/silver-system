"""Local-only SQLite persistence for transactional drafts, generations, validations, decisions, and review items."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping, Sequence
import uuid

from . import op_log_db

DRAFT_STATUSES = ("open", "validated", "conflicted", "committing", "committed", "discarded")
TERMINAL_DRAFT_STATUSES = frozenset({"committed", "discarded"})
ACTIVE_DRAFT_STATUSES = frozenset({"open", "validated", "conflicted", "committing"})
APPROVAL_MODES = ("owner_review", "interactive")
DRAFT_INTERFACES = ("cli", "web", "mcp", "scheduled", "python")
DRAFT_ACTORS = ("manual", "ai")
REVIEW_ITEM_KINDS = ("question", "warning", "conflict", "choice")
REVIEW_ITEM_STATUSES = ("open", "resolved", "dismissed")
RULES_VERSION = 1

DRAFT_SCHEMA_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS drafts (draft_id TEXT PRIMARY KEY, binding TEXT NOT NULL, kind TEXT NOT NULL,"
    "source_job TEXT, job_key TEXT, created_by_actor TEXT NOT NULL CHECK (created_by_actor IN ('manual','ai')),"
    "created_by_interface TEXT NOT NULL CHECK (created_by_interface IN ('cli','web','mcp','scheduled','python')),"
    "intent TEXT NOT NULL, target_key TEXT, scope_json TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 0,"
    "status TEXT NOT NULL CHECK (status IN ('open','validated','conflicted','committing','committed','discarded')),"
    "approval_mode TEXT NOT NULL CHECK (approval_mode IN ('owner_review','interactive')),"
    "private INTEGER NOT NULL DEFAULT 0 CHECK (private IN (0,1)), created_at TEXT NOT NULL, updated_at TEXT NOT NULL,"
    "committed_op_id TEXT, discard_reason TEXT)",
    "CREATE TABLE IF NOT EXISTS generations (draft_id TEXT NOT NULL REFERENCES drafts(draft_id) ON DELETE CASCADE,"
    "generation INTEGER NOT NULL, manifest_sha256 TEXT NOT NULL, manifest_json TEXT NOT NULL,"
    "write_set_json TEXT NOT NULL, delete_set_json TEXT NOT NULL, guards_json TEXT NOT NULL,"
    "base_versions_json TEXT NOT NULL, claimed_ids_json TEXT NOT NULL, summary TEXT NOT NULL,"
    "staged_dir_rel TEXT, created_at TEXT NOT NULL, PRIMARY KEY (draft_id, generation))",
    "CREATE TABLE IF NOT EXISTS validation (draft_id TEXT NOT NULL REFERENCES drafts(draft_id) ON DELETE CASCADE,"
    "generation INTEGER NOT NULL, manifest_sha256 TEXT NOT NULL, rules_version INTEGER NOT NULL, validated_at TEXT NOT NULL,"
    "ok INTEGER NOT NULL CHECK (ok IN (0,1)), conflicts_json TEXT NOT NULL, warnings_json TEXT NOT NULL,"
    "diff_summary_json TEXT NOT NULL, PRIMARY KEY (draft_id, generation))",
    "CREATE TABLE IF NOT EXISTS decisions (decision_id TEXT PRIMARY KEY, binding TEXT NOT NULL,"
    "draft_id TEXT NOT NULL REFERENCES drafts(draft_id) ON DELETE CASCADE, generation INTEGER NOT NULL,"
    "manifest_sha256 TEXT NOT NULL, review_revision TEXT NOT NULL, decision TEXT NOT NULL CHECK (decision IN ('approved','rejected')),"
    "owner_actor TEXT NOT NULL, interface TEXT NOT NULL, session_id TEXT, decided_at TEXT NOT NULL,"
    "request_id TEXT, op_id TEXT, reason TEXT)",
    "CREATE TABLE IF NOT EXISTS review_items (item_id TEXT PRIMARY KEY,"
    "draft_id TEXT NOT NULL REFERENCES drafts(draft_id) ON DELETE CASCADE, generation INTEGER NOT NULL,"
    "item_kind TEXT NOT NULL CHECK (item_kind IN ('question','warning','conflict','choice')),"
    "status TEXT NOT NULL CHECK (status IN ('open','resolved','dismissed')), title TEXT NOT NULL,"
    "details_json TEXT NOT NULL, resolution_json TEXT, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_drafts_job ON drafts(source_job, job_key)",
    "CREATE INDEX IF NOT EXISTS idx_decisions_draft ON decisions(draft_id, generation, decided_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_review_items_draft ON review_items(draft_id, generation)",
    "CREATE TRIGGER IF NOT EXISTS trg_drafts_terminal_immutable BEFORE UPDATE ON drafts "
    "WHEN OLD.status IN ('committed','discarded') BEGIN SELECT RAISE(ABORT, 'Terminal draft state is immutable'); END",
)

_DRAFT_COLS = (
    "draft_id, binding, kind, source_job, job_key, created_by_actor, created_by_interface, "
    "intent, target_key, scope_json, generation, status, approval_mode, private, "
    "created_at, updated_at, committed_op_id, discard_reason"
)


def _row_to_draft(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "draftId": str(row[0]), "binding": str(row[1]), "kind": str(row[2]), "sourceJob": row[3],
        "jobKey": row[4], "createdByActor": str(row[5]), "createdByInterface": str(row[6]),
        "intent": str(row[7]), "targetKey": row[8], "scope": json.loads(str(row[9])),
        "generation": int(row[10]), "status": str(row[11]), "approvalMode": str(row[12]),
        "private": bool(row[13]), "createdAt": str(row[14]), "updatedAt": str(row[15]),
        "committedOpId": row[16], "discardReason": row[17],
    }


def _row_to_generation(row: Sequence[Any]) -> dict[str, Any]:
    manifest_raw, manifest_sha = str(row[3]), str(row[2])
    if op_log_db.sha256_bytes(manifest_raw.encode("utf-8")) != manifest_sha:
        raise op_log_db.OpLogIntegrityError("Контрольная сумма манифеста поколения черновика не совпадает.")
    manifest = json.loads(manifest_raw)
    write_set, delete_set = json.loads(str(row[4])), json.loads(str(row[5]))
    if not set(write_set).isdisjoint(delete_set):
        raise op_log_db.OpLogIntegrityError("Множества записи и удаления поколения черновика пересекаются.")
    return {
        "draftId": str(row[0]), "generation": int(row[1]), "manifestSha256": manifest_sha,
        "manifest": manifest, "writeSet": write_set, "deleteSet": delete_set,
        "guards": json.loads(str(row[6])), "baseVersions": json.loads(str(row[7])),
        "claimedIds": json.loads(str(row[8])), "summary": str(row[9]),
        "stagedDirRel": row[10], "createdAt": str(row[11]),
    }


def _row_to_validation(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "draftId": str(row[0]), "generation": int(row[1]), "manifestSha256": str(row[2]),
        "rulesVersion": int(row[3]), "validatedAt": str(row[4]), "ok": bool(row[5]),
        "conflicts": json.loads(str(row[6])), "warnings": json.loads(str(row[7])), "diffSummary": json.loads(str(row[8])),
    }


def _row_to_decision(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "decisionId": str(row[0]), "binding": str(row[1]), "draftId": str(row[2]), "generation": int(row[3]),
        "manifestSha256": str(row[4]), "reviewRevision": str(row[5]), "decision": str(row[6]),
        "ownerActor": str(row[7]), "interface": str(row[8]), "sessionId": row[9],
        "decidedAt": str(row[10]), "requestId": row[11], "opId": row[12], "reason": row[13],
    }


def _row_to_review_item(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "itemId": str(row[0]), "draftId": str(row[1]), "generation": int(row[2]),
        "itemKind": str(row[3]), "status": str(row[4]), "title": str(row[5]),
        "details": json.loads(str(row[6])),
        "resolution": json.loads(str(row[7])) if row[7] is not None else None,
        "updatedAt": str(row[8]),
    }


def _draft_tables_present(conn: sqlite3.Connection) -> bool:
    return all(op_log_db.table_exists(conn, tbl) for tbl in ("drafts", "generations", "validation", "decisions", "review_items"))


def create_draft(
    vault_root: Path | str, *, kind: str, actor: str, interface: str, approval_mode: str,
    intent: str = "", source_job: str | None = None, job_key: str | None = None,
    target_key: str | None = None, scope: Mapping[str, Any] | None = None,
    private: bool = False, draft_id: str | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if actor not in DRAFT_ACTORS or interface not in DRAFT_INTERFACES or approval_mode not in APPROVAL_MODES:
        raise ValueError("Некорректные параметры создания черновика.")
    if not isinstance(intent, str) or len(intent) > 500:
        raise ValueError("Поле intent должно быть строкой до 500 символов.")
    clean_id, now_str = draft_id or uuid.uuid4().hex, op_log_db.utc_now()
    scope_json = op_log_db.json_dumps(dict(scope or {}))
    with op_log_db.write_tx(vault_root, state_home=state_home, extra_statements=DRAFT_SCHEMA_STATEMENTS) as (conn, binding, _):
        conn.execute(
            "INSERT INTO drafts (draft_id,binding,kind,source_job,job_key,created_by_actor,created_by_interface,"
            "intent,target_key,scope_json,generation,status,approval_mode,private,created_at,updated_at,committed_op_id,discard_reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,0,'open',?,?,?,?,NULL,NULL)",
            (clean_id, binding, kind, source_job, job_key, actor, interface, intent, target_key, scope_json, approval_mode, int(bool(private)), now_str, now_str),
        )
        row = conn.execute(f"SELECT {_DRAFT_COLS} FROM drafts WHERE draft_id = ?", (clean_id,)).fetchone()
        assert row is not None
        return _row_to_draft(row)


def stage_generation(
    vault_root: Path | str, draft_id: str, *, expected_generation: int,
    entries: Sequence[Mapping[str, Any]], guards: Sequence[Mapping[str, Any]],
    base_versions: Mapping[str, Any], claimed_ids: Sequence[str], summary: str,
    target_key: str | None = None, scope: Mapping[str, Any] | None = None,
    private: bool = False, staged_dir_rel: str | None = None,
    review_items: Sequence[Mapping[str, Any]] = (), state_home: Path | str | None = None,
) -> dict[str, Any]:
    if type(expected_generation) is not int or expected_generation < 0:
        raise ValueError("Номер поколения черновика должен быть целым числом >= 0.")
    now_str = op_log_db.utc_now()
    with op_log_db.write_tx(vault_root, state_home=state_home, extra_statements=DRAFT_SCHEMA_STATEMENTS) as (conn, _, _):
        row = conn.execute(f"SELECT {_DRAFT_COLS} FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        if row is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        draft = _row_to_draft(row)
        if draft["status"] in TERMINAL_DRAFT_STATUSES or draft["status"] == "committing":
            raise op_log_db.OpLogConflictError(f"Нельзя изменить черновик в состоянии {draft['status']}.")
        if draft["generation"] != expected_generation:
            raise op_log_db.OpLogConflictError(f"Ожидалось поколение {expected_generation}, текущее: {draft['generation']}.")
        new_gen = expected_generation + 1

        manifest_list: list[dict[str, Any]] = []
        write_set: list[str] = []
        delete_set: list[str] = []
        for item in sorted(entries, key=lambda e: str(e["rel_path"])):
            rel_path, action = str(item["rel_path"]), str(item["action"])
            b_bytes, a_bytes = item.get("before_bytes"), item.get("after_bytes")
            b_sha = op_log_db.store_blob_in_tx(conn, b_bytes, now_str) if b_bytes is not None else None
            a_sha = op_log_db.store_blob_in_tx(conn, a_bytes, now_str) if a_bytes is not None else None
            (delete_set if action == "delete" else write_set).append(rel_path)
            manifest_list.append({
                "rel_path": rel_path, "action": action, "record_kind": item.get("record_kind"),
                "record_id": item.get("record_id"), "before_sha": b_sha, "after_sha": a_sha,
                "paired_path": item.get("paired_path"), "private": bool(item.get("private", False)),
            })
        if not set(write_set).isdisjoint(delete_set):
            raise op_log_db.OpLogConflictError("Множества записи и удаления поколения не могут пересекаться.")

        manifest_json = op_log_db.json_dumps(manifest_list)
        manifest_sha = op_log_db.sha256_bytes(manifest_json.encode("utf-8"))
        conn.execute(
            "INSERT INTO generations (draft_id,generation,manifest_sha256,manifest_json,write_set_json,delete_set_json,"
            "guards_json,base_versions_json,claimed_ids_json,summary,staged_dir_rel,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (draft_id, new_gen, manifest_sha, manifest_json, op_log_db.json_dumps(write_set),
             op_log_db.json_dumps(delete_set), op_log_db.json_dumps(list(guards)),
             op_log_db.json_dumps(dict(base_versions)), op_log_db.json_dumps(list(claimed_ids)),
             summary, staged_dir_rel, now_str),
        )
        new_scope = op_log_db.json_dumps(dict(scope)) if scope is not None else op_log_db.json_dumps(draft["scope"])
        conn.execute(
            "UPDATE drafts SET generation=?, status='open', target_key=COALESCE(?,target_key), scope_json=?, private=?, updated_at=? "
            "WHERE draft_id=? AND generation=?",
            (new_gen, target_key, new_scope, int(bool(private)), now_str, draft_id, expected_generation),
        )
        conn.execute("DELETE FROM decisions WHERE draft_id=? AND decision='approved'", (draft_id,))
        for item in review_items:
            ikind, istatus = str(item.get("item_kind", "warning")), str(item.get("status", "open"))
            if ikind not in REVIEW_ITEM_KINDS or istatus not in REVIEW_ITEM_STATUSES:
                raise ValueError("Некорректный элемент review_items.")
            conn.execute(
                "INSERT INTO review_items (item_id,draft_id,generation,item_kind,status,title,details_json,resolution_json,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (str(item.get("item_id") or uuid.uuid4().hex), draft_id, new_gen, ikind, istatus,
                 str(item["title"]), op_log_db.json_dumps(dict(item.get("details") or {})),
                 op_log_db.json_dumps(item["resolution"]) if item.get("resolution") is not None else None, now_str),
            )
    loaded = get_draft(vault_root, draft_id, generation=new_gen, state_home=state_home)
    assert loaded is not None
    return loaded


def get_draft(
    vault_root: Path | str, draft_id: str, *, generation: int | None = None,
    state_home: Path | str | None = None, allow_binding_mismatch: bool = False,
) -> dict[str, Any] | None:
    with op_log_db.read_db(vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch) as (conn, binding, _):
        if conn is None or not _draft_tables_present(conn):
            return None
        row = conn.execute(f"SELECT {_DRAFT_COLS} FROM drafts WHERE draft_id = ?", (draft_id,)).fetchone()
        if row is None:
            return None
        draft = _row_to_draft(row)
        draft["bindingMismatch"] = draft["binding"] != binding
        target_gen = draft["generation"] if generation is None else generation
        gen_data: dict[str, Any] | None = None
        val_data: dict[str, Any] | None = None
        if target_gen > 0:
            grow = conn.execute(
                "SELECT draft_id,generation,manifest_sha256,manifest_json,write_set_json,delete_set_json,"
                "guards_json,base_versions_json,claimed_ids_json,summary,staged_dir_rel,created_at "
                "FROM generations WHERE draft_id=? AND generation=?",
                (draft_id, target_gen),
            ).fetchone()
            if grow is not None:
                gen_data = _row_to_generation(grow)
            vrow = conn.execute(
                "SELECT draft_id,generation,manifest_sha256,rules_version,validated_at,ok,conflicts_json,warnings_json,diff_summary_json "
                "FROM validation WHERE draft_id=? AND generation=?",
                (draft_id, target_gen),
            ).fetchone()
            if vrow is not None:
                val_data = _row_to_validation(vrow)
        decisions = [
            _row_to_decision(dr) for dr in conn.execute(
                "SELECT decision_id,binding,draft_id,generation,manifest_sha256,review_revision,decision,"
                "owner_actor,interface,session_id,decided_at,request_id,op_id,reason "
                "FROM decisions WHERE draft_id=? ORDER BY decided_at DESC",
                (draft_id,),
            ).fetchall()
        ]
        review_items = [
            _row_to_review_item(rr) for rr in conn.execute(
                "SELECT item_id,draft_id,generation,item_kind,status,title,details_json,resolution_json,updated_at "
                "FROM review_items WHERE draft_id=? AND generation=? ORDER BY item_id ASC",
                (draft_id, target_gen),
            ).fetchall()
        ]
        inc = conn.execute(
            "SELECT op_id FROM operations WHERE draft_id=? AND status='INCOMPLETE' AND resolution IS NULL LIMIT 1",
            (draft_id,),
        ).fetchone()
        draft.update({
            "requestedGeneration": target_gen, "generationData": gen_data, "validation": val_data,
            "decisions": decisions, "reviewItems": review_items,
            "hasIncompleteOp": inc is not None, "incompleteOpId": str(inc[0]) if inc is not None else None,
        })
        return draft


def list_drafts(
    vault_root: Path | str, *, status: str | None = None, kind: str | None = None,
    limit: int = 20, offset: int = 0, state_home: Path | str | None = None, allow_binding_mismatch: bool = False,
) -> dict[str, Any]:
    if type(limit) is not int or not (1 <= limit <= 100) or type(offset) is not int or offset < 0:
        raise ValueError("Параметры limit (1..100) и offset (>=0) должны быть целыми числами.")
    if status is not None and status not in DRAFT_STATUSES:
        raise ValueError(f"Некорректный статус черновика: {status}")
    with op_log_db.read_db(vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch) as (conn, binding, _):
        if conn is None or not _draft_tables_present(conn):
            return {"items": [], "total": 0, "truncated": False, "limit": limit, "offset": offset, "bindingMismatch": False}
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        total = int(conn.execute(f"SELECT COUNT(*) FROM drafts {where}", tuple(params)).fetchone()[0])
        rows = conn.execute(
            f"SELECT {_DRAFT_COLS} FROM drafts {where} ORDER BY updated_at DESC, draft_id ASC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        items = [_row_to_draft(r) for r in rows]
        return {
            "items": items, "total": total, "truncated": offset + len(items) < total,
            "limit": limit, "offset": offset, "bindingMismatch": meta.get("directory_binding") != binding,
        }


def read_blob(
    vault_root: Path | str, sha256: str, *, state_home: Path | str | None = None, allow_binding_mismatch: bool = False,
) -> bytes:
    with op_log_db.read_db(vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch) as (conn, _, _):
        if conn is None:
            raise op_log_db.OpLogIntegrityError("Локальная база журнала операций отсутствует.")
        return op_log_db.read_blob_verified(conn, sha256)


def record_validation(
    vault_root: Path | str, draft_id: str, *, generation: int, manifest_sha256: str,
    ok: bool, conflicts: Sequence[Mapping[str, Any]], warnings: Sequence[Mapping[str, Any]],
    diff_summary: Mapping[str, Any], rules_version: int = RULES_VERSION, state_home: Path | str | None = None,
) -> dict[str, Any]:
    now_str, new_status = op_log_db.utc_now(), "validated" if ok else "conflicted"
    with op_log_db.write_tx(vault_root, state_home=state_home, extra_statements=DRAFT_SCHEMA_STATEMENTS) as (conn, _, _):
        row = conn.execute("SELECT status, generation FROM drafts WHERE draft_id=?", (draft_id,)).fetchone()
        if row is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        cur_status, cur_gen = str(row[0]), int(row[1])
        if cur_status in TERMINAL_DRAFT_STATUSES or cur_status == "committing":
            raise op_log_db.OpLogConflictError(f"Нельзя проверять черновик в состоянии {cur_status}.")
        if cur_gen != generation or cur_gen <= 0:
            raise op_log_db.OpLogConflictError("Поколение черновика изменилось или пусто.")
        grow = conn.execute("SELECT manifest_sha256 FROM generations WHERE draft_id=? AND generation=?", (draft_id, generation)).fetchone()
        if grow is None or str(grow[0]) != manifest_sha256:
            raise op_log_db.OpLogConflictError("Манифест поколения черновика не совпадает.")
        conn.execute(
            "INSERT OR REPLACE INTO validation (draft_id,generation,manifest_sha256,rules_version,validated_at,ok,conflicts_json,warnings_json,diff_summary_json) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (draft_id, generation, manifest_sha256, rules_version, now_str, int(bool(ok)),
             op_log_db.json_dumps(list(conflicts)), op_log_db.json_dumps(list(warnings)), op_log_db.json_dumps(dict(diff_summary))),
        )
        conn.execute("UPDATE drafts SET status=?, updated_at=? WHERE draft_id=? AND generation=?", (new_status, now_str, draft_id, generation))
        if not ok:
            conn.execute("DELETE FROM decisions WHERE draft_id=? AND decision='approved'", (draft_id,))
    return {"draftId": draft_id, "generation": generation, "status": new_status, "ok": bool(ok), "validatedAt": now_str}


def resolve_review_item(
    vault_root: Path | str, draft_id: str, item_id: str, *, status: str = "resolved",
    resolution: Mapping[str, Any] | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if status not in ("resolved", "dismissed"):
        raise ValueError("Статус review_item должен быть resolved или dismissed.")
    now_str = op_log_db.utc_now()
    with op_log_db.write_tx(vault_root, state_home=state_home, extra_statements=DRAFT_SCHEMA_STATEMENTS) as (conn, _, _):
        row = conn.execute("SELECT status, generation FROM drafts WHERE draft_id=?", (draft_id,)).fetchone()
        if row is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        draft_status, active_gen = str(row[0]), int(row[1])
        if draft_status in TERMINAL_DRAFT_STATUSES or draft_status == "committing":
            raise op_log_db.OpLogConflictError(f"Нельзя менять элементы проверки в состоянии {draft_status}.")
        cur = conn.execute(
            "UPDATE review_items SET status=?, resolution_json=?, updated_at=? WHERE item_id=? AND draft_id=? AND generation=?",
            (status, op_log_db.json_dumps(dict(resolution or {})), now_str, item_id, draft_id, active_gen),
        )
        if cur.rowcount != 1:
            raise FileNotFoundError(f"Элемент проверки не найден в активном поколении: {item_id}")
        next_status = "open" if draft_status == "validated" else draft_status
        if next_status != draft_status:
            conn.execute("UPDATE drafts SET status=?, updated_at=? WHERE draft_id=?", (next_status, now_str, draft_id))
            conn.execute("DELETE FROM decisions WHERE draft_id=? AND decision='approved'", (draft_id,))
    return {"resolved": True, "draftId": draft_id, "itemId": item_id, "status": status, "draftStatus": next_status}


def discard_draft(
    vault_root: Path | str, draft_id: str, *, expected_generation: int, expected_manifest_sha256: str,
    review_revision: str, owner_actor: str, interface: str, session_id: str | None = None,
    reason: str = "", state_home: Path | str | None = None,
) -> dict[str, Any]:
    now_str = op_log_db.utc_now()
    with op_log_db.write_tx(vault_root, state_home=state_home, extra_statements=DRAFT_SCHEMA_STATEMENTS) as (conn, binding, _):
        row = conn.execute("SELECT status, generation FROM drafts WHERE draft_id=?", (draft_id,)).fetchone()
        if row is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        cur_status, cur_gen = str(row[0]), int(row[1])
        if cur_status not in ("open", "validated", "conflicted"):
            raise op_log_db.OpLogConflictError(f"Нельзя отклонить черновик в состоянии {cur_status}.")
        if cur_gen != expected_generation:
            raise op_log_db.OpLogConflictError("Поколение черновика изменилось.")
        inc = conn.execute(
            "SELECT 1 FROM operations WHERE draft_id=? AND (status='PREPARED' OR (status='INCOMPLETE' AND resolution IS NULL)) LIMIT 1",
            (draft_id,),
        ).fetchone()
        if inc is not None:
            raise op_log_db.OpLogConflictError("Черновик связан с незавершённой операцией журнала.")
        if cur_gen > 0:
            grow = conn.execute("SELECT manifest_sha256 FROM generations WHERE draft_id=? AND generation=?", (draft_id, cur_gen)).fetchone()
            if grow is None or str(grow[0]) != expected_manifest_sha256:
                raise op_log_db.OpLogConflictError("Манифест черновика изменился.")
        conn.execute(
            "INSERT INTO decisions (decision_id,binding,draft_id,generation,manifest_sha256,review_revision,decision,owner_actor,interface,session_id,decided_at,request_id,op_id,reason) "
            "VALUES (?,?,?,?,?,?,'rejected',?,?,?,?,NULL,NULL,?)",
            (uuid.uuid4().hex, binding, draft_id, cur_gen, expected_manifest_sha256, review_revision, owner_actor, interface, session_id, now_str, reason),
        )
        conn.execute(
            "UPDATE drafts SET status='discarded', discard_reason=?, updated_at=? WHERE draft_id=? AND status IN ('open','validated','conflicted')",
            (reason, now_str, draft_id),
        )
        _sync_schedule_run_discard_in_tx(conn, draft_id=draft_id, now_str=now_str, reason=reason)
    return {"discarded": True, "draftId": draft_id, "generation": cur_gen, "status": "discarded", "reason": reason}


def _sync_schedule_run_discard_in_tx(
    conn: sqlite3.Connection, *, draft_id: str, now_str: str, reason: str,
) -> None:
    if not op_log_db.table_exists(conn, "schedule_runs"):
        return
    rows = conn.execute("SELECT run_id, summary_json FROM schedule_runs WHERE draft_id=?", (draft_id,)).fetchall()
    for run_id, summary_raw in rows:
        summary = json.loads(str(summary_raw)) if summary_raw else {}
        if reason:
            summary["discardReason"] = reason
        conn.execute(
            "UPDATE schedule_runs SET status='rejected', decision_status='rejected', "
            "finished_at=COALESCE(finished_at, ?), summary_json=? WHERE run_id=? AND status IN ('running','draft_created')",
            (now_str, op_log_db.json_dumps(summary), str(run_id)),
        )


def _preserve_schedule_runs_before_prune(conn: sqlite3.Connection, draft_ids: Sequence[str]) -> None:
    if not draft_ids or not op_log_db.table_exists(conn, "schedule_runs"):
        return
    for did in draft_ids:
        drow = conn.execute(
            "SELECT status, committed_op_id, discard_reason, updated_at, job_key FROM drafts WHERE draft_id=?",
            (did,),
        ).fetchone()
        if drow is None:
            continue
        d_status, committed_op_id, discard_reason, updated_at, job_key = (
            str(drow[0]), drow[1], drow[2], str(drow[3]), drow[4],
        )
        dec_row = conn.execute(
            "SELECT decision, op_id FROM decisions WHERE draft_id=? ORDER BY decided_at DESC LIMIT 1",
            (did,),
        ).fetchone()
        dec_status = str(dec_row[0]) if dec_row is not None else ("approved" if d_status == "committed" else "rejected")
        eff_op_id = committed_op_id or (dec_row[1] if dec_row is not None else None)
        run_status = "completed" if d_status == "committed" else "rejected"
        rows = conn.execute(
            "SELECT run_id, summary_json FROM schedule_runs WHERE draft_id=? OR (? IS NOT NULL AND job_key=?)",
            (did, job_key, job_key),
        ).fetchall()
        for run_id, summary_raw in rows:
            summary = json.loads(str(summary_raw)) if summary_raw else {}
            summary["prunedDraft"] = True
            if discard_reason is not None and discard_reason != "":
                summary["discardReason"] = str(discard_reason)
            conn.execute(
                "UPDATE schedule_runs SET draft_id=COALESCE(draft_id,?), status=?, "
                "op_id=COALESCE(op_id,?), decision_status=COALESCE(decision_status,?), "
                "finished_at=COALESCE(finished_at,?), summary_json=? WHERE run_id=?",
                (did, run_status, eff_op_id, dec_status, updated_at, op_log_db.json_dumps(summary), str(run_id)),
            )


def _compute_prune_plan(
    conn: sqlite3.Connection, *, binding: str, older_than_days: int, stale_reminder_days: int, now_dt: datetime,
) -> dict[str, Any]:
    cutoff_prune = op_log_db.utc_now(now_dt - timedelta(days=older_than_days))
    cutoff_stale = op_log_db.utc_now(now_dt - timedelta(days=stale_reminder_days))
    rows = conn.execute(f"SELECT {_DRAFT_COLS} FROM drafts ORDER BY updated_at ASC, draft_id ASC").fetchall()
    blocked_ids = {
        str(r[0]) for r in conn.execute(
            "SELECT DISTINCT draft_id FROM operations WHERE draft_id IS NOT NULL AND (status='PREPARED' OR (status='INCOMPLETE' AND resolution IS NULL))"
        ).fetchall()
    }
    candidates, reminders = [], []
    for r in rows:
        draft = _row_to_draft(r)
        did = draft["draftId"]
        if did in blocked_ids:
            continue
        if draft["status"] in TERMINAL_DRAFT_STATUSES and draft["updatedAt"] < cutoff_prune:
            candidates.append(did)
        elif draft["status"] in ("open", "validated", "conflicted") and draft["updatedAt"] < cutoff_stale:
            age_days = max(0, (now_dt - op_log_db.parse_utc(draft["updatedAt"])).days)
            reminders.append({"draftId": did, "kind": draft["kind"], "status": draft["status"],
                              "generation": draft["generation"], "updatedAt": draft["updatedAt"], "ageDays": age_days})
    rev = hashlib.sha256(op_log_db.json_dumps([binding, older_than_days, candidates]).encode("utf-8")).hexdigest()
    return {
        "applied": False, "olderThanDays": older_than_days, "staleReminderDays": stale_reminder_days,
        "candidateCount": len(candidates), "candidateDraftIds": candidates, "prunedCount": 0,
        "staleReminders": reminders, "previewRevision": rev,
    }


def prune_drafts(
    vault_root: Path | str, *, older_than_days: int = 14, stale_reminder_days: int = 30,
    apply_revision: str | None = None, now: datetime | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if type(older_than_days) is not int or older_than_days < 0 or type(stale_reminder_days) is not int or stale_reminder_days < 1:
        raise ValueError("Параметры older_than_days (>=0) и stale_reminder_days (>=1) должны быть целыми числами.")
    now_dt = now or datetime.now(timezone.utc)
    if apply_revision is None:
        with op_log_db.read_db(vault_root, state_home=state_home) as (conn, binding, _):
            if conn is None or not _draft_tables_present(conn):
                return {"applied": False, "olderThanDays": older_than_days, "staleReminderDays": stale_reminder_days,
                        "candidateCount": 0, "candidateDraftIds": [], "prunedCount": 0, "staleReminders": [], "previewRevision": None}
            return _compute_prune_plan(conn, binding=binding, older_than_days=older_than_days, stale_reminder_days=stale_reminder_days, now_dt=now_dt)
    db_path = op_log_db.resolve_op_log_db_path(vault_root, state_home=state_home)
    if not db_path.exists():
        raise op_log_db.OpLogConflictError("Локальная база черновиков отсутствует.")
    with op_log_db.write_tx(vault_root, state_home=state_home, extra_statements=DRAFT_SCHEMA_STATEMENTS) as (conn, binding, _):
        plan = _compute_prune_plan(conn, binding=binding, older_than_days=older_than_days, stale_reminder_days=stale_reminder_days, now_dt=now_dt)
        if plan["previewRevision"] != apply_revision:
            raise op_log_db.OpLogConflictError("План очистки черновиков устарел. Повторите предпросмотр.")
        candidates: list[str] = plan["candidateDraftIds"]
        if candidates:
            _preserve_schedule_runs_before_prune(conn, candidates)
            conn.execute(f"DELETE FROM drafts WHERE draft_id IN ({','.join('?' for _ in candidates)})", tuple(candidates))
            keep_shas = op_log_db.draft_protected_blob_shas(conn)
            for bsha, asha in conn.execute("SELECT before_sha, after_sha FROM entries").fetchall():
                if bsha is not None:
                    keep_shas.add(str(bsha))
                if asha is not None:
                    keep_shas.add(str(asha))
            dead = sorted({str(r[0]) for r in conn.execute("SELECT sha256 FROM blobs").fetchall()} - keep_shas)
            for idx in range(0, len(dead), 500):
                batch = dead[idx:idx + 500]
                conn.execute(f"DELETE FROM blobs WHERE sha256 IN ({','.join('?' for _ in batch)})", tuple(batch))
        plan["applied"] = True
        plan["prunedCount"] = len(candidates)
        return plan


def pending_drafts_summary(vault_root: Path | str, *, state_home: Path | str | None = None) -> dict[str, Any]:
    """Read-only summary of unique active non-empty drafts for Overview attention without creating DB."""
    try:
        with op_log_db.read_db(vault_root, state_home=state_home) as (conn, _, _):
            if conn is None or not _draft_tables_present(conn):
                return {"count": 0, "conflicts": 0, "draftReadError": None, "items": []}
            rows = conn.execute(
                f"SELECT {_DRAFT_COLS} FROM drafts WHERE status IN ('open','validated','conflicted','committing') AND generation > 0 "
                "ORDER BY updated_at DESC, draft_id ASC"
            ).fetchall()
            drafts = [_row_to_draft(r) for r in rows]
            items = [
                {"draftId": d["draftId"], "kind": d["kind"], "status": d["status"], "generation": d["generation"],
                 "approvalMode": d["approvalMode"], "private": d["private"], "updatedAt": d["updatedAt"],
                 "intent": "[скрыто]" if d["private"] else d["intent"]}
                for d in drafts[:10]
            ]
            return {"count": len(drafts), "conflicts": sum(1 for d in drafts if d["status"] == "conflicted"), "draftReadError": None, "items": items}
    except (op_log_db.OpLogError, sqlite3.Error, OSError, ValueError):
        return {"count": None, "conflicts": None, "draftReadError": "Не удалось прочитать ожидающие черновики.", "items": []}
