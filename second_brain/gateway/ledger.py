"""Transactional local gateway admission. Every accepted attempt spends its full policy weight."""

from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import catalog
from .accounting import EVENTS as EVENTS
from .accounting import (
    UNCERTAIN_HOLD,
    WINDOW,
    close_lease,
    record_event,
    record_traffic,
)
from .accounting import maintain as maintain
from .local import check_investigation
from .store import bound_manifest, transaction

_POLICY_REASONS = {"policy", "schema", "arguments", "window", "rows", "scope", "query", "session_budget"}
_UPSTREAM_REASONS = {"upstream", "timeout", "response_size", "redaction", "schema", "cancelled"}
_ERROR = "invalid_lease"


def _lookup(
    manifest: dict[str, Any], revision: str, source: str, tool: str
) -> tuple[dict[str, Any], dict[str, Any]]:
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
    db: sqlite3.Connection, now: float, group: dict[str, Any], source: str, fingerprints: tuple[str, ...], cost: int
) -> str:
    if db.execute("SELECT 1 FROM paused WHERE source=?", (source,)).fetchone():
        return "paused"
    if db.execute("SELECT 1 FROM breaker WHERE resource=?", (group["id"],)).fetchone():
        return "cooldown"
    # All aliases of a source targeting the same operation share the retry limit.
    placeholders = ",".join("?" for _ in fingerprints)
    retries = db.execute(
        f"""SELECT count(*) FILTER(WHERE held>?) AS active,
           count(*) FILTER(WHERE outcome='error' AND ended>?) AS failures
           FROM leases WHERE source=? AND fingerprint IN ({placeholders})""",
        (now, now - WINDOW, source, *fingerprints),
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


def reserve(
    home: Path, revision: str, source: str, tool: str, fingerprint: str,
    *, legacy_fingerprints: tuple[str, ...] = (), local_session: str | None = None,
) -> str:
    """Reserve by source, upstream operation and arguments. Only the public alias is logged.

    Legacy aliases can add matches for leases created before the upgrade, never
    replace the current digest. One source has at most 64 aliases (68 SQL binds).
    """
    if type(legacy_fingerprints) is not tuple or len(legacy_fingerprints) > 64:
        raise ValueError("invalid_fingerprint")
    fingerprints = (fingerprint, *legacy_fingerprints)
    if any(type(value) is not str or not catalog.DIGEST.fullmatch(value) for value in fingerprints):
        raise ValueError("invalid_fingerprint")
    with transaction(home) as db:
        manifest = bound_manifest(db)
        group, operation = _lookup(manifest, revision, source, tool)
        now = time.time()
        if "local" in manifest:
            check_investigation(db, manifest, local_session, now)
        maintain(db, now)
        reason = _decision(db, now, group, source, fingerprints, operation["cost"])
        if reason:
            record_event(db, now, source, tool, "denied", reason)
        else:
            token = secrets.token_hex(24)
            deadline = now + operation["timeout"]
            db.execute(
                "INSERT INTO leases VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL)",
                (token, source, tool, group["id"], fingerprint, operation["cost"], now, deadline, deadline + UNCERTAIN_HOLD),
            )
            record_traffic(db, now, source, "allowed")
            return token
    # Leave the transaction first. Raising inside the context would roll back the audit entry.
    raise ValueError(reason)


def reject(home: Path, revision: str, source: str, tool: str, reason: str) -> None:
    """Record a policy refusal only for an explicitly published route."""
    with transaction(home) as db:
        try:
            _lookup(bound_manifest(db), revision, source, tool)
        except ValueError as exc:
            if str(exc) in ("unknown_tool", "stale_profile"):
                return
            raise
        now = time.time()
        maintain(db, now)
        safe_reason = reason if type(reason) is str and reason in _POLICY_REASONS else "policy"
        record_event(db, now, source, tool, "denied", safe_reason)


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
            close_lease(db, row, now, outcome, reason)
