"""One private gateway database per home, bound by explicit publication to a single vault."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from . import catalog
from .group_policy import guard_group_changes
from .identity import legacy_device_matches, vault_key as vault_key
from .local_state import SCHEMA, revoke_all

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS profile (
        singleton INTEGER PRIMARY KEY CHECK (singleton=1), vault TEXT, manifest TEXT, revision TEXT)""",
    """CREATE TABLE IF NOT EXISTS vault_binding (
        singleton INTEGER PRIMARY KEY CHECK (singleton=1), path BLOB NOT NULL)""",
    "CREATE TABLE IF NOT EXISTS paused (source TEXT PRIMARY KEY)",
    "CREATE TABLE IF NOT EXISTS breaker (resource TEXT PRIMARY KEY, until REAL NOT NULL)",
    """CREATE TABLE IF NOT EXISTS leases (
        token TEXT PRIMARY KEY, source TEXT, tool TEXT, resource TEXT, fingerprint TEXT,
        cost INTEGER, started REAL, deadline REAL, held REAL, ended REAL, outcome TEXT)""",
    "CREATE INDEX IF NOT EXISTS lease_group ON leases(resource, started)",
    "CREATE INDEX IF NOT EXISTS lease_target ON leases(source, fingerprint)",
    "CREATE INDEX IF NOT EXISTS lease_expiry ON leases(ended)",
    "CREATE INDEX IF NOT EXISTS lease_deadline ON leases(deadline) WHERE ended IS NULL",
    """CREATE TABLE IF NOT EXISTS traffic (
        at INTEGER NOT NULL, source TEXT NOT NULL, allowed INTEGER, denied INTEGER, errors INTEGER,
        PRIMARY KEY(at,source))""",
    """CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY, at REAL, source TEXT, tool TEXT, outcome TEXT, reason TEXT, duration INTEGER)""",
)


def default_home() -> Path:
    location = os.environ.get("SECOND_BRAIN_GATEWAY_HOME")
    return Path(location).expanduser() if location else Path.home() / ".local/state/second-brain/gateway"


def _check_path(path: Path, *, directory: bool) -> None:
    meta = path.lstat()
    correct_kind = stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode)
    if not correct_kind or (not directory and meta.st_nlink != 1):
        raise PermissionError("unsafe_gateway_home")
    if os.name == "posix" and (meta.st_uid != os.getuid() or meta.st_mode & 0o077):
        raise PermissionError("unsafe_gateway_home")


@contextmanager
def transaction(home: Path, *, create: bool = False, read_only: bool = False) -> Iterator[sqlite3.Connection]:
    """Serialize admission and accounting across processes; never auto-create from a web read."""
    folder = home.absolute()
    path = folder / "gateway.sqlite3"
    if create:
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    _check_path(folder, directory=True)
    if create:
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, mode=0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
    _check_path(path, directory=False)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema = OFF")
        if read_only:
            db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN DEFERRED" if read_only else "BEGIN IMMEDIATE")
        if create:
            for statement in _SCHEMA:
                db.execute(statement)
        yield db
        db.execute("COMMIT")


def binding_path(db: sqlite3.Connection) -> Path | None:
    """Older profiles have only a digest. Never guess which directory they refer to."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vault_binding'").fetchone():
        return None
    row = db.execute("SELECT path FROM vault_binding WHERE singleton=1").fetchone()
    if row is None:
        return None
    try:
        path = Path(os.fsdecode(row["path"]))
        return path if path.is_absolute() else None
    except (TypeError, ValueError):
        return None


def binding_current(db: sqlite3.Connection, vault: str) -> bool:
    try:
        path = binding_path(db)
        return path is not None and vault_key(path) == vault
    except (OSError, RuntimeError, TypeError, ValueError):
        return False


def device_upgrade(db: sqlite3.Connection, root: Path, stored: str, previous_device: int | None) -> bool:
    return binding_path(db) == root.absolute() and legacy_device_matches(root, stored, previous_device)


def bound_manifest(db: sqlite3.Connection) -> dict[str, Any]:
    """Validate the live directory inside the same transaction as admission."""
    vault, _, manifest = profile(db)
    if "local" in manifest and set(manifest["local"]["tools"]) != catalog.LOCAL_TOOLS:
        raise ValueError("stale_profile")
    if not binding_current(db, vault):
        raise ValueError("stale_profile")
    return manifest


def active_revision(home: Path) -> str:
    """Look up the trusted configuration revision, independently of dashboard pause state."""
    try:
        with transaction(home, read_only=True) as db:
            return str(bound_manifest(db)["revision"])
    except FileNotFoundError:
        return ""


def publish(
    home: Path, root: Path, manifest: dict[str, Any], *, expected: str | None = None,
    prepare: Callable[[], None] | None = None, previous_device: int | None = None,
) -> None:
    """Register a sanitized manifest without clearing pause flags, in-flight work, or quota charges."""
    location = home.resolve()
    if location == root.resolve() or root.resolve() in location.parents:
        raise ValueError("gateway_home_inside_vault")
    # Keep the activation path private. Re-resolve it on every check so a
    # retargeted symlink is detected even if the old directory still exists.
    path = root.absolute()
    vault = vault_key(path)
    catalog.validate(manifest)
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if (previous_device is not None and not expected) or (expected and not (home / "gateway.sqlite3").exists()):
        raise ValueError("stale_profile")
    with transaction(home, create=True) as db:
        prior = db.execute("SELECT vault, manifest FROM profile").fetchone()
        previous = json.loads(prior["manifest"]) if prior else None
        current = previous["revision"] if previous else ""
        if expected is not None and current != expected:
            raise ValueError("stale_profile")
        upgrading = prior is not None and prior["vault"] != vault
        if previous_device is not None and not upgrading:
            raise ValueError("different_vault")
        if prior is not None:
            if upgrading and not (expected and device_upgrade(db, path, prior["vault"], previous_device)):
                raise ValueError("different_vault")
            if current == manifest["revision"] and prior["manifest"] != payload:
                raise ValueError("revision_reused")
        unchanged = prior is not None and not upgrading and prior["manifest"] == payload
        binding = db.execute("SELECT path FROM vault_binding WHERE singleton=1").fetchone()
        same_path = binding is not None and binding["path"] == os.fsencode(path)
        if not unchanged:
            guard_group_changes(db, previous, manifest)
        # Stage a private snapshot only after the vault and revision have been checked,
        # while no other publisher can switch them under us.
        if prepare is not None:
            prepare()
        if vault_key(path) != vault:
            raise ValueError("stale_profile")
        if unchanged and same_path:
            return
        if not same_path:
            db.execute("INSERT OR REPLACE INTO vault_binding VALUES (1, ?)", (os.fsencode(path),))
        if "local" in manifest:
            for statement in SCHEMA:
                db.execute(statement)
        if previous and "local" in previous:
            revoke_all(db)
        if unchanged:
            return
        db.execute("INSERT OR REPLACE INTO profile VALUES (1, ?, ?, ?)", (vault, payload, secrets.token_hex(32)))


def profile(db: sqlite3.Connection) -> tuple[str, str, dict[str, Any]]:
    row = db.execute("SELECT vault, revision, manifest FROM profile").fetchone()
    if row is None:
        raise ValueError("not_registered")
    manifest = json.loads(row["manifest"])
    catalog.validate(manifest, stored=True)
    return row["vault"], row["revision"], manifest
