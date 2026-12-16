"""Path imports share one trust boundary across the CLI, MCP and org sync."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import sys

_DENIED = "Для импорта выберите обычный файл вне защищённых папок, без ссылок."
_SCOPE = "Выберите папку импорта SECOND_BRAIN_IMPORT_DIR при запуске MCP или загрузите файл через панель."
_PRIVATE = frozenset({"people", "settings", ".ssh", ".gnupg", ".aws", ".second-brain", ".agents",
                      ".codex", ".gemini", ".claude", ".config", ".git", ".env", ".second-brain-forecast-pending.json"})


def _absolute(path: Path) -> Path:
    path = path.expanduser()
    if ".." in path.parts or "\0" in str(path):
        raise ValueError(_DENIED)
    path = path.absolute()
    # Apple's system aliases are used by tempfile and drag and drop.
    if sys.platform == "darwin" and path.parts[:2] in (("/", "var"), ("/", "tmp")):
        path = Path("/private", *path.parts[1:])
    return path


def require_import_scope(raw: str, *, approved: bool) -> None:
    """A standalone server can import only from its operator-selected directory."""
    path = _absolute(Path(raw))
    if not Path(raw).expanduser().is_absolute():
        raise ValueError("Укажите полный путь к файлу для импорта.")
    if approved:
        return
    folder = os.environ.get("SECOND_BRAIN_IMPORT_DIR")
    if not folder or not Path(folder).expanduser().is_absolute():
        raise ValueError(_SCOPE)
    base = _absolute(Path(folder))
    if base == base.parent or base == path or not path.is_relative_to(base):
        raise ValueError(_SCOPE)


def _import_path(root: Path, raw: Path, *, allow_inbox: bool = False) -> Path:
    """Reject protected namespaces before opening the source. Never follow user aliases."""
    path = _absolute(raw)
    root = root.resolve(strict=True)
    names = [name.rstrip(" .").casefold() for name in path.parts]
    if any(name in _PRIVATE or name.startswith(".env.") for name in names):
        raise ValueError(_DENIED)
    home = os.environ.get("SECOND_BRAIN_GATEWAY_HOME")
    if home and path.is_relative_to(Path(home).expanduser().resolve()):
        raise ValueError(_DENIED)
    try:
        # Resolve case and normalization aliases on macOS too.
        for parent in path.parents:
            if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
                raise ValueError(_DENIED)
            if parent.samefile(root):
                rel = path.relative_to(parent)
                if not allow_inbox or rel.parts[0] != "Inbox" or len(rel.parts) < 2:
                    raise ValueError(_DENIED)
        if path.is_symlink():
            raise ValueError(_DENIED)
    except OSError as exc:
        raise ValueError(_DENIED) from exc
    return path


def _open(path: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        return os.open(path, flags)
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, directory)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, directory, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(path.name, flags, dir_fd=fd)
    finally:
        os.close(fd)


def read_import(root: Path, raw: Path, limit: int, *, allow_inbox: bool = False) -> bytes:
    """Read one bounded, uniquely linked regular file, using the checked handle."""
    path = _import_path(root, raw, allow_inbox=allow_inbox)
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ValueError(_DENIED)
        with os.fdopen(_open(path), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not os.path.samestat(before, info) or info.st_nlink != 1 or not stat.S_ISREG(info.st_mode):
                raise ValueError(_DENIED)
            data = stream.read(limit + 1)
    except OSError as exc:
        raise ValueError(_DENIED) from exc
    if len(data) > limit:
        raise ValueError(f"Файл превышает лимит импорта {limit // (1024 * 1024)} МиБ.")
    return data


def read_import_text(root: Path, raw: Path) -> str:
    """Read CLI report input or link reviews with the same protections as Inbox."""
    return read_import(root, raw, 16 * 1024 * 1024, allow_inbox=True).decode("utf-8")
