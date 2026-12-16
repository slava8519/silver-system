"""Private state for daily operations. Separate from externally metered leases."""

from __future__ import annotations

import sqlite3

from .accounting import HISTORY

SESSION_TTL = 90
CONFIRM_TTL = 300
MAX_CONFIRMATIONS = 30
SESSION_CONFIRMATIONS = 10
LOCAL = "@local"
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS local_sessions (
        session TEXT PRIMARY KEY, revision TEXT NOT NULL, mode TEXT NOT NULL, heartbeat REAL NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS local_admissions (at REAL, mode TEXT, tool TEXT, effect TEXT)",
    "CREATE INDEX IF NOT EXISTS local_admit_at ON local_admissions(at)",
    """CREATE TABLE IF NOT EXISTS local_operations (
        id TEXT PRIMARY KEY, session TEXT NOT NULL, revision TEXT NOT NULL, mode TEXT NOT NULL,
        tool TEXT NOT NULL, effect TEXT NOT NULL, fingerprint TEXT NOT NULL,
        started REAL NOT NULL, ended REAL, outcome TEXT NOT NULL, reason TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS local_at ON local_operations(started)",
    "CREATE INDEX IF NOT EXISTS local_outcome ON local_operations(outcome,started)",
    "CREATE INDEX IF NOT EXISTS local_repeat ON local_operations(fingerprint,started) WHERE fingerprint<>''",
    """CREATE TABLE IF NOT EXISTS local_confirmations (
        id TEXT PRIMARY KEY, session TEXT NOT NULL, tool TEXT NOT NULL, digest TEXT NOT NULL,
        expires REAL NOT NULL, approved INTEGER NOT NULL, UNIQUE(session,tool,digest))""",
)


def revoke_all(db: sqlite3.Connection) -> None:
    """Do not let sessions survive A → B → A, even between two heartbeats."""
    db.execute("DELETE FROM local_sessions")
    db.execute("DELETE FROM local_confirmations")


def maintain_local(db: sqlite3.Connection, now: float) -> None:
    """No response after a crash is not evidence that the vault stayed unchanged."""
    db.execute("DELETE FROM local_sessions WHERE heartbeat<=?", (now - SESSION_TTL,))
    db.execute(
        """DELETE FROM local_confirmations WHERE expires<=?
           OR session NOT IN (SELECT session FROM local_sessions)""",
        (now,),
    )
    db.execute(
        """UPDATE local_operations SET ended=?, reason='unavailable',
           outcome=CASE WHEN effect='write' THEN 'unknown' ELSE 'error' END
           WHERE outcome='sent' AND session NOT IN (SELECT session FROM local_sessions)""",
        (now,),
    )
    # Unresolved operations survive the dashboard window until an owner review.
    db.execute("DELETE FROM local_operations WHERE started<=? AND outcome<>'unknown'", (now - HISTORY,))
    db.execute("DELETE FROM local_admissions WHERE at<=?", (now - HISTORY,))
