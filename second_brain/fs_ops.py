"""Low-level filesystem safety, atomic staging, and cross-platform vault locks.

Layer 0 module: pure Python stdlib with zero imports from other second_brain modules.
"""

from __future__ import annotations

from codecs import BOM_UTF8
from contextlib import contextmanager, suppress
import errno
import importlib
import os
from pathlib import Path, PurePath
import stat
import tempfile
import threading
from typing import Any, Iterator


class ConflictError(ValueError):
    """The record changed since the caller read it."""


class UnmanagedMarkdown(ValueError):
    """An ordinary Markdown file without a managed record."""


class UnsupportedSchema(ValueError):
    """A managed record whose schema cannot be read by this version."""


def inside_vault(root: str | Path, relative: str | PurePath) -> Path:
    path = Path(root)
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"Символическая ссылка в пути хранилища: {path}")
    return path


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


LINK_FALLBACK_ERRNOS = frozenset(
    code for name in ("EPERM", "ENOTSUP", "EOPNOTSUPP", "EXDEV", "EMLINK")
    if (code := getattr(errno, name, None)) is not None
)


def link_exclusive(staged: str | Path, target: str | Path) -> None:
    """Link staged to target exclusively, with an O_EXCL fallback for cloud/exFAT filesystems."""
    try:
        os.link(staged, target)
    except FileExistsError:
        raise
    except OSError as error:
        if error.errno not in LINK_FALLBACK_ERRNOS:
            raise
        staged_path = Path(staged)
        if staged_path.is_symlink():
            raise ValueError(f"Символическая ссылка в пути хранилища: {staged_path}") from error
        data = staged_path.read_bytes()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o644)
        try:
            stream = os.fdopen(fd, "wb")
        except BaseException:
            with suppress(OSError):
                os.close(fd)
            with suppress(OSError):
                os.unlink(target)
            raise
        try:
            with stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            with suppress(OSError):
                os.unlink(target)
            raise


_WIN_LOCKFILE_EXCLUSIVE_LOCK = 0x00000002


def _win_overlapped() -> Any:
    import ctypes

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", ctypes.c_uint32),
            ("OffsetHigh", ctypes.c_uint32),
            ("hEvent", ctypes.c_void_p),
        ]

    return _OVERLAPPED()


def _win_lock(fd: int, *, write: bool) -> None:
    """Acquire a real shared or exclusive blocking file lock on Windows via LockFileEx."""
    import ctypes

    ctypes_mod: Any = ctypes
    msvcrt_mod: Any = importlib.import_module("msvcrt")
    handle = msvcrt_mod.get_osfhandle(fd)
    overlapped = _win_overlapped()
    flags = _WIN_LOCKFILE_EXCLUSIVE_LOCK if write else 0
    ok = ctypes_mod.windll.kernel32.LockFileEx(
        ctypes_mod.c_void_p(handle),
        ctypes_mod.c_uint32(flags),
        ctypes_mod.c_uint32(0),
        ctypes_mod.c_uint32(1),
        ctypes_mod.c_uint32(0),
        ctypes_mod.byref(overlapped),
    )
    if not ok:
        raise ctypes_mod.WinError()


def _win_unlock(fd: int) -> None:
    import ctypes

    ctypes_mod: Any = ctypes
    msvcrt_mod: Any = importlib.import_module("msvcrt")
    handle = msvcrt_mod.get_osfhandle(fd)
    overlapped = _win_overlapped()
    ctypes_mod.windll.kernel32.UnlockFileEx(
        ctypes_mod.c_void_p(handle),
        ctypes_mod.c_uint32(0),
        ctypes_mod.c_uint32(1),
        ctypes_mod.c_uint32(0),
        ctypes_mod.byref(overlapped),
    )


HELD_LOCKS = threading.local()


@contextmanager
def vault_lock(root: str | Path, *, write: bool) -> Iterator[None]:
    # A separate lock inode survives replacement of the record; the OS releases
    # the lock on process exit, even if the process is killed.
    lock = inside_vault(root, ".second-brain.lock")
    held = getattr(HELD_LOCKS, "paths", {})
    if lock in held:
        if write and not held[lock]:
            raise RuntimeError("Нельзя изменять карточку во время чтения.")
        yield
        return
    mode = os.O_CREAT | os.O_RDWR if write else os.O_RDONLY
    try:
        fd = os.open(lock, mode | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileNotFoundError:
        if write:
            raise
        # Read-only and older vaults need no new file just to show their records.
        yield
        return
    locked_nt = False
    try:
        if os.name == "nt":
            _win_lock(fd, write=write)
            locked_nt = True
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        HELD_LOCKS.paths = {**held, lock: write}
        yield
    finally:
        HELD_LOCKS.paths = held
        if locked_nt:
            with suppress(OSError):
                _win_unlock(fd)
        os.close(fd)
