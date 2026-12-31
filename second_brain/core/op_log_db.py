"""Shared SQLite connection, pragma, directory-binding, and blob primitives for op_log and draft_store."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from functools import lru_cache
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import sys
from typing import Any, Callable, Iterator, Sequence, cast

from . import storage, types  # noqa: F401  (explicit core.{storage, types} boundary)
from .fs_ops import sync_parent as sync_parent
from .primitives import (
    HEX64_RE as HEX64_RE,
    compact_json,
    sha256_bytes as sha256_bytes,
)

SCHEMA_VERSION = 1
CONNECT_TIMEOUT = 15.0
BUSY_TIMEOUT_MS = 15000

_CACHE_DIR_NAMES = frozenset({"checks", "search", "caches", "cache", ".cache"})
_CLOUD_SYNC_NAMES = frozenset(s.casefold() for s in (
    "Dropbox", "Google Drive", "My Drive", "OneDrive", "iCloud Drive", "Mobile Documents",
    "com~apple~CloudDocs", "Yandex.Disk", "Box", "Nextcloud", "ownCloud", "Syncthing",
))
REQUIRED_TABLES = frozenset({"schema_meta", "operations", "blobs", "entries", "guards", "requests"})
SCHEMA_STATEMENTS = (
    "CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE operations (op_id TEXT PRIMARY KEY, seq INTEGER NOT NULL UNIQUE, schema_version INTEGER NOT NULL DEFAULT 1,"
    "binding TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('PREPARED','COMMITTED','ABORTED','INCOMPLETE')),"
    "nonce TEXT NOT NULL UNIQUE, command TEXT NOT NULL, interface TEXT NOT NULL CHECK (interface IN ('cli','web','mcp','scheduled','python')),"
    "actor TEXT NOT NULL CHECK (actor IN ('manual','ai')), owner_confirmed INTEGER NOT NULL DEFAULT 0 CHECK (owner_confirmed IN (0,1)),"
    "target_kind TEXT NOT NULL, target_id TEXT NOT NULL, summary_json TEXT NOT NULL, private INTEGER NOT NULL DEFAULT 0 CHECK (private IN (0,1)),"
    "draft_id TEXT, generation INTEGER, undoes_op_id TEXT REFERENCES operations(op_id),"
    "resolution TEXT CHECK (resolution IS NULL OR resolution IN ('replayed','rolled_back','keep_current')),"
    "resolution_incident_id TEXT, resolution_note_json TEXT, created_at TEXT NOT NULL, committed_at TEXT)",
    "CREATE TABLE blobs (sha256 TEXT PRIMARY KEY, byte_len INTEGER NOT NULL CHECK (byte_len >= 0), content BLOB NOT NULL, created_at TEXT NOT NULL)",
    "CREATE TABLE entries (entry_id INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT NOT NULL REFERENCES operations(op_id) ON DELETE CASCADE,"
    "seq INTEGER NOT NULL, rel_path TEXT NOT NULL, record_kind TEXT, record_id TEXT, action TEXT NOT NULL CHECK (action IN ('create','update','delete')),"
    "before_sha TEXT, after_sha TEXT, paired_path TEXT,"
    "private INTEGER NOT NULL DEFAULT 0 CHECK (private IN (0,1)), UNIQUE(op_id, rel_path), UNIQUE(op_id, seq))",
    "CREATE TABLE guards (guard_id INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT NOT NULL REFERENCES operations(op_id) ON DELETE CASCADE,"
    "guard_type TEXT NOT NULL CHECK (guard_type IN ('file_sha256','file_absent','plan_state','parent_state','objective_state',"
    "'kr_metrics','remaining_open_tasks','cascade_inputs','source_revision','incoming_links_empty')),"
    "target_kind TEXT, target_id TEXT, rel_path TEXT, expected_json TEXT NOT NULL)",
    "CREATE TABLE requests (scope TEXT NOT NULL, request_id TEXT NOT NULL, request_fingerprint TEXT NOT NULL,"
    "outcome TEXT NOT NULL CHECK (outcome IN ('COMMITTED','ABORTED','INCOMPLETE','history_expired')),"
    "op_id TEXT REFERENCES operations(op_id) ON DELETE SET NULL, receipt_json TEXT NOT NULL,"
    "history_expired INTEGER NOT NULL DEFAULT 0 CHECK (history_expired IN (0,1)), created_at TEXT NOT NULL, replay_until TEXT NOT NULL, PRIMARY KEY (scope, request_id))",
    "CREATE INDEX idx_operations_seq ON operations(seq DESC)",
    "CREATE INDEX idx_operations_status ON operations(status)",
    "CREATE INDEX idx_entries_op ON entries(op_id, seq)",
    "CREATE INDEX idx_guards_op ON guards(op_id)",
    "CREATE INDEX idx_requests_replay ON requests(replay_until)",
)


class OpLogError(Exception):
    pass


class OpLogPathError(OpLogError, ValueError):
    pass


class OpLogCorruptError(OpLogError):
    pass


class OpLogBindingError(OpLogError):
    pass


class OpLogIntegrityError(OpLogError):
    pass


class OpLogConflictError(OpLogError, storage.ConflictError):
    pass


def utc_now(now: datetime | None = None) -> str:
    dt = now if now is not None else datetime.now(timezone.utc)
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_utc(stamp: str) -> datetime:
    dt = datetime.fromisoformat(stamp)
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def json_dumps(value: Any) -> str:
    return compact_json(value, sort_keys=True, allow_nan=True)


def resolve_system_cache_dir(
    root: Path,
    *subdirs: str,
    outside_error: str = "Укажите каталог кеша вне хранилища.",
) -> Path:
    """Resolve a per-vault directory inside the user's OS cache, rejecting paths inside root."""
    configured = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME")
    if configured and Path(configured).is_absolute():
        base = Path(configured)
    elif os.name == "nt":
        base = Path.home() / "AppData/Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Caches"
    else:
        base = Path.home() / ".cache"
    vault_key = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
    folder = (base / "second-brain" / Path(*subdirs) / vault_key).resolve()
    if folder == root or root in folder.parents:
        raise ValueError(outside_error)
    return folder


