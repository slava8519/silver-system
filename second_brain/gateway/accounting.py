"""Clock-based accounting shared by admission and profile publication."""

from __future__ import annotations

import sqlite3

WINDOW = 60
HISTORY = 86400
EVENTS = 30
UNCERTAIN_HOLD = 30
_FAILURES = 3


def record_traffic(db: sqlite3.Connection, at: float, source: str, kind: str) -> None:
    db.execute(
        """INSERT INTO traffic VALUES (?,?,?,?,?)
           ON CONFLICT(at,source) DO UPDATE SET allowed=allowed+excluded.allowed,
           denied=denied+excluded.denied, errors=errors+excluded.errors""",
        (int(at), source, kind == "allowed", kind == "denied", kind == "error"),
    )


def record_event(
    db: sqlite3.Connection, at: float, source: str, tool: str, outcome: str, reason: str, duration: int = 0
) -> None:
    db.execute("INSERT INTO events VALUES (NULL,?,?,?,?,?,?)", (at, source, tool, outcome, reason, duration))
    db.execute("DELETE FROM events WHERE seq <= (SELECT MAX(seq) FROM events) - ?", (EVENTS,))
    if outcome != "ok":
        record_traffic(db, at, source, outcome)


def close_lease(db: sqlite3.Connection, row: sqlite3.Row, now: float, outcome: str, reason: str) -> None:
    hold = max(now, row["deadline"]) + UNCERTAIN_HOLD if reason in ("timeout", "cancelled") else now
    db.execute(
        "UPDATE leases SET ended=?, outcome=?, held=? WHERE token=?",
        (now, outcome, hold, row["token"]),
    )
    duration = max(0, round((now - row["started"]) * 1000))
    record_event(db, now, row["source"], row["tool"], outcome, reason, duration)
    if outcome == "error":
        failures = db.execute(
            "SELECT count(*) FROM leases WHERE resource=? AND outcome='error' AND ended>? AND ended<=?",
            (row["resource"], now - WINDOW, now),
        ).fetchone()[0]
        if failures >= _FAILURES:
            db.execute(
                """INSERT INTO breaker VALUES (?,?)
                   ON CONFLICT(resource) DO UPDATE SET until=MAX(until, excluded.until)""",
                (row["resource"], now + WINDOW),
            )


def maintain(db: sqlite3.Connection, now: float) -> None:
    """A missing client retains capacity during a grace period, then stops holding a slot."""
    missing = db.execute("SELECT * FROM leases WHERE ended IS NULL AND deadline<=? ORDER BY deadline", (now,)).fetchall()
    for row in missing:
        close_lease(db, row, row["deadline"], "error", "timeout")
    db.execute("DELETE FROM leases WHERE ended<=? AND held<=?", (now - WINDOW, now))
    db.execute("DELETE FROM traffic WHERE at<=?", (now - HISTORY,))
    db.execute("DELETE FROM events WHERE at<=?", (now - HISTORY,))
    db.execute("DELETE FROM breaker WHERE until<=?", (now,))
