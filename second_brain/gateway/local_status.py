"""Public activity summaries. Approval digests and private session IDs never leave the ledger."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from .accounting import EVENTS, HISTORY
from .local_state import LOCAL, MAX_CONFIRMATIONS, maintain_local


def _time(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _event(row: sqlite3.Row) -> dict[str, Any]:
    duration = max(0, round(((row["ended"] or row["started"]) - row["started"]) * 1000))
    return {
        "time": _time(row["started"]), "tool": row["tool"], "effect": row["effect"], "mode": row["mode"],
        "durationMs": duration, "outcome": row["outcome"], "reason": row["reason"],
    }


def _operations(db: sqlite3.Connection, after: float) -> list[dict[str, Any]]:
    """One row per fixed tool, class and mode. Never materialize the full history in Python."""
    rows = db.execute(
        """WITH attempts AS (
            SELECT tool, effect, mode, started, ended, outcome FROM local_operations WHERE started>?
            UNION ALL
            SELECT tool, effect, mode, at, at, 'allowed' FROM local_admissions WHERE at>?
        ), ranked AS (
            SELECT tool, effect, mode, outcome, (ended-started)*1000 AS ms,
                   ROW_NUMBER() OVER (PARTITION BY tool, effect, mode, outcome ORDER BY ended-started) AS rank
            FROM attempts
        ), summary AS (
            SELECT tool, effect, mode,
                   SUM(outcome='allowed') AS allowed, SUM(outcome NOT IN ('allowed','denied')) AS sent,
                   SUM(outcome='ok') AS completed, SUM(outcome='denied') AS denied,
                   SUM(outcome='refused') AS refused, SUM(outcome='error') AS errors,
                   SUM(outcome='unknown') AS unknown, SUM(outcome='sent') AS pending,
                   SUM(outcome='reviewed') AS reviewed
            FROM ranked GROUP BY tool,effect,mode
        )
        SELECT s.*, CASE WHEN completed>=20 THEN MAX(0,CAST(ROUND(r.ms) AS INTEGER)) END AS p95Ms
        FROM summary AS s LEFT JOIN ranked AS r
        ON r.tool=s.tool AND r.effect=s.effect AND r.mode=s.mode AND r.outcome='ok'
            AND r.rank=(s.completed*95+99)/100
        ORDER BY s.mode,s.effect,s.tool""",
        (after, after),
    )
    return [dict(row) for row in rows]


def local_snapshot(db: sqlite3.Connection, revision: str, now: float) -> dict[str, Any]:
    """Describe usage over the last day, with live sessions only for the current snapshot."""
    maintain_local(db, now)
    sessions = dict(db.execute(
        "SELECT mode,COUNT(*) FROM local_sessions WHERE revision=? GROUP BY mode", (revision,),
    ))
    after = now - HISTORY
    events = [
        _event(row) for row in db.execute(
            "SELECT * FROM local_operations WHERE started>? ORDER BY started DESC,rowid DESC LIMIT ?", (after, EVENTS),
        )
    ]
    latest = db.execute(
        """SELECT * FROM local_operations WHERE revision=? AND outcome='ok' AND effect<>'extension'
           AND started>? ORDER BY ended DESC LIMIT 1""", (revision, after),
    ).fetchone()
    pending = [
        {"id": row["id"], "tool": row["tool"], "expires": _time(row["expires"]), "approved": bool(row["approved"])}
        for row in db.execute("SELECT id,tool,expires,approved FROM local_confirmations ORDER BY expires LIMIT ?",
                              (MAX_CONFIRMATIONS,))
    ]
    unknown = [
        {"id": row["id"], **_event(row)}
        for row in db.execute("SELECT * FROM local_operations WHERE outcome='unknown' ORDER BY started LIMIT 30")
    ]
    return {
        "paused": bool(db.execute("SELECT 1 FROM paused WHERE source=?", (LOCAL,)).fetchone()),
        "sessions": sessions, "operations": _operations(db, after), "events": events,
        "latest": _event(latest) if latest else None, "pending": pending, "unknown": unknown,
        "unresolved": db.execute("SELECT COUNT(*) FROM local_operations WHERE outcome='unknown'").fetchone()[0],
    }
