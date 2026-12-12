"""Transactional local gateway admission. Every accepted attempt spends its full policy weight."""

from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import catalog
from .store import profile, transaction

WINDOW = 60
HISTORY = 86400
EVENTS = 30
UNCERTAIN_HOLD = 30
_FAILURES = 3
_POLICY_REASONS = {"policy", "schema", "arguments", "window", "rows", "scope", "query", "session_budget"}
_UPSTREAM_REASONS = {"upstream", "timeout", "response_size", "redaction", "schema", "cancelled"}
_ERROR = "invalid_lease"


def _traffic(db: sqlite3.Connection, at: float, source: str, kind: str) -> None:
    db.execute(
        """INSERT INTO traffic VALUES (?,?,?,?,?)
           ON CONFLICT(at,source) DO UPDATE SET allowed=allowed+excluded.allowed,
           denied=denied+excluded.denied, errors=errors+excluded.errors""",
        (int(at), source, kind == "allowed", kind == "denied", kind == "error"),
    )


def _event(
    db: sqlite3.Connection, at: float, source: str, tool: str, outcome: str, reason: str, duration: int = 0
) -> None:
    db.execute("INSERT INTO events VALUES (NULL,?,?,?,?,?,?)", (at, source, tool, outcome, reason, duration))
    db.execute("DELETE FROM events WHERE seq <= (SELECT MAX(seq) FROM events) - ?", (EVENTS,))
    if outcome != "ok":
        _traffic(db, at, source, outcome)


def _close(db: sqlite3.Connection, row: sqlite3.Row, now: float, outcome: str, reason: str) -> None:
    hold = max(now, row["deadline"]) + UNCERTAIN_HOLD if reason in ("timeout", "cancelled") else now
    db.execute(
        "UPDATE leases SET ended=?, outcome=?, held=? WHERE token=?",
        (now, outcome, hold, row["token"]),
    )
    duration = max(0, round((now - row["started"]) * 1000))
    _event(db, now, row["source"], row["tool"], outcome, reason, duration)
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
        _close(db, row, row["deadline"], "error", "timeout")
    db.execute("DELETE FROM leases WHERE ended<=? AND held<=?", (now - WINDOW, now))
    db.execute("DELETE FROM traffic WHERE at<=?", (now - HISTORY,))
    db.execute("DELETE FROM events WHERE at<=?", (now - HISTORY,))
    db.execute("DELETE FROM breaker WHERE until<=?", (now,))


def _lookup(
    db: sqlite3.Connection, revision: str, source: str, tool: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    _, _, manifest = profile(db)
    if manifest["revision"] != revision:
        raise ValueError("stale_profile")
    for item in manifest["sources"]:
        if source == item["id"]:
            for operation in item["tools"]:
                if tool == operation["name"]:
                    group = next(group for group in manifest["groups"] if group["id"] == item["group"])
                    return group, operation
    raise ValueError("unknown_tool")


def usage(db: sqlite3.Connection, group: str, now: float) -> dict[str, int]:
    row = db.execute(
        """SELECT count(*) FILTER(WHERE held>?) AS active,
           count(*) FILTER(WHERE started>?) AS calls,
           coalesce(sum(cost) FILTER(WHERE started>?),0) AS units
           FROM leases WHERE resource=?""",
        (now, now - WINDOW, now - WINDOW, group),
    ).fetchone()
    return dict(row)


def _decision(
    db: sqlite3.Connection, now: float, group: dict[str, Any], source: str, tool: str, digest: str, cost: int
) -> str:
    if db.execute("SELECT 1 FROM paused WHERE source=?", (source,)).fetchone():
        return "paused"
    if db.execute("SELECT 1 FROM breaker WHERE resource=?", (group["id"],)).fetchone():
        return "cooldown"
    retries = db.execute(
        """SELECT count(*) FILTER(WHERE held>?) AS active,
           count(*) FILTER(WHERE outcome='error' AND ended>?) AS failures
           FROM leases WHERE source=? AND tool=? AND fingerprint=?""",
        (now, now - WINDOW, source, tool, digest),
    ).fetchone()
    if retries["active"]:
        return "duplicate"
    if retries["failures"] >= 2:
        return "retry_limit"
    used = usage(db, group["id"], now)
    if used["active"] >= group["concurrency"]:
        return "concurrency"
    if used["calls"] >= group["perMinute"]:
        return "rate"
    if used["units"] + cost > group["unitsPerMinute"]:
        return "budget"
    return ""


def reserve(home: Path, revision: str, source: str, tool: str, fingerprint: str) -> str:
    """Return a lease before forwarding, or persist the reason and refuse this request."""
    if type(fingerprint) is not str or not catalog.DIGEST.fullmatch(fingerprint):
        raise ValueError("invalid_fingerprint")
    with transaction(home) as db:
        group, operation = _lookup(db, revision, source, tool)
        now = time.time()
        maintain(db, now)
        reason = _decision(db, now, group, source, tool, fingerprint, operation["cost"])
        if reason:
            _event(db, now, source, tool, "denied", reason)
        else:
            token = secrets.token_hex(24)
            deadline = now + operation["timeout"]
            db.execute(
                "INSERT INTO leases VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL)",
                (token, source, tool, group["id"], fingerprint, operation["cost"], now, deadline, deadline + UNCERTAIN_HOLD),
            )
            _traffic(db, now, source, "allowed")
            return token
    # Leave the transaction first. Raising inside the context would roll back the audit entry.
    raise ValueError(reason)


def reject(home: Path, revision: str, source: str, tool: str, reason: str) -> None:
    """Record a policy refusal only for an explicitly published route."""
    with transaction(home) as db:
        try:
            _lookup(db, revision, source, tool)
        except ValueError as exc:
            if str(exc) in ("unknown_tool", "stale_profile"):
                return
            raise
        now = time.time()
        maintain(db, now)
        safe_reason = reason if type(reason) is str and reason in _POLICY_REASONS else "policy"
        _event(db, now, source, tool, "denied", safe_reason)


def finish(home: Path, lease: str, outcome: str, reason: str = "") -> None:
    """Settle once, without refunding failures or prematurely freeing timed-out requests."""
    if outcome not in ("ok", "error", "timeout") or type(lease) is not str:
        raise ValueError(_ERROR)
    if outcome == "timeout":
        outcome, reason = "error", "timeout"
    elif outcome == "error":
        reason = reason if type(reason) is str and reason in _UPSTREAM_REASONS else "upstream"
    else:
        reason = "cached" if reason == "cached" else ""
    with transaction(home) as db:
        now = time.time()
        maintain(db, now)
        row = db.execute("SELECT * FROM leases WHERE token=? AND ended IS NULL", (lease,)).fetchone()
        if row is not None:
            _close(db, row, now, outcome, reason)
