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


# Share expiry predicates between read-only status and transactional cleanup.
_EXPIRED = "heartbeat<=?"
_ORPHAN = "session NOT IN (SELECT session FROM local_sessions)"
_OBSOLETE = "expires<=? OR " + _ORPHAN
_ABANDONED = "outcome='sent' AND " + _ORPHAN
_HISTORY = "started<=? AND outcome<>'unknown'"


def maintain_local(db: sqlite3.Connection, now: float) -> None:
    """No response after a crash is not evidence that the vault stayed unchanged."""
    db.execute("DELETE FROM local_sessions WHERE " + _EXPIRED, (now - SESSION_TTL,))
    db.execute("DELETE FROM local_confirmations WHERE " + _OBSOLETE, (now,))
    db.execute(
        """UPDATE local_operations SET ended=?, reason='unavailable',
           outcome=CASE WHEN effect='write' THEN 'unknown' ELSE 'error' END
           WHERE """ + _ABANDONED, (now,),
    )
    # Unresolved operations survive the dashboard window until an owner review.
    db.execute("DELETE FROM local_operations WHERE " + _HISTORY, (now - HISTORY,))
    db.execute("DELETE FROM local_admissions WHERE at<=?", (now - HISTORY,))


def local_current(db: sqlite3.Connection, now: float) -> bool:
    """Use a read snapshot only when maintenance would have no effect.

    A previous external profile can leave live leases and counters behind.
    In that case the shared ledger remains responsible for their expiry.
    """
    dirty = db.execute(
        f"""SELECT EXISTS(SELECT 1 FROM leases) OR EXISTS(SELECT 1 FROM traffic)
               OR EXISTS(SELECT 1 FROM events) OR EXISTS(SELECT 1 FROM breaker)
               OR EXISTS(SELECT 1 FROM local_sessions WHERE {_EXPIRED})
               OR EXISTS(SELECT 1 FROM local_confirmations WHERE {_OBSOLETE})
               OR EXISTS(SELECT 1 FROM local_operations WHERE {_ABANDONED})
               OR EXISTS(SELECT 1 FROM local_operations WHERE {_HISTORY})
               OR EXISTS(SELECT 1 FROM local_admissions WHERE at<=?)""",
        (now - SESSION_TTL, now, now - HISTORY, now - HISTORY),
    ).fetchone()
    return not dirty[0]
