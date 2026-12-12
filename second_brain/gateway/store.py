"""One private gateway database per home, bound by explicit publication to a single vault."""

from __future__ import annotations

import hashlib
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

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS profile (
        singleton INTEGER PRIMARY KEY CHECK (singleton=1), vault TEXT, manifest TEXT, revision TEXT)""",
    "CREATE TABLE IF NOT EXISTS paused (source TEXT PRIMARY KEY)",
    "CREATE TABLE IF NOT EXISTS breaker (resource TEXT PRIMARY KEY, until REAL NOT NULL)",
    """CREATE TABLE IF NOT EXISTS leases (
        token TEXT PRIMARY KEY, source TEXT, tool TEXT, resource TEXT, fingerprint TEXT,
        cost INTEGER, started REAL, deadline REAL, held REAL, ended REAL, outcome TEXT)""",
    "CREATE INDEX IF NOT EXISTS lease_group ON leases(resource, started)",
    "CREATE INDEX IF NOT EXISTS lease_fingerprint ON leases(source, tool, fingerprint)",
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


def vault_key(root: Path) -> str:
    location = root.resolve(strict=True)
    identity = location.stat()
    if not stat.S_ISDIR(identity.st_mode):
        raise ValueError("invalid_vault")
    data = os.fsencode(location) + f":{identity.st_dev}:{identity.st_ino}".encode("ascii")
    return hashlib.sha256(data).hexdigest()


def _check_path(path: Path, *, directory: bool) -> None:
    meta = path.lstat()
    correct_kind = stat.S_ISDIR(meta.st_mode) if directory else stat.S_ISREG(meta.st_mode)
    if not correct_kind or (not directory and meta.st_nlink != 1):
        raise PermissionError("unsafe_gateway_home")
    if os.name == "posix" and (meta.st_uid != os.getuid() or meta.st_mode & (0o022 if directory else 0o077)):
        raise PermissionError("unsafe_gateway_home")


@contextmanager
def transaction(home: Path, *, create: bool = False) -> Iterator[sqlite3.Connection]:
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
        db.execute("BEGIN IMMEDIATE")
        if create:
            for statement in _SCHEMA:
                db.execute(statement)
        yield db
        db.execute("COMMIT")


def active_revision(home: Path) -> str:
    """Look up the trusted configuration revision, independently of dashboard pause state."""
    try:
        with transaction(home) as db:
            _, _, manifest = profile(db)
            return str(manifest["revision"])
    except FileNotFoundError:
        return ""


def publish(
    home: Path, root: Path, manifest: dict[str, Any], *, expected: str | None = None,
    prepare: Callable[[], None] | None = None,
) -> None:
    """Register a sanitized manifest without clearing pause flags, in-flight work, or quota charges."""
    location = home.resolve()
    if location == root.resolve() or root.resolve() in location.parents:
        raise ValueError("gateway_home_inside_vault")
    vault = vault_key(root)
    catalog.validate(manifest)
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if expected and not (home / "gateway.sqlite3").exists():
        raise ValueError("stale_profile")
    with transaction(home, create=True) as db:
        prior = db.execute("SELECT vault, manifest FROM profile").fetchone()
        current = json.loads(prior["manifest"])["revision"] if prior else ""
        if expected is not None and current != expected:
            raise ValueError("stale_profile")
        if prior is not None:
            if prior["vault"] != vault:
                raise ValueError("different_vault")
            if current == manifest["revision"] and prior["manifest"] != payload:
                raise ValueError("revision_reused")
        # Stage a private snapshot only after the vault and revision have been checked,
        # while no other publisher can switch them under us.
        if prepare is not None:
            prepare()
        if prior is not None and prior["manifest"] == payload:
            return
        db.execute("INSERT OR REPLACE INTO profile VALUES (1, ?, ?, ?)", (vault, payload, secrets.token_hex(32)))


def profile(db: sqlite3.Connection) -> tuple[str, str, dict[str, Any]]:
    row = db.execute("SELECT vault, revision, manifest FROM profile").fetchone()
    if row is None:
        raise ValueError("not_registered")
    manifest = json.loads(row["manifest"])
    catalog.validate(manifest)
    return row["vault"], row["revision"], manifest
