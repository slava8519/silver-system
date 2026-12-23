"""Low-level filesystem safety, atomic staging, and cross-platform vault locks.

Layer 0 module: pure Python stdlib with zero imports from other second_brain modules.
"""

from __future__ import annotations

import base64, binascii, errno, hashlib, importlib, json, os, re, shutil, stat, tempfile, threading
from codecs import BOM_UTF8 as BOM_UTF8
from contextlib import contextmanager, suppress
from pathlib import Path, PurePath
from typing import Any, BinaryIO, Callable, Iterable, Iterator, Mapping, Optional, Sequence


class ConflictError(ValueError):
    """The record changed since the caller read it."""


class UnmanagedMarkdown(ValueError):
    """An ordinary Markdown file without a managed record."""


class UnsupportedSchema(ValueError):
    """A managed record whose schema cannot be read by this version."""


def inside_vault(root: str | Path, relative: str | PurePath) -> Path:
    path, rel = Path(root), Path(relative)
    if rel.anchor or ".." in rel.parts:
        raise ValueError("Нужен относительный путь внутри хранилища.")
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"Символическая ссылка в пути хранилища: {path}")
    return path


def is_personalization_path(relative: str | PurePath) -> bool:
    """Keep local settings out of ordinary Markdown discovery and source lookups."""
    parts = PurePath(relative).parts
    if len(parts) < 2 or parts[0].rstrip(" .").casefold() != "settings":
        return False
    folder = parts[1].rstrip(" .").casefold()
    if folder == "state":
        return len(parts) >= 3 and parts[2].rstrip(" .").casefold() == "preferences"
    return folder in {"preferences", "glossary", "workflows"}


@contextmanager
def staged_write(path: Path, data: bytes) -> Iterator[Path]:
    fd, name = tempfile.mkstemp(prefix=".brain-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        yield Path(name)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name)


LINK_FALLBACK_ERRNOS = frozenset(c for n in ("EPERM", "ENOTSUP", "EOPNOTSUPP", "EXDEV", "EMLINK") if (c := getattr(errno, n, None)) is not None)


def link_exclusive(staged: str | Path, target: str | Path) -> None:
    """Link staged to target exclusively, with an O_EXCL fallback for cloud/exFAT filesystems."""
    try:
        os.link(staged, target)
    except FileExistsError:
        raise
    except OSError as error:
        if error.errno not in LINK_FALLBACK_ERRNOS:
            raise
        if (staged_path := Path(staged)).is_symlink():
            raise ValueError(f"Символическая ссылка в пути хранилища: {staged_path}") from error
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), staged_path.stat().st_mode & 0o666)
        try:
            with os.fdopen(fd, "wb") as stream, staged_path.open("rb") as source:
                shutil.copyfileobj(source, stream)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            with suppress(OSError): os.close(fd)
            with suppress(OSError): os.unlink(target)
            raise
    sync_parent(Path(target))


def sync_parent(path: Path) -> None:
    """Persist the directory entry where directory fsync is supported."""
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


_WIN_LOCKFILE_EXCLUSIVE_LOCK = 0x00000002


def _win_overlapped() -> Any:
    import ctypes
    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p), ("Offset", ctypes.c_uint32), ("OffsetHigh", ctypes.c_uint32), ("hEvent", ctypes.c_void_p)]
    return _OVERLAPPED()


def _win_lock(fd: int, *, write: bool) -> None:
    """Acquire a real shared or exclusive blocking file lock on Windows via LockFileEx."""
    import ctypes
    c: Any = ctypes
    h = importlib.import_module("msvcrt").get_osfhandle(fd)
    if not c.windll.kernel32.LockFileEx(c.c_void_p(h), c.c_uint32(_WIN_LOCKFILE_EXCLUSIVE_LOCK if write else 0), c.c_uint32(0), c.c_uint32(1), c.c_uint32(0), c.byref(_win_overlapped())):
        raise c.WinError()


def _win_unlock(fd: int) -> None:
    import ctypes
    c: Any = ctypes
    c.windll.kernel32.UnlockFileEx(c.c_void_p(importlib.import_module("msvcrt").get_osfhandle(fd)), c.c_uint32(0), c.c_uint32(1), c.c_uint32(0), c.byref(_win_overlapped()))


