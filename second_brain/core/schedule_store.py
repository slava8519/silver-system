"""Local-only SQLite persistence for schedule run reservations and minimal egress audit logs (Stage 1A.5)."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping, Sequence
import uuid

from . import op_log_db

SCHEDULE_RUN_STATUSES = (
    "running",
    "completed",
    "skipped_duplicate",
    "refused_egress",
    "failed",
    "draft_created",
    "rejected",
)
HANDLED_RUN_STATUSES = frozenset({"completed", "draft_created", "rejected"})
RETRIABLE_RUN_STATUSES = frozenset({"refused_egress", "failed"})

SCHEDULE_SCHEMA_STATEMENTS = (
    "CREATE TABLE IF NOT EXISTS schedule_runs ("
    "run_id TEXT PRIMARY KEY, "
    "job_key TEXT NOT NULL UNIQUE, "
    "job TEXT NOT NULL, "
    "status TEXT NOT NULL CHECK (status IN ('running','completed','skipped_duplicate','refused_egress','failed','draft_created','rejected')), "
    "draft_id TEXT, "
    "op_id TEXT, "
    "decision_status TEXT, "
    "dry_run INTEGER NOT NULL DEFAULT 0 CHECK (dry_run IN (0,1)), "
    "tz_name TEXT NOT NULL, "
    "period_start TEXT NOT NULL, "
    "period_end TEXT NOT NULL, "
    "started_at TEXT NOT NULL, "
    "finished_at TEXT, "
    "summary_json TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS egress_audit ("
    "audit_id TEXT PRIMARY KEY, "
    "binding TEXT NOT NULL, "
    "policy_version INTEGER NOT NULL, "
    "target TEXT NOT NULL, "
    "timestamp TEXT NOT NULL, "
    "recipient_category TEXT NOT NULL, "
    "byte_volume INTEGER NOT NULL CHECK (byte_volume >= 0))",
    "CREATE INDEX IF NOT EXISTS idx_schedule_runs_job ON schedule_runs(job, started_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_schedule_runs_draft ON schedule_runs(draft_id)",
    "CREATE INDEX IF NOT EXISTS idx_egress_audit_ts ON egress_audit(timestamp DESC)",
)

_RUN_COLS = (
    "run_id, job_key, job, status, draft_id, op_id, decision_status, "
    "dry_run, tz_name, period_start, period_end, started_at, finished_at, summary_json"
)
_AUDIT_COLS = "audit_id, binding, policy_version, target, timestamp, recipient_category, byte_volume"


def _row_to_run(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "runId": str(row[0]),
        "jobKey": str(row[1]),
        "job": str(row[2]),
        "status": str(row[3]),
        "draftId": row[4],
        "opId": row[5],
        "decisionStatus": row[6],
        "dryRun": bool(row[7]),
        "tzName": str(row[8]),
        "periodStart": str(row[9]),
        "periodEnd": str(row[10]),
        "startedAt": str(row[11]),
        "finishedAt": row[12],
        "summary": json.loads(str(row[13])),
    }


def _row_to_audit(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "auditId": str(row[0]),
        "binding": str(row[1]),
        "policyVersion": int(row[2]),
        "target": str(row[3]),
        "timestamp": str(row[4]),
        "recipientCategory": str(row[5]),
        "byteVolume": int(row[6]),
    }


def _schedule_tables_present(conn: sqlite3.Connection) -> bool:
    return op_log_db.table_exists(conn, "schedule_runs") and op_log_db.table_exists(conn, "egress_audit")


def _enrich_linkage_in_tx(conn: sqlite3.Connection, run: dict[str, Any]) -> dict[str, Any]:
    """Attach live draft/decision/operation inspection fields when those records still exist."""
    draft_id = run.get("draftId")
    op_id = run.get("opId")
    draft_status: str | None = None
    draft_discard_reason: str | None = None
    latest_decision: str | None = None
    op_status: str | None = None

    if draft_id and op_log_db.table_exists(conn, "drafts"):
        drow = conn.execute(
            "SELECT status, committed_op_id, discard_reason FROM drafts WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()
        if drow is not None:
            draft_status = str(drow[0])
            if drow[1] and not op_id:
                op_id = str(drow[1])
            draft_discard_reason = str(drow[2]) if drow[2] is not None else None

    if draft_id and op_log_db.table_exists(conn, "decisions"):
        dec_row = conn.execute(
            "SELECT decision, op_id FROM decisions WHERE draft_id = ? ORDER BY decided_at DESC LIMIT 1",
            (draft_id,),
        ).fetchone()
        if dec_row is not None:
            latest_decision = str(dec_row[0])
            if dec_row[1] and not op_id:
                op_id = str(dec_row[1])

    if op_id and op_log_db.table_exists(conn, "operations"):
        orow = conn.execute("SELECT status FROM operations WHERE op_id = ?", (op_id,)).fetchone()
        if orow is not None:
            op_status = str(orow[0])
    elif draft_id and op_log_db.table_exists(conn, "operations"):
        orow = conn.execute(
            "SELECT op_id, status FROM operations WHERE draft_id = ? ORDER BY seq DESC LIMIT 1",
            (draft_id,),
        ).fetchone()
        if orow is not None:
            op_id = str(orow[0])
            op_status = str(orow[1])

    effective_decision = latest_decision or run.get("decisionStatus")
    if effective_decision is None and draft_status == "committed":
        effective_decision = "approved"
    elif effective_decision is None and draft_status == "discarded":
        effective_decision = "rejected"

    enriched = dict(run)
    enriched["opId"] = op_id
    enriched["decisionStatus"] = effective_decision
    enriched["draftStatus"] = draft_status
    enriched["opStatus"] = op_status
    if draft_discard_reason is not None:
        enriched["discardReason"] = draft_discard_reason
    elif isinstance(run.get("summary"), Mapping) and run["summary"].get("discardReason") is not None:
        enriched["discardReason"] = run["summary"].get("discardReason")
    return enriched


def get_schedule_run(
    vault_root: Path | str,
    job_key: str,
    *,
    state_home: Path | str | None = None,
    allow_binding_mismatch: bool = False,
) -> dict[str, Any] | None:
    """Read-only lookup of a schedule run by job_key without creating a database."""
    if not isinstance(job_key, str) or not job_key:
        raise ValueError("Укажите корректный job_key.")
    with op_log_db.read_db(
        vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch
    ) as (conn, _, _):
        if conn is None or not op_log_db.table_exists(conn, "schedule_runs"):
            return None
        row = conn.execute(f"SELECT {_RUN_COLS} FROM schedule_runs WHERE job_key = ?", (job_key,)).fetchone()
        if row is None:
            return None
        return _enrich_linkage_in_tx(conn, _row_to_run(row))


def reserve_schedule_run(
    vault_root: Path | str,
    *,
    job_key: str,
    job: str,
    tz_name: str,
    period_start: str,
    period_end: str,
    summary: Mapping[str, Any] | None = None,
    allow_reclaim_statuses: Sequence[str] = (),
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically claim job_key with status='running' in one short SQLite transaction."""
    if not isinstance(job_key, str) or not job_key.strip():
        raise ValueError("Укажите корректный job_key.")
    if not isinstance(job, str) or not job.strip():
        raise ValueError("Укажите корректное имя задания.")
    now_str = op_log_db.utc_now()
    run_id = uuid.uuid4().hex
    summary_json = op_log_db.json_dumps(dict(summary or {}))
    reclaim_set = {str(s) for s in allow_reclaim_statuses if s in RETRIABLE_RUN_STATUSES}

    with op_log_db.write_tx(
        vault_root, state_home=state_home, extra_statements=SCHEDULE_SCHEMA_STATEMENTS
    ) as (conn, _, _):
        row = conn.execute(f"SELECT {_RUN_COLS} FROM schedule_runs WHERE job_key = ?", (job_key,)).fetchone()
        if row is not None:
            existing = _enrich_linkage_in_tx(conn, _row_to_run(row))
            if existing["status"] in reclaim_set and existing.get("draftStatus") is None:
                conn.execute(
                    "UPDATE schedule_runs SET run_id=?, status='running', finished_at=NULL, started_at=?, "
                    "summary_json=? WHERE job_key=? AND status=?",
                    (run_id, now_str, summary_json, job_key, existing["status"]),
                )
                updated = conn.execute(
                    f"SELECT {_RUN_COLS} FROM schedule_runs WHERE job_key = ?", (job_key,)
                ).fetchone()
                assert updated is not None
                return {"reserved": True, "run": _row_to_run(updated)}
            return {"reserved": False, "existing": existing}

        conn.execute(
            "INSERT INTO schedule_runs (run_id,job_key,job,status,draft_id,op_id,decision_status,"
            "dry_run,tz_name,period_start,period_end,started_at,finished_at,summary_json) "
            "VALUES (?,?,?,'running',NULL,NULL,NULL,0,?,?,?,?,NULL,?)",
            (run_id, job_key, job, tz_name, period_start, period_end, now_str, summary_json),
        )
        inserted = conn.execute(f"SELECT {_RUN_COLS} FROM schedule_runs WHERE run_id = ?", (run_id,)).fetchone()
        assert inserted is not None
        return {"reserved": True, "run": _row_to_run(inserted)}


