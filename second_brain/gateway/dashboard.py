"""Local gateway management. Reading the dashboard never launches MCP servers."""

from __future__ import annotations

import math
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..core.api import ConflictError
from . import catalog, ledger
from .local_state import LOCAL, maintain_local, local_current
from .local_status import local_snapshot
from .store import binding_current, device_upgrade, profile, transaction, vault_key

_CONFLICT = "Настройки подключений изменились или недоступны. Обновите список."
_INVALID = "Проверьте источник, состояние и версию подключений."


def _snapshot(
    db: sqlite3.Connection, manifest: dict[str, Any], revision: str, *, checked_at: float | None = None,
) -> dict[str, Any]:
    now = time.time() if checked_at is None else checked_at
    if checked_at is None:
        ledger.maintain(db, now)
        if "local" in manifest:
            maintain_local(db, now)
    paused = {row["source"] for row in db.execute("SELECT source FROM paused")}
    cooldown = {row["resource"]: math.ceil(row["until"] - now) for row in db.execute("SELECT * FROM breaker")}
    counts = {
        row["source"]: dict(row)
        for row in db.execute(
            """SELECT source, SUM(allowed) AS allowed, SUM(denied) AS denied, SUM(errors) AS errors
               FROM traffic GROUP BY source"""
        )
    }
    active = dict(db.execute("SELECT source, count(*) FROM leases WHERE held>? GROUP BY source", (now,)))
    for source in manifest["sources"]:
        name = source["id"]
        totals = counts.get(name, {})
        source.update(
            paused=name in paused,
            cooldown=cooldown.get(source["group"], 0),
            allowed=totals.get("allowed", 0), denied=totals.get("denied", 0), errors=totals.get("errors", 0),
            active=active.get(name, 0),
        )
    for group in manifest["groups"]:
        group.update(ledger.usage(db, group["id"], now))
    if "local" in manifest:
        manifest["local"].update(local_snapshot(db, manifest["revision"], now))
    events = [
        {
            "time": datetime.fromtimestamp(row["at"], timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "source": row["source"], "tool": row["tool"], "outcome": row["outcome"],
            "reason": row["reason"], "durationMs": row["duration"],
        }
        for row in db.execute("SELECT * FROM events ORDER BY at DESC, seq DESC LIMIT ?", (ledger.EVENTS,))
    ]
    return {**manifest, "configured": True, "revision": revision, "events": events}


def status(
    home: Path, root: Path, *, include_active: bool = False, include_binding: bool = False,
    previous_device: int | None = None,
) -> dict[str, Any]:
    """Keep the CLI's lock digest and the dashboard state in one vault-scoped snapshot."""
    try:
        # Pure daily reads usually need no cleanup. If maintenance is due,
        # recheck the profile and binding inside the new write transaction.
        for read_only in (True, False):
            with transaction(home, read_only=read_only) as db:
                vault, revision, manifest = profile(db)
                current = previous_device is None and vault == vault_key(root)
                if not current and not (include_active and device_upgrade(db, root, vault, previous_device)):
                    return {"configured": False}
                bound = current and binding_current(db, vault)
                if not bound and not include_active:
                    return {"configured": False, **({"bindingRequired": True} if include_binding else {})}
                now = time.time()
                if read_only and ("local" not in manifest or manifest["sources"] or not local_current(db, now)):
                    continue
                report = _snapshot(db, manifest, revision, checked_at=now if read_only else None)
                if include_active:
                    report["active"] = manifest["revision"]
                    if not bound:
                        report["bindingRequired"] = True
                return report
    except FileNotFoundError:
        pass
    return {"configured": False}


def pause(home: Path, root: Path, source: str, paused: bool, revision: str) -> dict[str, Any]:
    """Compare-and-set the admission gate. Existing work keeps its lease and budget."""
    if type(source) is not str or type(paused) is not bool or type(revision) is not str:
        raise ValueError(_INVALID)
    try:
        with transaction(home) as db:
            vault, current, manifest = profile(db)
            if vault != vault_key(root) or current != revision or not binding_current(db, vault):
                raise ConflictError(_CONFLICT)
            local = "local" in manifest and source == LOCAL
            if not local and not any(item["id"] == source for item in manifest["sources"]):
                raise ValueError(_INVALID)
            if paused:
                db.execute("INSERT OR IGNORE INTO paused VALUES (?)", (source,))
                if local:
                    db.execute("DELETE FROM local_confirmations")
            else:
                db.execute("DELETE FROM paused WHERE source=?", (source,))
            updated = secrets.token_hex(32)
            db.execute("UPDATE profile SET revision=?", (updated,))
            return _snapshot(db, manifest, updated)
    except FileNotFoundError as exc:
        raise ConflictError(_CONFLICT) from exc


def review(
    home: Path, root: Path, revision: str, operation: str, *, confirmation: str | None = None,
) -> dict[str, Any]:
    """Approve one exact intent or acknowledge reconciliation, without running a vault operation."""
    if (type(operation) is not str or type(revision) is not str
            or (confirmation is not None
                and (type(confirmation) is not str or not catalog.DIGEST.fullmatch(confirmation)))):
        raise ValueError(_INVALID)
    try:
        with transaction(home) as db:
            vault, current, manifest = profile(db)
            if (vault != vault_key(root) or current != revision or "local" not in manifest
                    or not binding_current(db, vault)):
                raise ConflictError(_CONFLICT)
            maintain_local(db, time.time())
            if confirmation is not None:
                updated = db.execute(
                    """UPDATE local_confirmations SET approved=1
                       WHERE id=? AND digest=? AND approved=0 AND NOT EXISTS
                       (SELECT 1 FROM paused WHERE source=?)""", (operation, confirmation, LOCAL),
                )
            else:
                updated = db.execute(
                    "UPDATE local_operations SET outcome='reviewed' WHERE id=? AND outcome='unknown'", (operation,),
                )
            if updated.rowcount != 1:
                raise ConflictError(_CONFLICT)
            state = secrets.token_hex(32)
            db.execute("UPDATE profile SET revision=?", (state,))
            return _snapshot(db, manifest, state)
    except FileNotFoundError as exc:
        raise ConflictError(_CONFLICT) from exc
