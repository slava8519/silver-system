"""Transactional checks at queue entry and at the local transport boundary."""

from __future__ import annotations

from itertools import chain
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

from . import catalog
from .local_state import CONFIRM_TTL, LOCAL, MAX_CONFIRMATIONS, SESSION_CONFIRMATIONS, SESSION_TTL, maintain_local
from .store import binding_path, bound_manifest, transaction

_EXTENSIONS = {"initialize", "resources/list", "resources/templates/list", "resources/read", "prompts/list", "prompts/get"}
_REASONS = {
    "scope", "arguments", "schema", "policy", "cancelled", "timeout", "response_size", "upstream",
    "unavailable", "paused", "stale_profile", "queue_full", "queue_timeout", "confirmation_required",
    "conflict", "denied", "duplicate", "retry_limit", "concurrency", "confirmation_queue_full",
}
_EFFECTS = {"read", "write", "web", "extension"}
_CONCURRENCY = 4
# Disjoint from normal random hex tokens. The complete server-issued token
# must identify a live database row before any access check can succeed.
_READBACK = "readback-"


class ConfirmationRequired(ValueError):
    """A committed pending request. Only its first delivery should open a browser."""

    def __init__(self, request_id: str, *, created: bool) -> None:
        super().__init__("confirmation_required:" + request_id)
        self.request_id = request_id
        self.created = created


def _live_session(db: sqlite3.Connection, session: str, now: float) -> sqlite3.Row | None:
    row: sqlite3.Row | None = db.execute(
        "SELECT * FROM local_sessions WHERE session=? AND heartbeat>?", (session, now - SESSION_TTL),
    ).fetchone()
    return row


def _identity(db: sqlite3.Connection, session: str, manifest: dict[str, Any], now: float) -> sqlite3.Row:
    if "local" not in manifest:
        raise ValueError("stale_profile")
    row = _live_session(db, session, now)
    if (row is None or row["revision"] != manifest["revision"]
            or row["mode"] not in manifest["local"]["modes"]):
        raise ValueError("stale_profile")
    return row


def check_investigation(
    db: sqlite3.Connection, manifest: dict[str, Any], session: str | None, now: float,
) -> None:
    """Keep admission for external reads tied to a live, restricted v2 session."""
    if not session or _identity(db, session, manifest, now)["mode"] != "investigation":
        raise ValueError("scope")


def local_root(home: Path, revision: str, *, session: str = "") -> Path:
    """Return only the checked activation path, including any original symlink."""
    with transaction(home, read_only=True) as db:
        manifest = bound_manifest(db)
        if revision != manifest["revision"] or "local" not in manifest:
            raise ValueError("stale_profile")
        if session:
            _identity(db, session, manifest, time.time())
        return Path(os.fsdecode(db.execute("SELECT path FROM vault_binding WHERE singleton=1").fetchone()[0]))


def local_session_issue(home: Path, root: Path, revision: str, session: str, mode: str) -> str | None:
    """Explain a refused launch without renewing its grant or running maintenance."""
    with transaction(home, read_only=True) as db:
        manifest = bound_manifest(db)
        if (not session or binding_path(db) != root or mode not in manifest.get("local", {}).get("modes", ())
                or db.execute("SELECT 1 FROM paused WHERE source=?", (LOCAL,)).fetchone()):
            return None
        if manifest["revision"] != revision:
            return "profile_changed"
        # A rollback can restore the revision but never the original grant.
        if _live_session(db, session, time.time()) is None:
            return "session_ended"
        return None


def local_open(home: Path, revision: str, mode: str) -> str:
    """Register a process, without claiming to have verified its client application."""
    with transaction(home) as db:
        manifest = bound_manifest(db)
        if revision != manifest["revision"]:
            raise ValueError("stale_profile")
        if mode not in manifest.get("local", {}).get("modes", ()):
            raise ValueError("scope")
        now = time.time()
        maintain_local(db, now)
        session = secrets.token_hex(24)
        db.execute("INSERT INTO local_sessions VALUES (?,?,?,?)", (session, revision, mode, now))
        return session


def local_heartbeat(home: Path, session: str) -> None:
    with transaction(home) as db:
        now = time.time()
        _identity(db, session, bound_manifest(db), now)
        db.execute("UPDATE local_sessions SET heartbeat=? WHERE session=?", (now, session))


