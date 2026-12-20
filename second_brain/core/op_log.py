"""Local-only SQLite operation journal, verified blobs, receipts, and GC primitives."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import errno, hashlib, json, os, re, secrets, sqlite3, stat, struct, sys, uuid
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence, cast, runtime_checkable

from . import storage, types

SCHEMA_VERSION, RECEIPT_REL_DIR = 1, "Settings/State/op_receipts"
OP_STATUSES = ("PREPARED", "COMMITTED", "ABORTED", "INCOMPLETE")
OP_INTERFACES = ("cli", "web", "mcp", "scheduled", "python")
OP_ACTORS, ENTRY_ACTIONS = ("manual", "ai"), ("create", "update", "delete")
GUARD_TYPES = (
    "file_sha256", "file_absent", "plan_state", "parent_state", "objective_state",
    "kr_metrics", "remaining_open_tasks", "cascade_inputs", "source_revision", "incoming_links_empty",
)
OP_RESOLUTIONS = ("replayed", "rolled_back", "keep_current")
DEFAULT_REPLAY_DAYS, DEFAULT_KEEP_COUNT, DEFAULT_KEEP_DAYS = 90, 200, 30
DEFAULT_MAX_OPERATIONS, DEFAULT_MAX_BYTES = 2000, 128 * 1024 * 1024
_CONNECT_TIMEOUT, _BUSY_TIMEOUT_MS = 15.0, 15000
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_CACHE_DIR_NAMES = frozenset({"checks", "search", "caches", "cache", ".cache"})
_CLOUD_SYNC_NAMES = frozenset(s.casefold() for s in (
    "Dropbox", "Google Drive", "My Drive", "OneDrive", "iCloud Drive", "Mobile Documents",
    "com~apple~CloudDocs", "Yandex.Disk", "Box", "Nextcloud", "ownCloud", "Syncthing",
))
_REQUIRED_TABLES = frozenset({"schema_meta", "operations", "blobs", "entries", "guards", "requests"})
_SCHEMA_STATEMENTS = (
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
    "before_sha TEXT REFERENCES blobs(sha256), after_sha TEXT REFERENCES blobs(sha256), paired_path TEXT,"
    "private INTEGER NOT NULL DEFAULT 0 CHECK (private IN (0,1)), UNIQUE(op_id, rel_path), UNIQUE(op_id, seq))",
    "CREATE TABLE guards (guard_id INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT NOT NULL REFERENCES operations(op_id) ON DELETE CASCADE,"
    "guard_type TEXT NOT NULL CHECK (guard_type IN ('file_sha256','file_absent','plan_state','parent_state','objective_state',"
    "'kr_metrics','remaining_open_tasks','cascade_inputs','source_revision','incoming_links_empty')),"
    "target_kind TEXT, target_id TEXT, rel_path TEXT, expected_json TEXT NOT NULL)",
    "CREATE TABLE requests (scope TEXT NOT NULL, request_id TEXT NOT NULL, request_fingerprint TEXT NOT NULL,"
    "outcome TEXT NOT NULL CHECK (outcome IN ('COMMITTED','ABORTED','INCOMPLETE','history_expired')),"
    "op_id TEXT REFERENCES operations(op_id) ON DELETE SET NULL, receipt_json TEXT NOT NULL,"
    "history_expired INTEGER NOT NULL DEFAULT 0 CHECK (history_expired IN (0,1)), created_at TEXT NOT NULL, replay_until TEXT NOT NULL, PRIMARY KEY (scope, request_id))",
    "CREATE INDEX idx_operations_seq ON operations(seq DESC)", "CREATE INDEX idx_operations_status ON operations(status)",
    "CREATE INDEX idx_entries_op ON entries(op_id, seq)", "CREATE INDEX idx_guards_op ON guards(op_id)",
    "CREATE INDEX idx_requests_replay ON requests(replay_until)",
)

class OpLogError(Exception): pass
class OpLogPathError(OpLogError, ValueError): pass
class OpLogCorruptError(OpLogError): pass
class OpLogBindingError(OpLogError): pass
class OpLogIntegrityError(OpLogError): pass
class OpLogConflictError(OpLogError, storage.ConflictError): pass

@runtime_checkable
class VisibilityPolicy(Protocol):
    def classify_operation(self, *, command: str, target_kind: str, target_id: str, entries: Sequence[Mapping[str, Any]]) -> bool: ...
    def redact_operation(self, op: Mapping[str, Any], *, include_personal: bool) -> dict[str, Any]: ...

def _utc_now(now: datetime | None = None) -> str:
    dt = now if now is not None else datetime.now(timezone.utc)
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")

def _parse_utc(stamp: str) -> datetime:
    dt = datetime.fromisoformat(stamp)
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)

def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _sync_parent(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise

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

def _normalize_darwin_os_link(path: Path) -> Path:
    if sys.platform == "darwin":
        parts = path.parts
        if len(parts) >= 2 and parts[0] == "/" and parts[1] in ("var", "tmp", "etc"):
            top = Path("/", parts[1])
            if os.path.islink(top) and os.path.realpath(top) == f"/private/{parts[1]}":
                return Path("/private", parts[1], *parts[2:])
    return path

def _check_no_symlinks(path: Path) -> None:
    cur = Path(path.anchor) if path.anchor else Path("/")
    for part in path.parts[1:] if path.anchor else path.parts:
        cur = cur / part
        if os.path.islink(cur):
            raise OpLogPathError(f"Символическая ссылка в пути журнала операций запрещена: {cur}")

def _check_path_safety(candidate: Path, canon_vault: Path | None, *, allow_cache: bool) -> None:
    _check_no_symlinks(candidate)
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
    norm = _normalize_darwin_os_link(raw)
    _check_no_symlinks(norm)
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
    canon_vault = _normalize_darwin_os_link(Path(vault_root).expanduser()).resolve(strict=True)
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
    base_norm = _normalize_darwin_os_link(raw_base)
    _check_path_safety(base_norm, canon_vault, allow_cache=explicit_home)
    db_path = base_norm / instance_key / "operations.sqlite3"
    _check_path_safety(db_path, canon_vault, allow_cache=explicit_home)
    return db_path

def _ensure_private_dirs(db_path: Path) -> None:
    missing: list[Path] = []
    cur = db_path.parent
    while not cur.exists() and cur.parent != cur:
        missing.append(cur)
        cur = cur.parent
    for d in reversed(missing):
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    os.chmod(db_path.parent, 0o700)

def _verify_pragmas(conn: sqlite3.Connection, *, readonly: bool) -> None:
    conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS};")
    conn.execute("PRAGMA foreign_keys = ON;")
    fk = conn.execute("PRAGMA foreign_keys;").fetchone()
    if not fk or int(fk[0]) != 1: raise OpLogCorruptError("Проверка PRAGMA foreign_keys=ON не пройдена.")
    if readonly:
        conn.execute("PRAGMA query_only = ON;")
        qo = conn.execute("PRAGMA query_only;").fetchone()
        if not qo or int(qo[0]) != 1: raise OpLogCorruptError("Проверка PRAGMA query_only=ON не пройдена.")
    else:
        conn.execute("PRAGMA journal_mode = DELETE;")
        jm = conn.execute("PRAGMA journal_mode;").fetchone()
        if not jm or str(jm[0]).lower() != "delete": raise OpLogCorruptError("Проверка PRAGMA journal_mode=DELETE не пройдена.")
        conn.execute("PRAGMA synchronous = EXTRA;")
        sync = conn.execute("PRAGMA synchronous;").fetchone()
        if not sync or int(sync[0]) != 3: raise OpLogCorruptError("Проверка PRAGMA synchronous=EXTRA не пройдена.")

def _verify_existing_db(conn: sqlite3.Connection, *, expected_binding: str | None, allow_binding_mismatch: bool) -> dict[str, str]:
    try:
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if not _REQUIRED_TABLES <= tables:
            raise OpLogCorruptError("База журнала операций повреждена или имеет неполную схему.")
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
    except sqlite3.DatabaseError as error:
        raise OpLogCorruptError("Не удалось прочитать метаданные журнала операций.") from error
    if meta.get("schema_version") != str(SCHEMA_VERSION) or "directory_binding" not in meta:
        raise OpLogCorruptError("Некорректные метаданные или версия схемы журнала операций.")
    if expected_binding is not None and meta["directory_binding"] != expected_binding and not allow_binding_mismatch:
        raise OpLogBindingError("Привязка каталога хранилища не совпадает с локальным журналом операций.")
    return meta

def connect_op_log(
    db_path: Path, *, readonly: bool = False, expected_binding: str | None = None,
    vault_realpath_hash: str | None = None, instance_id: str | None = None, allow_binding_mismatch: bool = False,
) -> sqlite3.Connection:
    norm = _normalize_darwin_os_link(Path(db_path))
    _check_path_safety(norm, None, allow_cache=True)
    if readonly:
        if not norm.exists(): raise FileNotFoundError(norm)
        if norm.is_symlink() or not norm.is_file(): raise OpLogCorruptError(f"Некорректный файл журнала операций: {norm}")
        conn, created_new = sqlite3.connect(norm, timeout=_CONNECT_TIMEOUT, isolation_level=None), False
    else:
        _ensure_private_dirs(norm)
        if norm.exists():
            if norm.is_symlink() or not norm.is_file(): raise OpLogCorruptError(f"Некорректный файл журнала операций: {norm}")
            os.chmod(norm, 0o600); created_new = False
        else:
            try: os.close(os.open(norm, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)); created_new = True
            except FileExistsError: created_new = False
            os.chmod(norm, 0o600)
        conn = sqlite3.connect(norm, timeout=_CONNECT_TIMEOUT, isolation_level=None)
    try:
        _verify_pragmas(conn, readonly=readonly)
        if not readonly and created_new:
            conn.execute("BEGIN IMMEDIATE;")
            for stmt in _SCHEMA_STATEMENTS: conn.execute(stmt)
            conn.executemany(
                "INSERT INTO schema_meta (key, value) VALUES (?, ?)",
                [("schema_version", str(SCHEMA_VERSION)), ("directory_binding", expected_binding or ""),
                 ("vault_realpath_hash", vault_realpath_hash or ""), ("instance_id", instance_id or ""), ("created_at", _utc_now())],
            )
            conn.execute("COMMIT;")
        else:
            _verify_existing_db(conn, expected_binding=expected_binding, allow_binding_mismatch=allow_binding_mismatch)
        return conn
    except BaseException:
        with suppress(sqlite3.Error):
            if conn.in_transaction: conn.execute("ROLLBACK;")
        conn.close()
        if created_new:
            with suppress(OSError): norm.unlink()
        raise

@contextmanager
def _write_tx(vault_root: Path | str, *, state_home: Path | str | None = None) -> Iterator[tuple[sqlite3.Connection, str, Path]]:
    binding, rhash, ikey = compute_directory_binding(vault_root)
    db_path = resolve_op_log_db_path(vault_root, state_home=state_home)
    conn = connect_op_log(db_path, readonly=False, expected_binding=binding, vault_realpath_hash=rhash, instance_id=ikey)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        yield conn, binding, db_path
        conn.execute("COMMIT;")
    except BaseException:
        with suppress(sqlite3.Error):
            if conn.in_transaction: conn.execute("ROLLBACK;")
        raise
    finally:
        conn.close()

@contextmanager
def _read_db(vault_root: Path | str, *, state_home: Path | str | None = None, allow_binding_mismatch: bool = False) -> Iterator[tuple[sqlite3.Connection | None, str, Path]]:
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

def generate_nonce() -> str: return secrets.token_hex(32)

def validate_nonce(nonce: str) -> str:
    if not isinstance(nonce, str) or not _HEX64_RE.fullmatch(nonce): raise OpLogIntegrityError("Некорректный nonce метки операции.")
    return nonce

def receipt_rel_path(nonce: str) -> str: return f"{RECEIPT_REL_DIR}/{validate_nonce(nonce)}.json"
def receipt_path(vault_root: Path | str, nonce: str) -> Path: return storage.inside_vault(Path(vault_root), receipt_rel_path(nonce))
def receipt_bytes(nonce: str) -> bytes: return json.dumps({"schema_version": SCHEMA_VERSION, "nonce": validate_nonce(nonce)}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

def parse_receipt_bytes(raw: bytes, *, expected_nonce: str | None = None) -> str:
    try: data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error: raise OpLogIntegrityError("Повреждённый JSON метки операции.") from error
    if not isinstance(data, dict) or set(data.keys()) != {"schema_version", "nonce"} or type(data.get("schema_version")) is not int or data["schema_version"] != SCHEMA_VERSION:
        raise OpLogIntegrityError("Метка операции имеет некорректный формат или версию.")
    nonce = validate_nonce(data["nonce"])
    if expected_nonce is not None and nonce != expected_nonce: raise OpLogIntegrityError("Nonce метки операции не совпадает с намерением.")
    return nonce

def _store_blob_in_tx(conn: sqlite3.Connection, content: bytes, created_at: str) -> str:
    raw = bytes(content)
    digest, byte_len = _sha256_bytes(raw), len(raw)
    existing = conn.execute("SELECT byte_len, content FROM blobs WHERE sha256 = ?", (digest,)).fetchone()
    if existing is not None:
        ex_len, ex_content = int(existing[0]), bytes(existing[1])
        if ex_len != byte_len or len(ex_content) != ex_len or _sha256_bytes(ex_content) != digest or ex_content != raw:
            raise OpLogIntegrityError(f"Контрольная сумма блоба {digest} не совпадает при повторном использовании.")
        return digest
    conn.execute("INSERT INTO blobs (sha256, byte_len, content, created_at) VALUES (?, ?, ?, ?)", (digest, byte_len, sqlite3.Binary(raw), created_at))
    return digest

def read_blob_verified(conn: sqlite3.Connection, sha256: str) -> bytes:
    if not isinstance(sha256, str) or not _HEX64_RE.fullmatch(sha256):
        raise OpLogIntegrityError("Некорректный SHA-256 идентификатор блоба.")
    row = conn.execute("SELECT byte_len, content FROM blobs WHERE sha256 = ?", (sha256,)).fetchone()
    if row is None:
        raise OpLogIntegrityError(f"Отсутствует сохранённая версия файла: {sha256}")
    byte_len, raw = int(row[0]), bytes(row[1])
    if len(raw) != byte_len or _sha256_bytes(raw) != sha256:
        raise OpLogIntegrityError(f"Контрольная сумма блоба {sha256} повреждена.")
    return raw

def prepare_operation(
    vault_root: Path | str, *, command: str, interface: str, actor: str, owner_confirmed: bool,
    target_kind: str, target_id: str, summary: Mapping[str, Any], entries: Sequence[Mapping[str, Any]],
    guards: Sequence[Mapping[str, Any]] = (), nonce: str | None = None, op_id: str | None = None,
    undoes_op_id: str | None = None, private: bool = False, visibility_policy: VisibilityPolicy | None = None,
    draft_id: str | None = None, generation: int | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if interface not in OP_INTERFACES or actor not in OP_ACTORS or type(owner_confirmed) is not bool or not entries:
        raise ValueError("Некорректные параметры операции журнала.")
    seen_paths: set[str] = set()
    for item in entries:
        rel_path = str(item["rel_path"])
        if rel_path in seen_paths:
            raise OpLogConflictError(f"Дублирующийся путь в операции: {rel_path}")
        if item["action"] not in ENTRY_ACTIONS:
            raise ValueError(f"Некорректное действие записи: {item['action']}")
        seen_paths.add(rel_path)
    is_private = bool(private) or any(bool(e.get("private")) for e in entries)
    if visibility_policy is not None: is_private = is_private or bool(visibility_policy.classify_operation(command=command, target_kind=target_kind, target_id=target_id, entries=entries))
    op_identifier, op_nonce, now_str = op_id or uuid.uuid4().hex, validate_nonce(nonce) if nonce is not None else generate_nonce(), _utc_now()
    with _write_tx(vault_root, state_home=state_home) as (conn, binding, _):
        seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM operations").fetchone()[0])
        conn.execute(
            "INSERT INTO operations (op_id,seq,schema_version,binding,status,nonce,command,interface,actor,owner_confirmed,"
            "target_kind,target_id,summary_json,private,draft_id,generation,undoes_op_id,created_at,committed_at) "
            "VALUES (?,?,?,?,'PREPARED',?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
            (op_identifier, seq, SCHEMA_VERSION, binding, op_nonce, command, interface, actor, int(owner_confirmed),
             target_kind, target_id, _json_dumps(dict(summary)), int(is_private), draft_id, generation, undoes_op_id, now_str),
        )
        for idx, item in enumerate(entries):
            b_bytes, a_bytes = item.get("before_bytes"), item.get("after_bytes")
            b_sha = _store_blob_in_tx(conn, b_bytes, now_str) if b_bytes is not None else None
            a_sha = _store_blob_in_tx(conn, a_bytes, now_str) if a_bytes is not None else None
            conn.execute(
                "INSERT INTO entries (op_id,seq,rel_path,record_kind,record_id,action,before_sha,after_sha,paired_path,private) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (op_identifier, idx, str(item["rel_path"]), item.get("record_kind"), item.get("record_id"),
                 item["action"], b_sha, a_sha, item.get("paired_path"), int(bool(item.get("private", False)))),
            )
        for guard in guards:
            gtype = str(guard["guard_type"])
            if gtype not in GUARD_TYPES: raise ValueError(f"Неизвестный тип условия guard: {gtype}")
            conn.execute("INSERT INTO guards (op_id,guard_type,target_kind,target_id,rel_path,expected_json) VALUES (?,?,?,?,?,?)",
                         (op_identifier, gtype, guard.get("target_kind"), guard.get("target_id"), guard.get("rel_path"), _json_dumps(guard["expected"])))
    return {"opId": op_identifier, "seq": seq, "nonce": op_nonce, "status": "PREPARED", "binding": binding, "private": is_private, "entryCount": len(entries), "createdAt": now_str}

def _transition_prepared(
    vault_root: Path | str, op_id: str, *, target_status: str, scope: str | None = None,
    request_id: str | None = None, request_fingerprint: str | None = None,
    receipt: Mapping[str, Any] | None = None, note: Mapping[str, Any] | None = None,
    replay_days: int = DEFAULT_REPLAY_DAYS, timestamp: str | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if replay_days < DEFAULT_REPLAY_DAYS: raise ValueError(f"Срок хранения квитанции повтора должен быть >= {DEFAULT_REPLAY_DAYS} дней.")
    with _write_tx(vault_root, state_home=state_home) as (conn, _, _):
        row = conn.execute("SELECT seq, status, command FROM operations WHERE op_id = ?", (op_id,)).fetchone()
        if row is None: raise OpLogConflictError(f"Операция не найдена: {op_id}")
        seq, cur_status, command = int(row[0]), str(row[1]), str(row[2])
        if cur_status != "PREPARED": raise OpLogConflictError(f"Недопустимый переход состояния операции {op_id}: {cur_status} -> {target_status}")
        now_dt = _parse_utc(timestamp) if timestamp else datetime.now(timezone.utc)
        now_str, committed_at = _utc_now(now_dt), _utc_now(now_dt) if target_status == "COMMITTED" else None
        note_json = _json_dumps(dict(note)) if note is not None else None
        conn.execute(
            "UPDATE operations SET status=?, committed_at=COALESCE(?,committed_at), resolution_note_json=COALESCE(?,resolution_note_json) WHERE op_id=? AND status='PREPARED'",
            (target_status, committed_at, note_json, op_id),
        )
        replay_until: str | None = None
        if request_id is not None:
            replay_until = _utc_now(now_dt + timedelta(days=replay_days))
            req_scope, fp = scope or command, request_fingerprint or ""
            existing = conn.execute("SELECT request_fingerprint FROM requests WHERE scope=? AND request_id=?", (req_scope, request_id)).fetchone()
            if existing is not None and str(existing[0]) != fp: raise OpLogConflictError("Идентификатор запроса уже использован с другими данными.")
            conn.execute(
                "INSERT OR REPLACE INTO requests (scope,request_id,request_fingerprint,outcome,op_id,receipt_json,history_expired,created_at,replay_until) VALUES (?,?,?,?,?,?,0,?,?)",
                (req_scope, request_id, fp, target_status, op_id, _json_dumps(dict(receipt or {"opId": op_id, "status": target_status})), now_str, replay_until),
            )
    return {"opId": op_id, "seq": seq, "status": target_status, "committedAt": committed_at, "replayUntil": replay_until}

def commit_operation(vault_root: Path | str, op_id: str, *, scope: str | None = None, request_id: str | None = None, request_fingerprint: str | None = None, receipt: Mapping[str, Any] | None = None, replay_days: int = DEFAULT_REPLAY_DAYS, committed_at: str | None = None, state_home: Path | str | None = None) -> dict[str, Any]:
    return _transition_prepared(vault_root, op_id, target_status="COMMITTED", scope=scope, request_id=request_id, request_fingerprint=request_fingerprint, receipt=receipt, replay_days=replay_days, timestamp=committed_at, state_home=state_home)

def abort_operation(vault_root: Path | str, op_id: str, *, scope: str | None = None, request_id: str | None = None, request_fingerprint: str | None = None, receipt: Mapping[str, Any] | None = None, note: Mapping[str, Any] | None = None, replay_days: int = DEFAULT_REPLAY_DAYS, state_home: Path | str | None = None) -> dict[str, Any]:
    return _transition_prepared(vault_root, op_id, target_status="ABORTED", scope=scope, request_id=request_id, request_fingerprint=request_fingerprint, receipt=receipt, note=note, replay_days=replay_days, state_home=state_home)

def mark_incomplete(vault_root: Path | str, op_id: str, *, scope: str | None = None, request_id: str | None = None, request_fingerprint: str | None = None, receipt: Mapping[str, Any] | None = None, note: Mapping[str, Any] | None = None, replay_days: int = DEFAULT_REPLAY_DAYS, state_home: Path | str | None = None) -> dict[str, Any]:
    return _transition_prepared(vault_root, op_id, target_status="INCOMPLETE", scope=scope, request_id=request_id, request_fingerprint=request_fingerprint, receipt=receipt, note=note, replay_days=replay_days, state_home=state_home)

def resolve_incomplete(vault_root: Path | str, op_id: str, *, resolution: str, incident_id: str, note: Mapping[str, Any] | None = None, state_home: Path | str | None = None) -> dict[str, Any]:
    if resolution not in OP_RESOLUTIONS or not isinstance(incident_id, str) or not incident_id.strip():
        raise ValueError("Укажите корректное resolution и непустой incident_id.")
    with _write_tx(vault_root, state_home=state_home) as (conn, _, _):
        row = conn.execute("SELECT status FROM operations WHERE op_id = ?", (op_id,)).fetchone()
        if row is None or str(row[0]) != "INCOMPLETE":
            raise OpLogConflictError(f"Операция {op_id} не находится в состоянии INCOMPLETE.")
        note_payload = dict(note or {})
        note_payload.setdefault("resolvedAt", _utc_now())
        conn.execute(
            "UPDATE operations SET resolution=?, resolution_incident_id=?, resolution_note_json=? WHERE op_id=? AND status='INCOMPLETE'",
            (resolution, incident_id.strip(), _json_dumps(note_payload), op_id),
        )
    return {"opId": op_id, "status": "INCOMPLETE", "resolution": resolution, "incidentId": incident_id.strip()}

def check_request(vault_root: Path | str, scope: str, request_id: str, request_fingerprint: str, *, state_home: Path | str | None = None, now: datetime | None = None) -> dict[str, Any] | None:
    with _read_db(vault_root, state_home=state_home) as (conn, _, _):
        if conn is None:
            return None
        row = conn.execute(
            "SELECT request_fingerprint, outcome, op_id, receipt_json, history_expired, created_at, replay_until FROM requests WHERE scope=? AND request_id=?",
            (scope, request_id),
        ).fetchone()
        if row is None:
            return None
        if str(row[0]) != request_fingerprint:
            raise OpLogConflictError("Идентификатор запроса уже использован с другими данными.")
        if _utc_now(now) > str(row[6]):
            return None
        return {"scope": scope, "requestId": request_id, "outcome": str(row[1]), "opId": str(row[2]) if row[2] is not None else None,
                "receipt": json.loads(str(row[3])), "historyExpired": bool(row[4]), "createdAt": str(row[5]), "replayUntil": str(row[6])}

def _row_to_op(row: Sequence[Any]) -> dict[str, Any]:
    return {
        "opId": str(row[0]), "seq": int(row[1]), "schemaVersion": int(row[2]), "binding": str(row[3]),
        "status": str(row[4]), "nonce": str(row[5]), "command": str(row[6]), "interface": str(row[7]),
        "actor": str(row[8]), "ownerConfirmed": bool(row[9]), "targetKind": str(row[10]),
        "targetId": str(row[11]), "summary": json.loads(str(row[12])), "private": bool(row[13]),
        "draftId": row[14], "generation": row[15], "undoesOpId": row[16], "resolution": row[17],
        "resolutionIncidentId": row[18], "resolutionNote": json.loads(str(row[19])) if row[19] is not None else None,
        "createdAt": str(row[20]), "committedAt": row[21],
    }

_OP_SELECT = (
    "SELECT op_id, seq, schema_version, binding, status, nonce, command, interface, actor,"
    " owner_confirmed, target_kind, target_id, summary_json, private, draft_id,"
    " generation, undoes_op_id, resolution, resolution_incident_id, resolution_note_json, created_at, committed_at FROM operations"
)

def list_operations(
    vault_root: Path | str, *, state_home: Path | str | None = None, limit: int = 20, offset: int = 0,
    status: str | None = None, visibility_policy: VisibilityPolicy | None = None,
    include_personal: bool = False, allow_binding_mismatch: bool = False,
) -> dict[str, Any]:
    if type(limit) is not int or not (1 <= limit <= 100) or type(offset) is not int or offset < 0:
        raise ValueError("Параметры limit (1..100) и offset (>=0) должны быть целыми числами.")
    if status is not None and status not in OP_STATUSES: raise ValueError(f"Некорректный статус операции: {status}")
    with _read_db(vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch) as (conn, binding, _):
        if conn is None: return {"items": [], "total": 0, "truncated": False, "limit": limit, "offset": offset, "bindingMismatch": False}
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        where, params = ("WHERE status = ?", (status,)) if status is not None else ("", ())
        total = int(conn.execute(f"SELECT COUNT(*) FROM operations {where}", params).fetchone()[0])
        rows = conn.execute(f"{_OP_SELECT} {where} ORDER BY seq DESC LIMIT ? OFFSET ?", (*params, limit, offset)).fetchall()
        items = [visibility_policy.redact_operation(_row_to_op(r), include_personal=include_personal) if visibility_policy else _row_to_op(r) for r in rows]
        return {"items": items, "total": total, "truncated": offset + len(items) < total, "limit": limit, "offset": offset, "bindingMismatch": meta.get("directory_binding") != binding}

def get_operation(
    vault_root: Path | str, op_id: str, *, state_home: Path | str | None = None,
    visibility_policy: VisibilityPolicy | None = None, include_personal: bool = False,
    include_entries: bool = True, include_guards: bool = True, allow_binding_mismatch: bool = False,
) -> dict[str, Any] | None:
    with _read_db(vault_root, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch) as (conn, _, _):
        if conn is None: return None
        row = conn.execute(f"{_OP_SELECT} WHERE op_id = ?", (op_id,)).fetchone()
        if row is None: return None
        op = _row_to_op(row)
        if include_entries:
            op["entries"] = [{"seq": int(r[0]), "relPath": str(r[1]), "recordKind": r[2], "recordId": r[3], "action": str(r[4]), "beforeSha": r[5], "afterSha": r[6], "pairedPath": r[7], "private": bool(r[8])}
                             for r in conn.execute("SELECT seq,rel_path,record_kind,record_id,action,before_sha,after_sha,paired_path,private FROM entries WHERE op_id=? ORDER BY seq ASC", (op_id,)).fetchall()]
        if include_guards:
            op["guards"] = [{"guardType": str(r[0]), "targetKind": r[1], "targetId": r[2], "relPath": r[3], "expected": json.loads(str(r[4]))}
                            for r in conn.execute("SELECT guard_type,target_kind,target_id,rel_path,expected_json FROM guards WHERE op_id=? ORDER BY guard_id ASC", (op_id,)).fetchall()]
        return visibility_policy.redact_operation(op, include_personal=include_personal) if visibility_policy else op

def detach_database(vault_root: Path | str, *, state_home: Path | str | None = None, apply: bool = False) -> dict[str, Any]:
    with _read_db(vault_root, state_home=state_home, allow_binding_mismatch=True) as (conn, binding, db_path):
        if conn is None: return {"exists": False, "bindingMismatch": False, "dbPath": str(db_path), "archivedPath": None, "detached": False}
        meta = {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM schema_meta").fetchall()}
        op_count = int(conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0])
    stored_binding = meta.get("directory_binding", "")
    archive_path = db_path.parent / f"operations.detached-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}.sqlite3"
    result = {"exists": True, "bindingMismatch": stored_binding != binding, "storedBinding": stored_binding, "currentBinding": binding,
              "operationCount": op_count, "dbPath": str(db_path), "archivedPath": str(archive_path), "detached": False}
    if not apply: return result
    os.chmod(db_path.parent, 0o700); os.replace(db_path, archive_path); os.chmod(archive_path, 0o600); _sync_parent(archive_path)
    result["detached"] = True
    return result

def _validate_gc_bounds(keep_count: int, keep_days: int, max_operations: int, max_bytes: int) -> None:
    if any(type(v) is not int for v in (keep_count, keep_days, max_operations, max_bytes)) or keep_count < 0 or keep_days < 0 or max_operations < 1 or max_bytes < 1 or keep_count > max_operations:
        raise ValueError("Некорректные границы параметров очистки журнала операций.")

def _compute_gc_plan(
    conn: sqlite3.Connection, *, binding: str, keep_count: int, keep_days: int,
    max_operations: int, max_bytes: int, now_dt: datetime,
) -> dict[str, Any]:
    cutoff = _utc_now(now_dt - timedelta(days=keep_days))
    ops = conn.execute("SELECT op_id, seq, status, undoes_op_id, created_at, committed_at FROM operations ORDER BY seq ASC").fetchall()
    by_id = {str(r[0]): r for r in ops}
    children_by_parent: dict[str, list[str]] = {}
    for op_id, _, _, undoes_id, _, _ in ops:
        if undoes_id: children_by_parent.setdefault(str(undoes_id), []).append(str(op_id))
    protected: set[str] = {str(r[0]) for r in ([r for r in ops if str(r[2]) in ("COMMITTED", "ABORTED")][-keep_count:] if keep_count > 0 else ())}
    for op_id, _, status, _, created_at, committed_at in ops:
        if str(status) in ("PREPARED", "INCOMPLETE") or str(committed_at or created_at) >= cutoff: protected.add(str(op_id))
    stack = list(protected)
    while stack:
        row = by_id.get(stack.pop())
        if row and row[3] and str(row[3]) in by_id and str(row[3]) not in protected:
            protected.add(str(row[3])); stack.append(str(row[3]))
    entry_blobs: dict[str, set[str]] = {}
    for op_id, bsha, asha in conn.execute("SELECT op_id, before_sha, after_sha FROM entries").fetchall():
        b = entry_blobs.setdefault(str(op_id), set())
        if bsha is not None: b.add(str(bsha))
        if asha is not None: b.add(str(asha))
    blob_sizes = {str(s): int(n) for s, n in conn.execute("SELECT sha256, byte_len FROM blobs").fetchall()}
    ref_counts: dict[str, int] = {}
    for shas in entry_blobs.values():
        for sha in shas: ref_counts[sha] = ref_counts.get(sha, 0) + 1
    live_bytes = sum(blob_sizes.get(sha, 0) for sha, cnt in ref_counts.items() if cnt > 0)
    remaining_ops, remaining_bytes, prune_set, prune_ids = len(ops), live_bytes, set(), []
    for op_id, _, _, _, _, _ in ops:
        if remaining_ops <= max_operations and remaining_bytes <= max_bytes: break
        oid = str(op_id)
        if oid in protected or oid in prune_set: continue
        group, queue = [], [oid]
        while queue:
            cur = queue.pop(0)
            if cur not in prune_set and cur not in protected and cur not in group:
                group.append(cur); queue.extend(children_by_parent.get(cur, ()))
        for member in group:
            prune_set.add(member); prune_ids.append(member); remaining_ops -= 1
            for sha in entry_blobs.get(member, ()):
                ref_counts[sha] -= 1
                if ref_counts[sha] == 0: remaining_bytes -= blob_sizes.get(sha, 0)
    return {
        "totalOperations": len(ops), "protectedCount": len(protected), "pruneCount": len(prune_ids),
        "pruneOpIds": prune_ids, "remainingOperations": remaining_ops, "liveBlobBytes": live_bytes,
        "remainingBlobBytes": remaining_bytes, "freedLogicalBytes": live_bytes - remaining_bytes,
        "budgetExceeded": remaining_ops > max_operations or remaining_bytes > max_bytes,
        "previewRevision": hashlib.sha256(_json_dumps([binding, prune_ids, keep_count, keep_days, max_operations, max_bytes]).encode("utf-8")).hexdigest(),
    }

def plan_gc(
    vault_root: Path | str, *, state_home: Path | str | None = None,
    keep_count: int = DEFAULT_KEEP_COUNT, keep_days: int = DEFAULT_KEEP_DAYS,
    max_operations: int = DEFAULT_MAX_OPERATIONS, max_bytes: int = DEFAULT_MAX_BYTES, now: datetime | None = None,
) -> dict[str, Any]:
    _validate_gc_bounds(keep_count, keep_days, max_operations, max_bytes)
    with _read_db(vault_root, state_home=state_home) as (conn, binding, _):
        if conn is None:
            return {"totalOperations": 0, "protectedCount": 0, "pruneCount": 0, "pruneOpIds": [], "remainingOperations": 0,
                    "liveBlobBytes": 0, "remainingBlobBytes": 0, "freedLogicalBytes": 0, "freedDiskBytes": 0, "budgetExceeded": False, "previewRevision": None}
        plan = _compute_gc_plan(conn, binding=binding, keep_count=keep_count, keep_days=keep_days, max_operations=max_operations, max_bytes=max_bytes, now_dt=now or datetime.now(timezone.utc))
        plan["freedDiskBytes"] = 0
        return plan

def apply_gc(
    vault_root: Path | str, *, apply_revision: str, state_home: Path | str | None = None,
    keep_count: int = DEFAULT_KEEP_COUNT, keep_days: int = DEFAULT_KEEP_DAYS,
    max_operations: int = DEFAULT_MAX_OPERATIONS, max_bytes: int = DEFAULT_MAX_BYTES,
    now: datetime | None = None, vacuum: bool = False,
) -> dict[str, Any]:
    _validate_gc_bounds(keep_count, keep_days, max_operations, max_bytes)
    db_path = resolve_op_log_db_path(vault_root, state_home=state_home)
    if not db_path.exists(): raise OpLogConflictError("Журнал операций отсутствует.")
    size_before, now_dt = db_path.stat().st_size, now or datetime.now(timezone.utc)
    now_str = _utc_now(now_dt)
    with _write_tx(vault_root, state_home=state_home) as (conn, binding, _):
        plan = _compute_gc_plan(conn, binding=binding, keep_count=keep_count, keep_days=keep_days, max_operations=max_operations, max_bytes=max_bytes, now_dt=now_dt)
        if plan["previewRevision"] != apply_revision: raise OpLogConflictError("План очистки журнала устарел. Повторите предпросмотр.")
        prune_ids: list[str] = plan["pruneOpIds"]
        if prune_ids:
            ph = ",".join("?" for _ in prune_ids)
            conn.execute(f"UPDATE requests SET outcome='history_expired', history_expired=1, op_id=NULL, receipt_json=? WHERE op_id IN ({ph})", (_json_dumps({"historyExpired": True}), *prune_ids))
            rows = conn.execute(f"SELECT op_id, undoes_op_id FROM operations WHERE op_id IN ({ph}) ORDER BY seq DESC", tuple(prune_ids)).fetchall()
            pending = {str(r[0]): (str(r[1]) if r[1] else None) for r in rows}
            while pending:
                parents_left = {p for p in pending.values() if p in pending}
                leaves = [oid for oid in pending if oid not in parents_left] or list(pending)
                for oid in leaves:
                    conn.execute("DELETE FROM operations WHERE op_id = ?", (oid,)); pending.pop(oid)
        conn.execute("DELETE FROM requests WHERE replay_until < ?", (now_str,))
        conn.execute("DELETE FROM blobs WHERE sha256 NOT IN (SELECT before_sha FROM entries WHERE before_sha IS NOT NULL UNION SELECT after_sha FROM entries WHERE after_sha IS NOT NULL)")
    if vacuum:
        conn = connect_op_log(db_path, readonly=False, expected_binding=binding)
        try: conn.execute("VACUUM;")
        finally: conn.close()
    plan["freedDiskBytes"] = max(0, size_before - db_path.stat().st_size)
    return plan