def finalize_schedule_run(
    vault_root: Path | str,
    run_id: str,
    *,
    status: str,
    draft_id: str | None = None,
    op_id: str | None = None,
    decision_status: str | None = None,
    summary: Mapping[str, Any] | None = None,
    finished_at: str | None = None,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Finalize a reserved schedule run without allowing auto-republish on timeout."""
    if status not in SCHEDULE_RUN_STATUSES or status == "running":
        raise ValueError(f"Некорректный финальный статус запуска: {status}")
    now_str = finished_at or op_log_db.utc_now()
    with op_log_db.write_tx(
        vault_root, state_home=state_home, extra_statements=SCHEDULE_SCHEMA_STATEMENTS
    ) as (conn, _, _):
        row = conn.execute(f"SELECT {_RUN_COLS} FROM schedule_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise FileNotFoundError(f"Запись запуска расписания не найдена: {run_id}")
        current = _row_to_run(row)
        merged_summary = dict(current["summary"])
        if summary is not None:
            merged_summary.update(dict(summary))
        conn.execute(
            "UPDATE schedule_runs SET status=?, draft_id=COALESCE(?,draft_id), "
            "op_id=COALESCE(?,op_id), decision_status=COALESCE(?,decision_status), "
            "finished_at=?, summary_json=? WHERE run_id=?",
            (status, draft_id, op_id, decision_status, now_str, op_log_db.json_dumps(merged_summary), run_id),
        )
        updated = conn.execute(f"SELECT {_RUN_COLS} FROM schedule_runs WHERE run_id = ?", (run_id,)).fetchone()
        assert updated is not None
        return _enrich_linkage_in_tx(conn, _row_to_run(updated))


def list_schedule_runs(
    vault_root: Path | str,
    *,
    job: str | None = None,
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
    state_home: Path | str | None = None,
    allow_binding_mismatch: bool = False,
) -> dict[str, Any]:
    """List schedule_runs records with pagination without creating a missing database."""
    if type(limit) is not int or not (1 <= limit <= 100) or type(offset) is not int or offset < 0:
        raise ValueError("Параметры limit (1..100) и offset (>=0) должны быть целыми числами.")
    if status is not None and status not in SCHEDULE_RUN_STATUSES:
        raise ValueError(f"Некорректный статус запуска: {status}")
    with op_log_db.read_db(
        vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch
    ) as (conn, binding, _):
        if conn is None or not op_log_db.table_exists(conn, "schedule_runs"):
            return {"items": [], "total": 0, "truncated": False, "limit": limit, "offset": offset, "bindingMismatch": False}
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        clauses: list[str] = []
        params: list[Any] = []
        if job is not None:
            clauses.append("job = ?")
            params.append(job)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        total = int(conn.execute(f"SELECT COUNT(*) FROM schedule_runs {where}", tuple(params)).fetchone()[0])
        rows = conn.execute(
            f"SELECT {_RUN_COLS} FROM schedule_runs {where} ORDER BY started_at DESC, run_id ASC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        items = [_enrich_linkage_in_tx(conn, _row_to_run(r)) for r in rows]
        return {
            "items": items,
            "total": total,
            "truncated": offset + len(items) < total,
            "limit": limit,
            "offset": offset,
            "bindingMismatch": meta.get("directory_binding") != binding,
        }


def record_egress_audit(
    vault_root: Path | str,
    *,
    policy_version: int,
    target: str,
    recipient_category: str,
    byte_volume: int,
    timestamp: str | None = None,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Record a minimal non-sensitive egress audit entry (zero request bodies, names, or secrets)."""
    if type(policy_version) is not int or policy_version < 1:
        raise ValueError("Версия политики egress должна быть целым числом >= 1.")
    if not isinstance(target, str) or not target.strip() or len(target) > 128:
        raise ValueError("Укажите корректное краткое имя target для аудита egress.")
    if not isinstance(recipient_category, str) or not recipient_category.strip() or len(recipient_category) > 64:
        raise ValueError("Укажите корректную категорию получателя recipient_category.")
    if type(byte_volume) is not int or byte_volume < 0:
        raise ValueError("Объём передачи byte_volume должен быть целым числом >= 0.")
    audit_id = uuid.uuid4().hex
    ts = timestamp or op_log_db.utc_now()
    with op_log_db.write_tx(
        vault_root, state_home=state_home, extra_statements=SCHEDULE_SCHEMA_STATEMENTS
    ) as (conn, binding, _):
        conn.execute(
            "INSERT INTO egress_audit (audit_id,binding,policy_version,target,timestamp,recipient_category,byte_volume) "
            "VALUES (?,?,?,?,?,?,?)",
            (audit_id, binding, policy_version, target.strip(), ts, recipient_category.strip(), byte_volume),
        )
        row = conn.execute(f"SELECT {_AUDIT_COLS} FROM egress_audit WHERE audit_id = ?", (audit_id,)).fetchone()
        assert row is not None
        return _row_to_audit(row)


def list_egress_audit(
    vault_root: Path | str,
    *,
    limit: int = 20,
    offset: int = 0,
    state_home: Path | str | None = None,
    allow_binding_mismatch: bool = False,
) -> dict[str, Any]:
    """List minimal egress audit entries without creating a missing database."""
    if type(limit) is not int or not (1 <= limit <= 100) or type(offset) is not int or offset < 0:
        raise ValueError("Параметры limit (1..100) и offset (>=0) должны быть целыми числами.")
    with op_log_db.read_db(
        vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch
    ) as (conn, binding, _):
        if conn is None or not _schedule_tables_present(conn):
            return {"items": [], "total": 0, "truncated": False, "limit": limit, "offset": offset, "bindingMismatch": False}
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        total = int(conn.execute("SELECT COUNT(*) FROM egress_audit").fetchone()[0])
        rows = conn.execute(
            f"SELECT {_AUDIT_COLS} FROM egress_audit ORDER BY timestamp DESC, audit_id ASC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        items = [_row_to_audit(r) for r in rows]
        return {
            "items": items,
            "total": total,
            "truncated": offset + len(items) < total,
            "limit": limit,
            "offset": offset,
            "bindingMismatch": meta.get("directory_binding") != binding,
        }
