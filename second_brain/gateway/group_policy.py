"""Preserve local group charges when replacing a profile or detaching a source."""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from .accounting import WINDOW, maintain


def _upgrade(db: sqlite3.Connection, before: dict[str, str], now: float) -> None:
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='detached_groups'").fetchone():
        return
    db.execute(
        """CREATE TABLE detached_groups (
            source TEXT, resource TEXT, detached REAL NOT NULL, PRIMARY KEY(source, resource))"""
    )
    # A previous release may have removed the source while its lease was live.
    rows = db.execute("SELECT DISTINCT source, resource FROM leases").fetchall()
    db.executemany(
        "INSERT INTO detached_groups VALUES (?,?,?)",
        ((source, group, now) for source, group in rows if source not in before),
    )


def guard_group_changes(
    db: sqlite3.Connection, previous: dict[str, Any] | None, manifest: dict[str, Any],
) -> None:
    """Check inside the publication transaction, before creating the private lock."""
    now = time.time()
    maintain(db, now)
    before = {item["id"]: item["group"] for item in previous["sources"]} if previous else {}
    after = {item["id"]: item["group"] for item in manifest["sources"]}
    _upgrade(db, before, now)

    # Keep a temporary association through intermediate profiles without the source.
    # Only charges started by the time of detachment can keep it alive. This also
    # covers a cooldown triggered later when an in-flight call times out.
    db.executemany(
        "INSERT OR REPLACE INTO detached_groups VALUES (?,?,?)",
        ((source, group, now) for source, group in before.items() if after.get(source) != group),
    )
    db.execute(
        """DELETE FROM detached_groups
           WHERE NOT EXISTS (
               SELECT 1 FROM leases AS l
               WHERE l.resource=detached_groups.resource AND l.started<=detached_groups.detached
                 AND (l.started>? OR l.held>? OR
                      (l.outcome='error' AND l.ended>? AND l.resource IN (SELECT resource FROM breaker)))
           )""",
        (now - WINDOW, now, now - WINDOW),
    )
    for source, group in db.execute("SELECT source, resource FROM detached_groups"):
        if source in after and after[source] != group:
            raise ValueError("group_busy")
    db.executemany("DELETE FROM detached_groups WHERE source=?", ((source,) for source in after))