def validate_page_bounds(limit: int, offset: int) -> None:
    """Validate SQLite listing pagination bounds (limit in 1..100, offset >= 0)."""
    if type(limit) is not int or not (1 <= limit <= 100) or type(offset) is not int or offset < 0:
        raise ValueError("Параметры limit (1..100) и offset (>=0) должны быть целыми числами.")


def empty_page(limit: int, offset: int) -> dict[str, Any]:
    """Return a canonical empty paginated SQLite listing envelope."""
    return {
        "items": [],
        "total": 0,
        "truncated": False,
        "limit": limit,
        "offset": offset,
        "bindingMismatch": False,
    }


def is_binding_mismatch(conn: sqlite3.Connection, binding: str) -> bool:
    """Compare stored schema_meta.directory_binding against the current vault directory binding."""
    meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
    return meta.get("directory_binding") != binding


def paginated_query(
    conn: sqlite3.Connection,
    binding: str,
    *,
    table: str,
    columns: str,
    order_by: str,
    where: str = "",
    params: Sequence[Any] = (),
    limit: int,
    offset: int,
    row_mapper: Callable[[Sequence[Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Execute a counted, paginated SELECT and attach directory_binding verification."""
    mismatch = is_binding_mismatch(conn, binding)
    total = int(conn.execute(f"SELECT COUNT(*) FROM {table} {where}", tuple(params)).fetchone()[0])
    rows = conn.execute(
        f"SELECT {columns} FROM {table} {where} ORDER BY {order_by} LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    items = [row_mapper(row) for row in rows]
    return {
        "items": items,
        "total": total,
        "truncated": offset + len(items) < total,
        "limit": limit,
        "offset": offset,
        "bindingMismatch": mismatch,
    }


def gc_unreferenced_blobs(
    conn: sqlite3.Connection,
    keep_shas: set[str],
    *,
    batch_size: int = 500,
) -> int:
    """Delete unreferenced blobs in fixed-size SQLite IN(...) batches."""
    all_shas = {str(r[0]) for r in conn.execute("SELECT sha256 FROM blobs").fetchall()}
    dead_shas = sorted(all_shas - keep_shas)
    for idx in range(0, len(dead_shas), batch_size):
        batch = dead_shas[idx : idx + batch_size]
        conn.execute(f"DELETE FROM blobs WHERE sha256 IN ({','.join('?' for _ in batch)})", tuple(batch))
    return len(dead_shas)


OP_COLS = (
    "op_id, seq, schema_version, binding, status, nonce, command, interface, actor,"
    " owner_confirmed, target_kind, target_id, summary_json, private, draft_id,"
    " generation, undoes_op_id, resolution, resolution_incident_id, resolution_note_json, created_at, committed_at"
)
OP_SELECT = f"SELECT {OP_COLS} FROM operations"


def row_to_op(row: Sequence[Any]) -> dict[str, Any]:
    """Convert an operations SELECT row into its public camelCase dict."""
    return {
        "opId": str(row[0]), "seq": int(row[1]), "schemaVersion": int(row[2]), "binding": str(row[3]),
        "status": str(row[4]), "nonce": str(row[5]), "command": str(row[6]), "interface": str(row[7]),
        "actor": str(row[8]), "ownerConfirmed": bool(row[9]), "targetKind": str(row[10]),
        "targetId": str(row[11]), "summary": json.loads(str(row[12])), "private": bool(row[13]),
        "draftId": row[14], "generation": row[15], "undoesOpId": row[16], "resolution": row[17],
        "resolutionIncidentId": row[18], "resolutionNote": json.loads(str(row[19])) if row[19] is not None else None,
        "createdAt": str(row[20]), "committedAt": row[21],
    }


def hydrate_op(
    conn: sqlite3.Connection,
    row: Sequence[Any],
    *,
    include_entries: bool = True,
    include_guards: bool = True,
) -> dict[str, Any]:
    """Hydrate an operations row with its entries and guards."""
    op = row_to_op(row)
    op_id = op["opId"]
    if include_entries:
        op["entries"] = [
            {"seq": int(r[0]), "relPath": str(r[1]), "recordKind": r[2], "recordId": r[3], "action": str(r[4]),
             "beforeSha": r[5], "afterSha": r[6], "pairedPath": r[7], "private": bool(r[8])}
            for r in conn.execute(
                "SELECT seq,rel_path,record_kind,record_id,action,before_sha,after_sha,paired_path,private "
                "FROM entries WHERE op_id=? ORDER BY seq ASC",
                (op_id,),
            ).fetchall()
        ]
    if include_guards:
        op["guards"] = [
            {"guardType": str(r[0]), "targetKind": r[1], "targetId": r[2], "relPath": r[3], "expected": json.loads(str(r[4]))}
            for r in conn.execute(
                "SELECT guard_type,target_kind,target_id,rel_path,expected_json FROM guards WHERE op_id=? ORDER BY guard_id ASC",
                (op_id,),
            ).fetchall()
        ]
    return op


@lru_cache(maxsize=1)
def _volume_query() -> Callable[..., int]:
    import ctypes

    q = ctypes.CDLL(None, use_errno=True).fgetattrlist
    q.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint]
    return cast(Callable[..., int], q)


def _volume_uuid(location: Path, info: os.stat_result) -> bytes | None:
    if sys.platform != "darwin":
        return None
    import ctypes

    attributes = struct.pack("=HH5I", 5, 0, 0, 0x80000000 | 0x00040000, 0, 0, 0)
    result = ctypes.create_string_buffer(4 + 16)
    fd = os.open(location, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(info, os.fstat(fd)):
            raise OpLogBindingError("Каталог хранилища изменился во время проверки привязки.")
        if _volume_query()(fd, attributes, result, len(result), 0):
            code = ctypes.get_errno()
            if code in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.ENOSYS}:
                return None
            raise OSError(code, os.strerror(code))
    finally:
        os.close(fd)
    length, vol_uuid = struct.unpack("=I16s", result.raw)
    if length == 4:
        return None
    if length != len(result):
        raise OpLogBindingError("Некорректный UUID тома каталога хранилища.")
    return vol_uuid if any(vol_uuid) else None


def normalize_darwin_os_link(path: Path) -> Path:
    if sys.platform == "darwin":
        parts = path.parts
        if len(parts) >= 2 and parts[0] == "/" and parts[1] in ("var", "tmp", "etc"):
            top = Path("/", parts[1])
            if os.path.islink(top) and os.path.realpath(top) == f"/private/{parts[1]}":
                return Path("/private", parts[1], *parts[2:])
    return path


def check_no_symlinks(path: Path) -> None:
    cur = Path(path.anchor) if path.anchor else Path("/")
    for part in path.parts[1:] if path.anchor else path.parts:
        cur = cur / part
        if os.path.islink(cur):
            raise OpLogPathError(f"Символическая ссылка в пути журнала операций запрещена: {cur}")


def check_path_safety(candidate: Path, canon_vault: Path | None, *, allow_cache: bool) -> None:
    check_no_symlinks(candidate)
    if canon_vault is not None and (candidate == canon_vault or canon_vault in candidate.parents):
        raise OpLogPathError("Журнал операций должен храниться вне каталога хранилища.")
    for part in candidate.parts:
        cf = part.casefold()
        if cf in _CLOUD_SYNC_NAMES or cf.startswith(("onedrive - ", "google drive")):
            raise OpLogPathError(f"Журнал операций нельзя размещать в синхронизируемой папке: {part}")
        if not allow_cache and cf in _CACHE_DIR_NAMES:
            raise OpLogPathError(f"Журнал операций нельзя размещать в каталоге кеша: {part}")


def compute_directory_binding(vault_root: Path | str) -> tuple[str, str, str]:
    raw = Path(vault_root).expanduser()
    if not raw.is_absolute():
        raw = Path(os.path.abspath(os.fspath(raw)))
    norm = normalize_darwin_os_link(raw)
    check_no_symlinks(norm)
    try:
        location = norm.resolve(strict=True)
        info = location.stat()
    except OSError as error:
        raise OpLogPathError(f"Хранилище недоступно для привязки журнала: {vault_root}") from error
    if not stat.S_ISDIR(info.st_mode):
        raise OpLogPathError(f"Ожидался каталог хранилища: {vault_root}")
    vol_uuid = _volume_uuid(location, info)
    device = f"uuid={vol_uuid.hex()}" if vol_uuid else str(info.st_dev)
    loc_bytes = os.fsencode(location)
    return (
        hashlib.sha256(loc_bytes + f":{device}:{info.st_ino}".encode("ascii")).hexdigest(),
        hashlib.sha256(loc_bytes).hexdigest(),
        hashlib.sha256(loc_bytes + f":{device}".encode("ascii")).hexdigest(),
    )


def _default_state_home() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SecondBrain" / "operations"
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "SecondBrain" / "operations"
    return Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / "second-brain" / "operations"


def resolve_op_log_db_path(vault_root: Path | str, *, state_home: Path | str | None = None) -> Path:
    _, _, instance_key = compute_directory_binding(vault_root)
    canon_vault = normalize_darwin_os_link(Path(vault_root).expanduser()).resolve(strict=True)
    explicit_home = state_home is not None
    if explicit_home:
        raw_base = Path(state_home).expanduser()  # type: ignore[arg-type]
        if not raw_base.is_absolute():
            raw_base = Path(os.path.abspath(os.fspath(raw_base)))
    else:
        env_home = os.environ.get("SECOND_BRAIN_STATE_HOME")
        raw_base = Path(env_home).expanduser() if env_home else _default_state_home().expanduser()
        if not raw_base.is_absolute():
            raise OpLogPathError("Базовый каталог журнала операций должен быть абсолютным путём.")
    base_norm = normalize_darwin_os_link(raw_base)
    check_path_safety(base_norm, canon_vault, allow_cache=explicit_home)
    db_path = base_norm / instance_key / "operations.sqlite3"
    check_path_safety(db_path, canon_vault, allow_cache=explicit_home)
    return db_path


def ensure_private_dirs(db_path: Path) -> None:
    missing: list[Path] = []
    cur = db_path.parent
    while not cur.exists() and cur.parent != cur:
        missing.append(cur)
        cur = cur.parent
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
    os.chmod(db_path.parent, 0o700)


def verify_pragmas(conn: sqlite3.Connection, *, readonly: bool) -> None:
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS};")
    conn.execute("PRAGMA foreign_keys = ON;")
    fk = conn.execute("PRAGMA foreign_keys;").fetchone()
    if not fk or int(fk[0]) != 1:
        raise OpLogCorruptError("Проверка PRAGMA foreign_keys=ON не пройдена.")
    if readonly:
        conn.execute("PRAGMA query_only = ON;")
        qo = conn.execute("PRAGMA query_only;").fetchone()
        if not qo or int(qo[0]) != 1:
            raise OpLogCorruptError("Проверка PRAGMA query_only=ON не пройдена.")
    else:
        conn.execute("PRAGMA journal_mode = DELETE;")
        jm = conn.execute("PRAGMA journal_mode;").fetchone()
        if not jm or str(jm[0]).lower() != "delete":
            raise OpLogCorruptError("Проверка PRAGMA journal_mode=DELETE не пройдена.")
        conn.execute("PRAGMA synchronous = EXTRA;")
        sync = conn.execute("PRAGMA synchronous;").fetchone()
        if not sync or int(sync[0]) != 3:
            raise OpLogCorruptError("Проверка PRAGMA synchronous=EXTRA не пройдена.")


def verify_existing_db(
    conn: sqlite3.Connection,
    *,
    expected_binding: str | None,
    allow_binding_mismatch: bool,
) -> dict[str, str]:
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not REQUIRED_TABLES <= tables:
            raise OpLogCorruptError("База журнала операций повреждена или имеет неполную схему.")
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
    except sqlite3.DatabaseError as error:
        raise OpLogCorruptError("Не удалось прочитать метаданные журнала операций.") from error
    if meta.get("schema_version") != str(SCHEMA_VERSION) or "directory_binding" not in meta:
        raise OpLogCorruptError("Некорректные метаданные или версия схемы журнала операций.")
    if expected_binding is not None and meta["directory_binding"] != expected_binding and not allow_binding_mismatch:
        raise OpLogBindingError("Привязка каталога хранилища не совпадает с локальным журналом операций.")
    return meta


def _migrate_entries_drop_blob_fks(conn: sqlite3.Connection) -> None:
    """Drop legacy FK constraints on entries(before_sha, after_sha) so originals need not duplicate into blobs."""
    fks = conn.execute("PRAGMA foreign_key_list(entries);").fetchall()
    if not any(str(row[2]) == "blobs" for row in fks):
        return
    conn.execute("BEGIN IMMEDIATE;")
    try:
        conn.execute(
            "CREATE TABLE entries_new (entry_id INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT NOT NULL REFERENCES operations(op_id) ON DELETE CASCADE,"
            "seq INTEGER NOT NULL, rel_path TEXT NOT NULL, record_kind TEXT, record_id TEXT, action TEXT NOT NULL CHECK (action IN ('create','update','delete')),"
            "before_sha TEXT, after_sha TEXT, paired_path TEXT,"
            "private INTEGER NOT NULL DEFAULT 0 CHECK (private IN (0,1)), UNIQUE(op_id, rel_path), UNIQUE(op_id, seq))"
        )
        conn.execute(
            "INSERT INTO entries_new (entry_id,op_id,seq,rel_path,record_kind,record_id,action,before_sha,after_sha,paired_path,private) "
            "SELECT entry_id,op_id,seq,rel_path,record_kind,record_id,action,before_sha,after_sha,paired_path,private FROM entries"
        )
        conn.execute("DROP TABLE entries")
        conn.execute("ALTER TABLE entries_new RENAME TO entries")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_entries_op ON entries(op_id, seq)")
        conn.execute("COMMIT;")
    except BaseException:
        with suppress(sqlite3.Error):
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
        raise


def connect_op_log(
    db_path: Path,
    *,
    readonly: bool = False,
    expected_binding: str | None = None,
    vault_realpath_hash: str | None = None,
    instance_id: str | None = None,
    allow_binding_mismatch: bool = False,
    extra_statements: Sequence[str] = (),
) -> sqlite3.Connection:
    norm = normalize_darwin_os_link(Path(db_path))
    check_path_safety(norm, None, allow_cache=True)
    if readonly:
        if not norm.exists():
            raise FileNotFoundError(norm)
        if norm.is_symlink() or not norm.is_file():
            raise OpLogCorruptError(f"Некорректный файл журнала операций: {norm}")
        conn, created_new = sqlite3.connect(norm, timeout=CONNECT_TIMEOUT, isolation_level=None), False
    else:
        ensure_private_dirs(norm)
        if norm.exists():
            if norm.is_symlink() or not norm.is_file():
                raise OpLogCorruptError(f"Некорректный файл журнала операций: {norm}")
            os.chmod(norm, 0o600)
            created_new = False
        else:
            try:
                os.close(os.open(norm, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600))
                created_new = True
            except FileExistsError:
                created_new = False
            os.chmod(norm, 0o600)
        conn = sqlite3.connect(norm, timeout=CONNECT_TIMEOUT, isolation_level=None)
    try:
        verify_pragmas(conn, readonly=readonly)
        if not readonly and created_new:
            conn.execute("BEGIN IMMEDIATE;")
            for stmt in SCHEMA_STATEMENTS:
                conn.execute(stmt)
            for stmt in extra_statements:
                conn.execute(stmt)
            conn.executemany(
                "INSERT INTO schema_meta (key, value) VALUES (?, ?)",
                [
                    ("schema_version", str(SCHEMA_VERSION)),
                    ("directory_binding", expected_binding or ""),
                    ("vault_realpath_hash", vault_realpath_hash or ""),
                    ("instance_id", instance_id or ""),
                    ("created_at", utc_now()),
                ],
            )
            conn.execute("COMMIT;")
        else:
            verify_existing_db(conn, expected_binding=expected_binding, allow_binding_mismatch=allow_binding_mismatch)
            if not readonly:
                _migrate_entries_drop_blob_fks(conn)
                if extra_statements:
                    conn.execute("BEGIN IMMEDIATE;")
                    for stmt in extra_statements:
                        conn.execute(stmt)
                    conn.execute("COMMIT;")
        return conn
    except BaseException:
        with suppress(sqlite3.Error):
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
        conn.close()
        if created_new:
            with suppress(OSError):
                norm.unlink()
        raise


@contextmanager
def write_tx(
    vault_root: Path | str,
    *,
    state_home: Path | str | None = None,
    extra_statements: Sequence[str] = (),
) -> Iterator[tuple[sqlite3.Connection, str, Path]]:
    binding, rhash, ikey = compute_directory_binding(vault_root)
    db_path = resolve_op_log_db_path(vault_root, state_home=state_home)
    conn = connect_op_log(
        db_path,
        readonly=False,
        expected_binding=binding,
        vault_realpath_hash=rhash,
        instance_id=ikey,
        extra_statements=extra_statements,
    )
    try:
        conn.execute("BEGIN IMMEDIATE;")
        yield conn, binding, db_path
        conn.execute("COMMIT;")
    except BaseException:
        with suppress(sqlite3.Error):
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()


@contextmanager
def read_db(
    vault_root: Path | str,
    *,
    state_home: Path | str | None = None,
    allow_binding_mismatch: bool = False,
) -> Iterator[tuple[sqlite3.Connection | None, str, Path]]:
    binding, _, _ = compute_directory_binding(vault_root)
    db_path = resolve_op_log_db_path(vault_root, state_home=state_home)
    if not db_path.exists():
        yield None, binding, db_path
        return
    conn = connect_op_log(db_path, readonly=True, expected_binding=binding, allow_binding_mismatch=allow_binding_mismatch)
    try:
        yield conn, binding, db_path
    finally:
        conn.close()


def store_blob_in_tx(conn: sqlite3.Connection, content: bytes, created_at: str) -> str:
    raw = bytes(content)
    digest, byte_len = sha256_bytes(raw), len(raw)
    existing = conn.execute("SELECT byte_len, content FROM blobs WHERE sha256 = ?", (digest,)).fetchone()
    if existing is not None:
        ex_len, ex_content = int(existing[0]), bytes(existing[1])
        if ex_len != byte_len or len(ex_content) != ex_len or sha256_bytes(ex_content) != digest or ex_content != raw:
            raise OpLogIntegrityError(f"Контрольная сумма блоба {digest} не совпадает при повторном использовании.")
        return digest
    conn.execute(
        "INSERT INTO blobs (sha256, byte_len, content, created_at) VALUES (?, ?, ?, ?)",
        (digest, byte_len, sqlite3.Binary(raw), created_at),
    )
    return digest


def read_blob_verified(conn: sqlite3.Connection, sha256: str) -> bytes:
    if not isinstance(sha256, str) or not HEX64_RE.fullmatch(sha256):
        raise OpLogIntegrityError("Некорректный SHA-256 идентификатор блоба.")
    row = conn.execute("SELECT byte_len, content FROM blobs WHERE sha256 = ?", (sha256,)).fetchone()
    if row is None:
        raise OpLogIntegrityError(f"Отсутствует сохранённая версия файла: {sha256}")
    byte_len, raw = int(row[0]), bytes(row[1])
    if len(raw) != byte_len or sha256_bytes(raw) != sha256:
        raise OpLogIntegrityError(f"Контрольная сумма блоба {sha256} повреждена.")
    return raw


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (name,)).fetchone()
    return row is not None


def draft_protected_blob_shas(conn: sqlite3.Connection) -> set[str]:
    """Return blob SHA-256 digests referenced by non-discarded draft generations without importing draft_store."""
    if not (table_exists(conn, "drafts") and table_exists(conn, "generations")):
        return set()
    rows = conn.execute(
        "SELECT g.manifest_sha256, g.manifest_json FROM generations g "
        "JOIN drafts d ON d.draft_id = g.draft_id "
        "WHERE d.status NOT IN ('discarded', 'committed')"
    ).fetchall()
    shas: set[str] = set()
    for expected_sha, manifest_raw in rows:
        raw_str = str(manifest_raw)
        if sha256_bytes(raw_str.encode("utf-8")) != str(expected_sha):
            raise OpLogIntegrityError("Повреждена контрольная сумма манифеста поколения черновика.")
        manifest = json.loads(raw_str)
        if isinstance(manifest, list):
            for entry in manifest:
                if not isinstance(entry, dict):
                    continue
                for key in ("before_sha", "after_sha"):
                    val = entry.get(key)
                    if isinstance(val, str) and HEX64_RE.fullmatch(val):
                        shas.add(val)
    return shas
