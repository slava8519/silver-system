"""Content-addressed originals shared by evidence and intake."""

from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
from typing import Mapping, TypedDict
import re

from . import storage

EXTENSIONS = {".md", ".txt"}
ARCHIVE_SUFFIX = re.compile(r"\.[a-z0-9]{1,16}\Z")


def bytes_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class PendingArrivals:
    """Hide only creations rollback would remove, including APFS spelling aliases."""

    def __init__(self, root: Path) -> None:
        self.paths: set[Path] = set()
        if not (root / storage.PENDING_JOURNAL).exists():
            return
        with storage.vault_lock(root, write=False):
            versions = storage.previous_versions(root)
            folders = {root / "Inbox", root / "Sources/Arrivals"}
            for path, (before, _) in versions.items():
                if before is not None or path.parent not in folders or path.is_symlink() or not path.is_file():
                    continue
                if storage.visible_version(path, path.read_bytes(), versions) is None:
                    self.paths.add(path)

    def __contains__(self, path: Path) -> bool:
        if not self.paths:
            return False
        return path in self.paths or (path.is_file() and any(path.samefile(entry) for entry in self.paths))


def decode_lines(data: bytes) -> list[str]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("Для разбора нужен текстовый файл в UTF-8.") from error
    if "\0" in text:
        raise ValueError("Во входящем файле обнаружены двоичные данные.")
    return text.splitlines()


def ensure_inbox_folders(root: str | Path) -> Path:
    root = Path(root).expanduser().resolve()
    for folder in ("Inbox", "Sources/Originals", "Sources/Processed"):
        if not storage.inside_vault(root, folder).is_dir():
            raise ValueError("Сначала подготовьте хранилище командой init.")
    return root


def read_metadata(path: Path) -> dict[str, str]:
    values = {}
    for row in storage.read_header(path).decode().splitlines()[1:-1]:
        field, _, value = row.partition(":")
        if field in {"type", "source_id", "inbox_path", "received_at", "date_basis"}:
            values[field] = storage.parse_scalar(value)
    return values


def receipt_name(values: Mapping[str, str], digest: str, kind: str) -> Path | None:
    """Match the receipt to its content ID and a visible Inbox path."""
    if values.get("type") != kind or values.get("source_id") != digest:
        return None
    name = Path(values.get("inbox_path", ""))
    if name.parts[:1] != ("Inbox",) or len(name.parts) < 2 or any(p.startswith(".") for p in name.parts):
        return None
    return name


def timestamp(value: object) -> datetime | None:
    """Return a stored ISO instant only when the UTC offset is known."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
        r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value,
    ):
        return None
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None


def parse_cutoff(value: str | None) -> datetime | None:
    """Read the same user-supplied boundary for materials and task changes."""
    if value is None:
        return None
    result = timestamp(value)
    if result is None or "." in value:
        raise ValueError("Укажите as_of с датой, временем и смещением UTC, например 2026-05-01T10:00:00+03:00.")
    return result


def arrival_time(root: Path, source_id: str, *, allow_legacy: bool = False) -> datetime | None:
    """Read only this original's receipt. Older review packets may use a bare received_at."""
    if not isinstance(source_id, str) or not re.fullmatch("[0-9a-f]{64}", source_id):
        return None
    try:
        path = storage.inside_vault(root, f"Sources/Arrivals/{source_id}.md")
        if not path.is_file() or path in PendingArrivals(root):
            return None
        meta = read_metadata(path)
    except (OSError, ValueError):
        return None
    if not (allow_legacy and set(meta) == {"received_at"}) and receipt_name(meta, source_id, "inbox_arrival") is None:
        return None
    return timestamp(meta.get("received_at"))


def original_path(root: str | Path, source_id: str, extension: str | None = None) -> Path:
    if not isinstance(source_id, str) or not re.fullmatch("[0-9a-f]{64}", source_id):
        raise ValueError("Некорректный ID оригинала.")
    folder = storage.inside_vault(root, "Sources/Originals")
    existing = []
    for entry in folder.glob(source_id + ".*"):
        if not ARCHIVE_SUFFIX.fullmatch(entry.name[len(source_id):]):
            continue
        file = storage.inside_vault(folder, entry.name)
        if not file.is_file():
            raise storage.ConflictError("Путь оригинала занят каталогом.")
        existing.append(file)
    if len(existing) > 1:
        raise storage.ConflictError("У источника несколько файлов с одним ID.")
    if existing:
        return existing[0]
    if extension is None:
        raise FileNotFoundError("Оригинал источника не найден.")
    suffix = extension if ARCHIVE_SUFFIX.fullmatch(extension) else ".bin"
    return storage.inside_vault(folder, source_id + suffix)


def original_text(root: str | Path, source_id: str) -> tuple[Path, list[str]]:
    """Return the original path and decoded lines after validating the archived bytes."""
    root = ensure_inbox_folders(root)
    path = original_path(root, source_id)
    if path.suffix not in EXTENSIONS:
        raise ValueError("Для просмотра архивного вложения откройте исходный файл.")
    raw = path.read_bytes()
    if bytes_digest(raw) != source_id:
        raise storage.ConflictError("Содержимое оригинала не совпадает с сохранённой версией.")
    return path, decode_lines(raw)


class OriginalLine(TypedDict):
    path: str
    start: int
    end: int
    text: str


def original_line(root: Path, source_id: str, line: int) -> OriginalLine:
    """Resolve a saved single-line citation without loading the intake service."""
    path, lines = original_text(root, source_id)
    if type(line) is not int or line < 1:
        raise ValueError("Укажите первую строку от 1 и количество строк от 1 до 80.")
    if line > max(1, len(lines)):
        raise ValueError(f"В документе только {len(lines)} строк.")
    if not lines:
        raise ValueError("Укажите существующую строку оригинала.")
    return {"path": path.relative_to(root).as_posix(), "start": line, "end": line, "text": lines[line - 1]}
