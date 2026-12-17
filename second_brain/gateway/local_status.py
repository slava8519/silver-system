"""Public activity summaries. Approval digests and private session IDs never leave the ledger."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from .accounting import EVENTS, HISTORY
from .local_state import LOCAL, MAX_CONFIRMATIONS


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
        """WITH totals AS (
            SELECT tool, effect, mode, outcome, COUNT(*) AS n
            FROM local_operations WHERE started>? GROUP BY tool,effect,mode,outcome
            UNION ALL
            SELECT tool, effect, mode, 'allowed', COUNT(*)
            FROM local_admissions WHERE at>? GROUP BY tool,effect,mode
        ), summary AS (
            SELECT tool, effect, mode,
                   SUM(n*(outcome='allowed')) AS allowed, SUM(n*(outcome NOT IN ('allowed','denied'))) AS sent,
                   SUM(n*(outcome='ok')) AS completed, SUM(n*(outcome='denied')) AS denied,
                   SUM(n*(outcome='refused')) AS refused, SUM(n*(outcome='error')) AS errors,
                   SUM(n*(outcome='unknown')) AS unknown, SUM(n*(outcome='sent')) AS pending,
                   SUM(n*(outcome='reviewed')) AS reviewed
            FROM totals GROUP BY tool,effect,mode
        ), ranked AS (
            SELECT tool, effect, mode, (ended-started)*1000 AS ms,
                   ROW_NUMBER() OVER (PARTITION BY tool, effect, mode ORDER BY ended-started) AS rank
            FROM local_operations WHERE started>? AND outcome='ok'
        )
        SELECT s.*, CASE WHEN completed>=20 THEN MAX(0,CAST(ROUND(r.ms) AS INTEGER)) END AS p95Ms
        FROM summary AS s LEFT JOIN ranked AS r
        ON r.tool=s.tool AND r.effect=s.effect AND r.mode=s.mode AND r.rank=(s.completed*95+99)/100
        ORDER BY s.mode,s.effect,s.tool""",
        (after, after, after),
    )
    return [dict(row) for row in rows]


def local_snapshot(db: sqlite3.Connection, revision: str, now: float) -> dict[str, Any]:
    """Describe usage over the last day, with live sessions only for the current snapshot."""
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