def local_close(home: Path, session: str) -> None:
    """Closing a dead session never needs access to a potentially replaced vault."""
    with transaction(home) as db:
        db.execute("DELETE FROM local_sessions WHERE session=?", (session,))
        maintain_local(db, time.time())


def local_readback(home: Path, session: str, operation: str) -> str:
    """Replace a live daily grant after a failed settlement, retaining only read access."""
    with transaction(home) as db:
        now = time.time()
        owner = _identity(db, session, bound_manifest(db), now)
        if owner["mode"] != "daily" or session.startswith(_READBACK):
            raise ValueError("scope")
        if not db.execute(
            "SELECT 1 FROM local_operations WHERE id=? AND session=? AND effect IN ('read','write') AND outcome='sent'",
            (operation, session),
        ).fetchone():
            raise ValueError("invalid_operation")
        # Revocation, unknown outcome, cancellation of confirmations and
        # issuance must be atomic, even if a profile is switched away and back.
        db.execute("DELETE FROM local_sessions WHERE session=?", (session,))
        maintain_local(db, now)
        fresh = _READBACK + secrets.token_hex(24)
        db.execute("INSERT INTO local_sessions VALUES (?,?,?,?)", (fresh, owner["revision"], "daily", now))
        return fresh


def _guard(db: sqlite3.Connection, owner: sqlite3.Row, tool: str, effect: str) -> str:
    if effect not in _EFFECTS:
        return "policy"
    if owner["session"].startswith(_READBACK) and effect != "read":
        return "scope"
    if owner["mode"] == "investigation" and (tool, effect) != ("record_get", "read"):
        return "scope"
    if effect == "extension":
        if tool not in _EXTENSIONS:
            return "scope"
    elif tool not in catalog.LOCAL_TOOLS or (effect == "web") != (tool == "open_web"):
        return "scope"
    if db.execute("SELECT 1 FROM paused WHERE source=?", (LOCAL,)).fetchone():
        return "paused"
    return ""


def _block(
    db: sqlite3.Connection, owner: sqlite3.Row, now: float, tool: str, effect: str, reason: str,
) -> None:
    # Never emit an arbitrary tool name, action or diagnostic to telemetry.
    if tool not in catalog.LOCAL_TOOLS and tool not in _EXTENSIONS:
        tool = "unknown"
    if effect not in _EFFECTS:
        effect = "unknown"
    if reason not in _REASONS:
        reason = "policy"
    db.execute(
        """INSERT INTO local_operations VALUES (?,?,?,?,?,?,'',?,?,'denied',?)""",
        (secrets.token_hex(16), owner["session"], owner["revision"], owner["mode"], tool, effect, now, now, reason),
    )


def _admission(
    db: sqlite3.Connection, session: str, now: float, binding: tuple[Path, str] | None,
) -> sqlite3.Row:
    """Check both the live directory identity and the path/revision pinned by this worker."""
    owner = _identity(db, session, bound_manifest(db), now)
    if binding is not None and (binding_path(db), owner["revision"]) != binding:
        raise ValueError("stale_profile")
    return owner


def local_check(
    home: Path, session: str, tool: str, effect: str, *, binding: tuple[Path, str] | None = None,
) -> None:
    """Preflight does not debit an operation or consume a pending confirmation."""
    with transaction(home) as db:
        now = time.time()
        owner = _admission(db, session, now, binding)
        reason = _guard(db, owner, tool, effect)
        if reason:
            _block(db, owner, now, tool, effect, reason)
        else:
            db.execute(
                "INSERT INTO local_admissions VALUES (?,?,?,?)", (now, owner["mode"], tool, effect),
            )
    if reason:
        raise ValueError(reason)


def local_reject(home: Path, session: str, tool: str, effect: str, reason: str) -> None:
    """Record a local policy or queue refusal, without forwarding a request."""
    with transaction(home) as db:
        now = time.time()
        owner = _identity(db, session, bound_manifest(db), now)
        _block(db, owner, now, tool, effect, reason)


