"""Content-addressed originals shared by evidence and intake."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TypedDict
import re

from . import storage

EXTENSIONS = {".md", ".txt"}
ARCHIVE_SUFFIX = re.compile(r"\.[a-z0-9]{1,16}\Z")


def bytes_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