HELD_LOCKS = threading.local()


@contextmanager
def vault_lock(root: str | Path, *, write: bool) -> Iterator[None]:
    lock, held = inside_vault(root, ".second-brain.lock"), getattr(HELD_LOCKS, "files", {})
    try:
        fd = os.open(lock, (os.O_CREAT | os.O_RDWR if write else os.O_RDONLY) | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileNotFoundError:
        if write:
            raise
        yield  # Read-only and older vaults need no new file just to show their records.
        return
    locked_nt = False
    try:
        info = os.fstat(fd)
        key = (info.st_dev, info.st_ino) if info.st_ino else lock.resolve()
        if key in held:
            if write and not held[key]:
                raise RuntimeError("Нельзя изменять карточку во время чтения.")
            yield
            return
        if os.name == "nt":
            _win_lock(fd, write=write)
            locked_nt = True
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        HELD_LOCKS.files = {**held, key: write}
        yield
    finally:
        HELD_LOCKS.files = held
        if locked_nt:
            with suppress(OSError): _win_unlock(fd)
        os.close(fd)


def replace_bytes(path: Path, before: bytes | None, after: bytes) -> None:
    """Atomically publish a new file or replace a known, unchanged version."""
    if before == after:
        if path.is_symlink() or not path.is_file() or path.read_bytes() != before:
            raise ConflictError("Файл изменился. Перечитайте его.")
        return
    with staged_write(path, after) as staged:
        if before is None:
            try:
                link_exclusive(staged, path)
            except FileExistsError as error:
                raise ConflictError("Файл уже создан. Перечитайте его.") from error
            return
        if path.is_symlink() or not path.is_file() or path.read_bytes() != before:
            raise ConflictError("Файл изменился. Перечитайте его.")
        staged.chmod(stat.S_IMODE(path.stat().st_mode))
        os.replace(staged, path)
        sync_parent(path)


def safe_filename(title: str) -> str:
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", title).strip(" .")
    safe = safe.encode("utf-8")[:166].decode("utf-8", errors="ignore").rstrip(" .") or "Record"
    return ("_" + safe) if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", safe, re.I) else safe


def frontmatter_start(first: bytes) -> bool:
    return first.removeprefix(BOM_UTF8).rstrip(b"\r\n") == b"---"


def header_newline(header: bytes) -> str:
    return "\r\n" if header.startswith((b"---\r\n", BOM_UTF8 + b"---\r\n")) else "\n"


def read_header(path: Path) -> bytes:
    """Read the complete frontmatter without loading the Markdown body."""
    with path.open("rb") as stream:
        return read_header_from(stream)


def read_header_from(stream: BinaryIO) -> bytes:
    if not frontmatter_start(first := stream.readline()):
        return b""
    header = [first]
    for line in stream:
        header.append(line)
        if line.rstrip(b"\r\n") in (b"---", b"..."):
            break
    return b"".join(header)


_QUOTES_OR_COMMENT = re.compile(rb'''"(?:\\.|[^"\\])*"|'(?:''|[^'])*'|(?:^|\s)(#.*)$''')


def extract_comment(value: bytes) -> bytes:
    return next((m[1] for m in _QUOTES_OR_COMMENT.finditer(value.rstrip(b"\r\n")) if m[1]), b"")


def patch_header(header: bytes, record: Mapping[str, Any], changes: Mapping[str, Any]) -> bytes:
    """Rewrite only requested fields; leave order, unknown YAML and comments intact."""
    if not changes:
        return header
    lines = header.splitlines(keepends=True)
    nl = b"\r\n" if lines[0].endswith(b"\r\n") else b"\n"
    out, pending, by_line, active = [lines[0]], dict(changes), {n: k for k, n in record["field_lines"].items()}, None

    def write_field(key: str, comment: bytes = b"") -> None:
        if (val := pending.pop(key)) is not None:
            out.append(f"{key}: {json.dumps(val, ensure_ascii=False)}".encode() + (b"  " + comment if comment else b"") + nl)
        elif comment:
            out.append(comment + nl)

    for number, raw in enumerate(lines[1:-1], 2):
        if (key := by_line.get(number)) is not None and key in changes:
            active = key
            write_field(key, extract_comment(raw.partition(b":")[2]))
        elif not raw.strip() or raw.lstrip().startswith(b"#"):
            out.append(raw)
        elif (active == "aliases" and re.match(rb"^\s*-\s", raw)) or (active == "contacts" and raw[:1].isspace()):
            if comment := extract_comment(raw):
                out.append(comment + nl)
        elif active and raw[:1].isspace():
            raise ValueError(f"Для изменения многострочного поля {active} откройте Markdown.")
        else:
            active = None
            out.append(raw)
    for key in list(pending):
        write_field(key)
    return b"".join([*out, lines[-1]])


def markdown_newline(body: str, header: bytes) -> str:
    """Use the note's existing line ending when a text editor normalized its input."""
    first = re.search(r"\r\n|\n|\r", body)
    return first[0] if first else header_newline(header)


def walk_markdown(root: str | Path, folders: Iterable[str]) -> Iterator[Path]:
    root = Path(root).resolve()
    for folder in folders:
        if is_personalization_path(folder) or not (start := inside_vault(root, folder)).is_dir():
            continue
        for current, dirs, files in os.walk(start):
            parent = Path(current)
            dirs[:] = sorted(d for d in dirs if not (parent / d).is_symlink() and not is_personalization_path((parent / d).relative_to(root)))
            for name in sorted(files):
                if (p := Path(current) / name).suffix.lower() == ".md" and not p.is_symlink() and p.is_file():
                    yield p


ReplaceBytes = Callable[[Path, Optional[bytes], bytes], None]
PreviousVersions = Mapping[Path, tuple[Optional[bytes], Optional[str]]]
PENDING_JOURNAL = ".second-brain-forecast-pending.json"
ALLOWED_TX_REASONS = frozenset({"inbox_archive_move", "inbox_consume_original_verified", "inbox_arrival", "undo_inbox_consume"})
_HEX64 = re.compile(r"[0-9a-f]{64}")
_TX_CARD_ROOTS = frozenset(("Directions", "Projects", "Notes", "Tasks", "Plans", "People", "Reports", "Archive"))
_TX_STATE_IMMUTABLE = frozenset(("receipts", "history_links"))


def tx_journal(root: str | Path) -> Path:
    return inside_vault(root, PENDING_JOURNAL)


def _validate_reason(reason: object) -> str | None:
    if reason is not None and (not isinstance(reason, str) or reason not in ALLOWED_TX_REASONS):
        raise ConflictError(f"Неподдерживаемое основание транзакции: {reason!r}")
    return reason


def _check_hex64(value: object, message: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise ConflictError(message)
    return value


def _has_verified_original(root: Path, digest: str, created_originals: set[str]) -> bool:
    if digest in created_originals:
        return True
    folder = root / "Sources" / "Originals"
    return folder.is_dir() and not folder.is_symlink() and any(
        not (c := folder / f"{digest}{ext}").is_symlink() and c.is_file() and hashlib.sha256(c.read_bytes()).hexdigest() == digest
        for ext in (".md", ".txt")
    )


def tx_allowed_path(rel: Path, *, original_hash: str | None = None, reason: str | None = None, action: str | None = None) -> bool:
    rel = Path(rel)
    if (rel.is_absolute() or ".." in rel.parts or not rel.parts or any(p.startswith(".") for p in rel.parts)
            or action not in (None, "create", "update", "delete")
            or (reason is not None and (not isinstance(reason, str) or reason not in ALLOWED_TX_REASONS))):
        return False
    valid_hex = isinstance(original_hash, str) and bool(_HEX64.fullmatch(original_hash))
    if rel.parts[:2] == ("Archive", "Inbox"):
        if len(rel.parts) < 3:
            return False
        return (reason == "inbox_archive_move") if (action == "create" or (action is None and original_hash is not None)) else (action == "delete" and reason == "undo_inbox_consume")
    if rel.parts[0] == "Inbox":
        if len(rel.parts) < 2 or rel.parts[:2] == ("Inbox", "Transcripts") or rel.suffix.lower() != ".md":
            return False
        if action == "delete":
            return reason == "inbox_archive_move" or (reason == "inbox_consume_original_verified" and valid_hex)
        if action == "create" or (action is None and (bool(original_hash) or reason == "undo_inbox_consume")):
            return reason == "undo_inbox_consume" or (reason is None and bool(original_hash))
        return False
    if rel.parts[:2] == ("Sources", "Arrivals"):
        if len(rel.parts) != 3 or rel.suffix != ".md" or not _HEX64.fullmatch(rel.stem):
            return False
        return reason == "undo_inbox_consume" if action == "delete" else ((action == "create" or (action is None and (bool(original_hash) or reason == "inbox_arrival"))) and (bool(original_hash) or reason == "inbox_arrival"))
    if reason == "inbox_arrival":
        return False
    if rel.parts[:2] == ("Sources", "Originals"):
        return action in (None, "create") and valid_hex and len(rel.parts) == 3 and rel.suffix in (".md", ".txt") and rel.stem == original_hash
    if rel.parts[:2] in (("Settings", "State"), ("Archive", "State")) and rel.suffix.lower() == ".json":
        if rel.parts[:2] == ("Settings", "State") and len(rel.parts) >= 3 and rel.parts[2] in _TX_STATE_IMMUTABLE:
            return reason == "undo_inbox_consume" if action == "delete" else True
        return action != "delete" or reason is None
    if rel.suffix.lower() != ".md":
        return False
    if rel.parts[:2] == ("Sources", "Processed"):
        return reason == "undo_inbox_consume" if action == "delete" else True
    if action == "delete" and reason is not None:
        return False
    return (rel.parts[0] in _TX_CARD_ROOTS or rel.parts[0] == "Settings" or rel.as_posix() in ("Home.md", "Start-Here.md")
            or rel.parts[:2] in (("Archive", "Tasks"), ("Archive", "ProjectHistory"), ("Archive", "DirectionHistory")))


def _case_target(path: Path, name: str) -> Path:
    if not isinstance(name, str) or name.casefold() != path.name.casefold():
        raise ValueError("Можно изменить только регистр имени файла.")
    return path.with_name(name)


def _decode_journal_before(entry: Mapping[str, Any], after_hash: str | None) -> bytes | None:
    raw_before, enc = entry["before"], entry.get("beforeEncoding")
    if raw_before is None:
        if after_hash is None:
            raise ValueError
        return None
    if not isinstance(raw_before, str) or enc not in (None, "base64"):
        raise ValueError
    return raw_before.encode("utf-8") if enc is None else base64.b64decode(raw_before.encode("ascii"), validate=True)


def _resolve_inbox_delete_hash(root: Path, before: bytes, supplied: str | None, created_originals: set[str]) -> str:
    before_hash = hashlib.sha256(before).hexdigest()
    if supplied is not None:
        if supplied != before_hash:
            raise ConflictError("originalHash не совпадает с удаляемым файлом Inbox.")
        return supplied
    if _has_verified_original(root, before_hash, created_originals):
        return before_hash
    raise ConflictError("Отсутствует подтверждение оригинала для удаления из Inbox.")


def _tx_doc_reason(obj: Mapping[str, Any]) -> str | None:
    r, k = _validate_reason(obj.get("reason")), _validate_reason(obj.get("opKind"))
    if r is not None and k is not None and r != k:
        raise ConflictError("Конфликт оснований reason и opKind в журнале транзакции.")
    return r if r is not None else k


def tx_read_journal(root: str | Path, *, cases: dict[Path, Path] | None = None, reasons: dict[Path, str] | None = None) -> tuple[dict[Path, tuple[bytes | None, str | None]], dict[Path, Path]]:
    root_path, journal = Path(root), tx_journal(root)
    if not journal.exists():
        return {}, {}
    try:
        raw_doc = json.loads(journal.read_bytes())
        j_reason = _tx_doc_reason(raw_doc) if isinstance(raw_doc, dict) else None
        j_orig = _check_hex64(raw_doc["originalHash"], "Некорректный originalHash в журнале.") if isinstance(raw_doc, dict) and raw_doc.get("originalHash") is not None else None
        entries = raw_doc.get("entries") if isinstance(raw_doc, dict) else raw_doc
        if not isinstance(entries, list) or not entries:
            raise ValueError
        created_originals = {e["afterHash"] for e in entries if isinstance(e, dict) and e.get("before") is None and isinstance(e.get("afterHash"), str) and _HEX64.fullmatch(e["afterHash"]) and Path(e["path"]).parts[:2] == ("Sources", "Originals") and Path(e["path"]).suffix in (".md", ".txt")}
        versions, paired = {}, {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError
            rel, after_hash = Path(entry["path"]), entry["afterHash"]
            if after_hash is not None:
                _check_hex64(after_hash, "Некорректный afterHash в журнале транзакции.")
            before_bytes = _decode_journal_before(entry, after_hash)
            action = "create" if before_bytes is None else ("delete" if after_hash is None else "update")
            if "action" in entry and entry["action"] != action:
                raise ConflictError("Несоответствие действия в журнале транзакции.")
            eff_reason = r if (r := _tx_doc_reason(entry)) is not None else j_reason
            orig_hash = after_hash if before_bytes is None else (_check_hex64(entry["originalHash"], "Некорректный originalHash в записи.") if entry.get("originalHash") is not None else j_orig)
            if rel.parts[:1] == ("Inbox",) and action == "delete" and eff_reason == "inbox_consume_original_verified":
                assert before_bytes is not None
                orig_hash = _resolve_inbox_delete_hash(root_path, before_bytes, orig_hash, created_originals)
            if not tx_allowed_path(rel, original_hash=orig_hash, reason=eff_reason, action=action):
                raise ConflictError(f"Недопустимый путь или основание в журнале: {rel.as_posix()}")
            if (path := inside_vault(root_path, rel)) in versions:
                raise ValueError
            versions[path] = (before_bytes, after_hash)
            if reasons is not None and eff_reason is not None:
                reasons[path] = eff_reason
            if "caseName" in entry:
                target = _case_target(path, entry["caseName"])
                if cases is not None:
                    cases[path] = target
            if (raw_paired := entry.get("pairedPath")) is not None:
                if not isinstance(raw_paired, str) or rel.parts[:2] != ("Settings", "State"):
                    raise ValueError
                p_rel = Path(raw_paired)
                if p_rel.is_absolute() or ".." in p_rel.parts or not p_rel.parts or any(p.startswith(".") for p in p_rel.parts) or p_rel.parts[:2] == ("Settings", "State"):
                    raise ValueError
                paired[path] = inside_vault(root_path, p_rel)
        if any(target not in versions for target in paired.values()):
            raise ValueError
        return versions, paired
    except ConflictError:
        raise
    except (binascii.Error, UnicodeDecodeError, UnicodeEncodeError, TypeError, KeyError, AttributeError, ValueError) as error:
        raise ConflictError(f"Повреждён журнал незавершённого сценария {journal.name}.") from error


def previous_versions(root: str | Path) -> dict[Path, tuple[bytes | None, str | None]]:
    return tx_read_journal(root)[0]


def _prune_empty_context_dirs(root: Path, dirs: Iterable[Path]) -> None:
    candidates: set[Path] = set()
    for d in dirs:
        while d != root:
            with suppress(ValueError):
                parts = d.relative_to(root).parts
                if parts[:3] == ("Settings", "Workflows", "Context") or parts[:4] == ("Settings", "State", "preferences", "context"):
                    candidates.add(d)
                    d = d.parent
                    continue
            break
    for d in sorted(candidates, key=lambda p: len(p.parts), reverse=True):
        with suppress(OSError):
            if not d.is_symlink() and d.is_dir() and not any(d.iterdir()):
                d.rmdir()
                sync_parent(d)


def recover_files(root: str | Path, replace_bytes: ReplaceBytes, *, untouched: set[Path] | None = None) -> None:
    """Restore only our published bytes. Leave an external editor's version intact."""
    cases: dict[Path, Path] = {}
    versions, paired = tx_read_journal(root, cases=cases)
    if not versions:
        return
    if untouched:
        versions = {p: v for p, v in versions.items() if p not in untouched}
    external, external_paths = [], set()

    def _restore_one(path: Path, before: bytes | None, after_hash: str | None) -> None:
        if before is None:
            if not path.exists():
                return
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == after_hash:
                path.unlink()
                sync_parent(path)
                return
        elif after_hash is None:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                return replace_bytes(path, None, before)
            if path.is_file() and path.read_bytes() == before:
                return
        elif path.is_file():
            current = path.read_bytes()
            if path in cases and (current == before or hashlib.sha256(current).hexdigest() == after_hash):
                if not (t := cases[path]).is_symlink() and t.exists() and t.samefile(path) and t.name in os.listdir(path.parent):
                    os.replace(t, path)
                    sync_parent(path)
            if current == before:
                return
            if hashlib.sha256(current).hexdigest() == after_hash:
                return replace_bytes(path, current, before)
        external.append(path.name)
        external_paths.add(path)

    for step in (False, True):
        for path, (before, after_hash) in versions.items():
            if (path in paired) is step and not (step and after_hash is not None and paired[path] in external_paths):
                _restore_one(path, before, after_hash)
    tx_journal(root).unlink()
    sync_parent(tx_journal(root))
    _prune_empty_context_dirs(Path(root), (p.parent for p, (b, _) in versions.items() if b is None))
    if external:
        raise ConflictError("При отмене сценария сохранены внешние правки: " + ", ".join(external))


def _encode_journal_entry(rel: Path, before: bytes | None, digest: str | None, paired_rel: str | None, reason: str | None, orig_hash: str | None) -> dict[str, Any]:
    entry: dict[str, Any] = {"path": rel.as_posix(), "afterHash": digest, "before": None}
    if before is not None:
        try:
            entry["before"] = before.decode("utf-8")
        except UnicodeDecodeError:
            entry["before"], entry["beforeEncoding"] = base64.b64encode(before).decode("ascii"), "base64"
    entry.update({k: v for k, v in (("pairedPath", paired_rel), ("reason", reason), ("originalHash", orig_hash)) if v is not None})
    return entry


def _apply_publish(root: Path, journal: Path, entries: list[dict[str, Any]], normalized: list[tuple[Path, bytes | None, bytes | None]], paths: set[Path], replace_bytes: ReplaceBytes, case_name: str | None) -> None:
    if case_name is not None:
        old, target = normalized[0][0], _case_target(normalized[0][0], case_name)
        if target.is_symlink() or not target.samefile(old) or target.name in os.listdir(old.parent):
            raise ConflictError("Имя файла уже занято.")
        entries[0]["caseName"] = case_name
    replace_bytes(journal, None, json.dumps(entries, ensure_ascii=False).encode())
    untouched = paths
    try:
        for path, before, after in normalized:
            if after is None:
                if path.is_symlink() or not path.is_file() or path.read_bytes() != before:
                    raise ConflictError("Файл изменился. Перечитайте его.")
                untouched.remove(path)
                try:
                    path.unlink()
                    sync_parent(path)
                except FileNotFoundError:
                    untouched.add(path)
                    raise
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                untouched.remove(path)
                try:
                    replace_bytes(path, before, after)
                except ConflictError:
                    untouched.add(path)
                    raise
        if case_name is not None:
            if target.is_symlink() or not target.samefile(old):
                raise ConflictError("Файл изменился во время переименования.")
            os.replace(old, target)
            sync_parent(target)
        journal.unlink()
        sync_parent(journal)
    except BaseException:
        recover_files(root, replace_bytes, untouched=untouched)
        raise


def publish_files(root: str | Path, changes: Sequence[tuple[Any, ...]], replace_bytes: ReplaceBytes,
                  *, case_name: str | None = None, reason: str | None = None, original_hash: str | None = None, reasons: Mapping[Path, str] | None = None) -> None:
    """Caller holds the exclusive lock and has verified the full scenario."""
    _validate_reason(reason)
    if original_hash is not None:
        _check_hex64(original_hash, "Некорректный original_hash транзакции.")
    for r in (reasons or {}).values():
        _validate_reason(r)
    if not changes:
        return
    root_path = Path(root)
    created_originals = {hashlib.sha256(it[2]).hexdigest() for it in changes if it[1] is None and it[2] is not None and it[0].relative_to(root_path).parts[:2] == ("Sources", "Originals") and it[0].relative_to(root_path).suffix in (".md", ".txt")}
    entries, normalized, paths, paired = [], [], set(), set()
    for item in changes:
        path, before, after = item[0], item[1], item[2]
        paired_path = item[3] if len(item) >= 4 else None
        e_reason = _validate_reason(item[4]) if len(item) >= 5 and item[4] is not None else (reasons.get(path, reason) if reasons is not None else reason)
        rel, digest = path.relative_to(root_path), (None if after is None else hashlib.sha256(after).hexdigest())
        if before is None and after is None:
            if not tx_allowed_path(rel, original_hash=None, reason=e_reason, action=None):
                raise (ConflictError if e_reason is not None else ValueError)(f"Недопустимый путь для транзакционной записи: {rel.as_posix()}")
            continue
        action = "create" if before is None else ("delete" if after is None else "update")
        check_hash, orig_hash = (digest if before is None else original_hash), None
        if rel.parts[:1] == ("Inbox",) and action == "delete" and e_reason == "inbox_consume_original_verified":
            assert before is not None
            check_hash = orig_hash = _resolve_inbox_delete_hash(root_path, before, original_hash, created_originals)
        if not tx_allowed_path(rel, original_hash=check_hash, reason=e_reason, action=action):
            restricted = rel.parts[0] == "Inbox" or rel.parts[:2] in (("Archive", "Inbox"), ("Sources", "Arrivals"), ("Sources", "Processed")) or (rel.parts[:2] == ("Settings", "State") and len(rel.parts) >= 3 and rel.parts[2] in _TX_STATE_IMMUTABLE)
            raise (ConflictError if (e_reason is not None or restricted) else ValueError)(f"Недопустимый путь для транзакционной записи: {rel.as_posix()}")
        inside_vault(root_path, rel)
        if path.exists() if before is None else (not path.is_file() or path.read_bytes() != before):
            raise ConflictError("Файл уже создан. Перечитайте его." if before is None else "Файл изменился. Перечитайте его.")
        if path in paths:
            raise ValueError(f"Файл указан в транзакции дважды: {rel}")
        paths.add(path)
        paired_rel: str | None = None
        if paired_path is not None:
            if rel.parts[:2] != ("Settings", "State") or paired_path.relative_to(root_path).parts[:2] == ("Settings", "State"):
                raise ValueError("Неверная связь карточки с файлом состояния.")
            paired.add(paired_path)
            paired_rel = paired_path.relative_to(root_path).as_posix()
        entries.append(_encode_journal_entry(rel, before, digest, paired_rel, e_reason, orig_hash))
        normalized.append((path, before, after))
    if paired - paths:
        raise ValueError("Отсутствует парная карточка в транзакции.")
    if entries:
        _apply_publish(root_path, tx_journal(root_path), entries, normalized, paths, replace_bytes, case_name)


def visible_version(path: Path, current: bytes | None, versions: PreviousVersions) -> bytes | None:
    """Undo our journalled write in memory while preserving later external edits."""
    if path not in versions:
        return current
    before, after_hash = versions[path]
    if after_hash is None:
        return before if current is None else current
    return before if (current is not None and hashlib.sha256(current).hexdigest() == after_hash) else current


def read_version(path: Path, versions: PreviousVersions) -> bytes:
    """Read the generation before the pending transaction, including restored deletes."""
    try:
        raw: bytes | None = path.read_bytes()
    except FileNotFoundError:
        if path not in versions:
            raise
        raw = None
    if (content := visible_version(path, raw, versions)) is None:
        raise FileNotFoundError(path)
    return content


def visible_paths(paths: Iterable[Path], versions: PreviousVersions, folders: Iterable[Path]) -> Iterator[Path]:
    """Hide uncommitted creations and include deletions in the pre-commit directory view."""
    if not versions:
        yield from paths
        return
    found, roots = set(paths), tuple(folders)
    for path, (before, after_hash) in versions.items():
        if any(folder in path.parents for folder in roots):
            if before is None and path in found and visible_version(path, path.read_bytes(), versions) is None:
                found.remove(path)
            elif after_hash is None and not path.exists():
                found.add(path)
    yield from sorted(found)