def _confirmation(
    db: sqlite3.Connection, session: str, tool: str, digest: str, now: float,
) -> tuple[str, ConfirmationRequired | None]:
    row = db.execute(
        "SELECT id, approved FROM local_confirmations WHERE session=? AND tool=? AND digest=?",
        (session, tool, digest),
    ).fetchone()
    if row and row["approved"]:
        # This deletion and the durable send marker commit together.
        db.execute("DELETE FROM local_confirmations WHERE id=?", (row["id"],))
        return "", None
    if row:
        return "confirmation_required", ConfirmationRequired(str(row["id"]), created=False)
    # Expired requests were removed by maintain_local in this transaction.
    # Never displace a visible intent or refuse consumption of its approval.
    total, current = db.execute(
        "SELECT COUNT(*), COUNT(CASE WHEN session=? THEN 1 END) FROM local_confirmations", (session,),
    ).fetchone()
    if total >= MAX_CONFIRMATIONS or current >= SESSION_CONFIRMATIONS:
        return "confirmation_queue_full", None
    token = secrets.token_hex(12)
    db.execute("INSERT INTO local_confirmations VALUES (?,?,?,?,?,0)", (token, session, tool, digest, now + CONFIRM_TTL))
    return "confirmation_required", ConfirmationRequired(token, created=True)


def _capacity(
    db: sqlite3.Connection, session: str, fingerprint: str, effect: str, now: float,
    legacy: Iterable[str],
) -> str:
    count, current = db.execute(
        "SELECT COUNT(*), SUM(session=?) FROM local_operations WHERE outcome='sent'", (session,),
    ).fetchone()
    if count >= _CONCURRENCY or current:
        return "concurrency"
    if fingerprint:
        if effect == "write" and db.execute(
            "SELECT 1 FROM local_operations WHERE outcome IN ('sent','unknown') AND effect='write' LIMIT 1",
        ).fetchone():
            for key in chain((fingerprint,), legacy):
                if type(key) is not str or not catalog.DIGEST.fullmatch(key):
                    raise ValueError("invalid_fingerprint")
                if db.execute(
                    "SELECT 1 FROM local_operations WHERE fingerprint=? AND outcome IN ('sent','unknown')", (key,),
                ).fetchone():
                    return "duplicate"
        failures = db.execute(
            """SELECT COUNT(*) FROM local_operations
               WHERE fingerprint=? AND started>? AND outcome='error'""", (fingerprint, now - 60),
        ).fetchone()[0]
        if failures >= 2:
            return "retry_limit"
    return ""


def local_send(
    home: Path, session: str, tool: str, effect: str, *, confirmation: str = "", fingerprint: str = "",
    binding: tuple[Path, str] | None = None, legacy_fingerprints: Iterable[str] = (),
) -> str:
    """Commit an opaque receipt before transport. No retries on an uncertain write."""
    for value in (confirmation, fingerprint):
        if type(value) is not str or (value and not catalog.DIGEST.fullmatch(value)):
            raise ValueError("invalid_fingerprint")
    if confirmation and effect != "write":
        raise ValueError("policy")
    with transaction(home) as db:
        now = time.time()
        owner = _admission(db, session, now, binding)
        maintain_local(db, now)
        reason = _guard(db, owner, tool, effect) or _capacity(db, session, fingerprint, effect, now, legacy_fingerprints)
        request = None
        if not reason and confirmation:
            reason, request = _confirmation(db, session, tool, confirmation, now)
        if reason:
            _block(db, owner, now, tool, effect, reason)
        else:
            operation = secrets.token_hex(16)
            db.execute(
                """INSERT INTO local_operations VALUES (?,?,?,?,?,?,?,?,NULL,'sent','')""",
                (operation, session, owner["revision"], owner["mode"], tool, effect, fingerprint, now),
            )
            return operation
    if request is not None:
        raise request
    raise ValueError(reason)


def local_finish(home: Path, operation: str, outcome: str, reason: str = "") -> None:
    """Only a confirmed response is allowed to settle a write successfully."""
    if outcome not in ("ok", "refused", "error", "unknown") or type(operation) is not str:
        raise ValueError("invalid_operation")
    if outcome == "ok":
        reason = ""
    elif reason not in _REASONS:
        reason = "denied" if outcome == "refused" else "upstream"
    with transaction(home) as db:
        row = db.execute("SELECT effect FROM local_operations WHERE id=? AND outcome='sent'", (operation,)).fetchone()
        if row is None:
            raise ValueError("invalid_operation")
        if row["effect"] == "write" and outcome == "error":
            outcome = "unknown"
        db.execute(
            "UPDATE local_operations SET ended=?, outcome=?, reason=? WHERE id=?",
            (time.time(), outcome, reason, operation),
        )
