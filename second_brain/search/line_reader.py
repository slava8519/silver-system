"""Safe line-range reader for vault Markdown/text files and confirmed shared person lines."""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from ..core import archive_reader, storage
from ..core.card_fields import TASK_SCALARS
from ..planning.api import redact_task
from ..project_records.api import redact_card
from ..core.originals import bytes_digest, PendingArrivals
from ..core.storage import KINDS
from .source_visibility import PRIVATE_MARKER, original_matches, private_source_lines, redact_report

_READ_MD_FOLDERS = frozenset({*KINDS.values(), "Tasks", "Plans", "Reports"})
_READ_TEXT_EXTENSIONS = frozenset({".md", ".txt"})
MAX_READ_LINES = 200
MAX_READ_BYTES = 16 * 1024 * 1024


def validate_read_path(path: Any) -> tuple[str, str]:
    """Validate and categorize a vault-relative path for safe line reading."""
    if not isinstance(path, (str, Path)):
        raise ValueError("Укажите относительный путь к файлу хранилища.")
    raw = path.as_posix() if isinstance(path, Path) else path
    if not raw or "\\" in raw or any(ord(c) < 32 for c in raw):
        raise ValueError("Укажите относительный путь к файлу хранилища.")
    if PureWindowsPath(raw).drive or PurePosixPath(raw).is_absolute():
        raise ValueError("Нужен относительный путь внутри хранилища.")
    parts = raw.split("/")
    if any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise ValueError("Путь не должен содержать скрытых папок, точек или '..'.")
    relative = PurePosixPath(raw)
    suffix = relative.suffix.lower()
    if archive_reader.archive_path(raw):
        return raw, "archive"
    if raw == "Settings/Owner.md":
        return raw, "owner"
    if parts[0] == "People" and len(parts) >= 2 and suffix == ".md":
        return raw, "people"
    if parts[0] in _READ_MD_FOLDERS and len(parts) >= 2 and suffix == ".md":
        return raw, "text"
    if parts[0] == "Inbox" and len(parts) >= 2 and suffix in _READ_TEXT_EXTENSIONS:
        return raw, "text"
    if parts[:2] == ["Archive", "Tasks"] and len(parts) >= 3 and suffix == ".md":
        return raw, "text"
    if parts[:2] in (["Sources", "Originals"], ["Sources", "Extracted"]) and len(parts) >= 3 and suffix in _READ_TEXT_EXTENSIONS:
        return raw, "text"
    if parts[:2] == ["Sources", "Arrivals"]:
        raise ValueError(
            "Файлы Sources/Arrivals/ содержат только служебные метаданные даты поступления; "
            "для чтения текста используйте originalPath/path в Sources/Originals/ или Inbox/."
        )
    raise ValueError(
        "Путь находится за пределами разрешённых разделов чтения "
        "(Directions/, Projects/, Notes/, Tasks/, Plans/, Reports/, People/, Inbox/, "
        "Sources/Originals/, Sources/Extracted/, Archive/ProjectHistory/, Archive/DirectionHistory/, Archive/Tasks/, "
        "Settings/Owner.md). Если это импортированный исходник, ищите его копию в "
        "Sources/Originals/ через vault_search(scopes=[\"original\"])."
    )


def _read_regular_text(target: Path, relative_posix: str) -> tuple[str, bytes]:
    if not target.exists() and not target.is_symlink():
        raise FileNotFoundError(f"Файл не найден: {relative_posix}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(target, flags)
    except OSError as error:
        if target.is_symlink():
            raise ValueError("Путь к фрагменту содержит символическую ссылку.") from error
        if not target.exists():
            raise FileNotFoundError(f"Файл не найден: {relative_posix}") from error
        raise ValueError(f"Не удалось открыть файл: {relative_posix}") from error
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Ожидался обычный файл: {relative_posix}")
        if info.st_size > MAX_READ_BYTES:
            raise ValueError("Файл слишком большой для построчного чтения.")
        data = stream.read(MAX_READ_BYTES + 1)
    if len(data) > MAX_READ_BYTES:
        raise ValueError("Файл слишком большой для построчного чтения.")
    if b"\x00" in data:
        raise ValueError("Двоичный файл нельзя читать построчно.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("Файл не является корректным текстом UTF-8.") from error
    if "\0" in text:
        raise ValueError("Двоичный файл нельзя читать построчно.")
    return text, data


def document_text(
    root: Path, relative: str, *, records: dict[Path, Any] | None = None,
) -> tuple[str, str]:
    """Return original and currently shareable wording at identical line coordinates."""
    path = storage.inside_vault(root, relative)
    raw, data = _read_regular_text(path, relative)
    if relative.startswith("Reports/"):
        return raw, redact_report(root, path, raw)
    if archive_reader.archive_path(relative):
        archived = archive_reader.read_path(root, relative)
        return archived["raw"], redact_card(root, archived, records=records)["raw"]
    try:
        parsed, _ = storage.parse_record(
            path, data, kinds=("project", "direction", "task"), optional_scalars=TASK_SCALARS,
        )
    except storage.UnmanagedMarkdown:
        return raw, raw
    record = dict(parsed, raw=raw)
    redact = redact_task if record["type"] == "task" else redact_card
    return raw, redact(root, record, records=records)["raw"]


def read_lines(root: Path, path: str, start: int, end: int, *, numbered: bool = False) -> dict[str, Any]:
    """Safely read 1..200 lines from an allowed vault path or confirmed shared fact."""
    if type(start) is not int or type(end) is not int:
        raise ValueError("Укажите целые номера строк start и end.")
    if type(numbered) is not bool:
        raise ValueError("Укажите логическое значение для numbered.")
    if start < 1 or end < start or end - start + 1 > MAX_READ_LINES:
        raise ValueError(f"Укажите диапазон от 1 до {MAX_READ_LINES} строк, начиная с первой или позднее.")
    root_path = Path(root).expanduser()
    if root_path.is_symlink():
        raise ValueError("Путь к хранилищу не должен быть символической ссылкой.")
    resolved_root = root_path.resolve()
    if not resolved_root.is_dir():
        raise FileNotFoundError(f"Хранилище не найдено: {resolved_root}")
    relative_posix, category = validate_read_path(path)
    target = storage.inside_vault(resolved_root, relative_posix)
    if category in ("owner", "people"):
        # Only the People facade can resolve shared lines. Do not expose the size of private sections.
        if start != end:
            raise ValueError("Для карточки человека или профиля владельца укажите одну строку (start == end).")
        if not target.is_file() or target.stat().st_size > MAX_READ_BYTES:
            raise ValueError("Укажите одну подтверждённую общую строку карточки человека.")
        from ..people.api import Teams
        link = Teams(resolved_root).link_fragment(PurePosixPath(relative_posix), start, end)
        if link is not None:
            rendered = f"{start}: {link}" if numbered else link
            return {"path": relative_posix, "start": start, "end": start, "text": rendered}
        if category == "people":
            from ..people.api import People
            for fact in People(resolved_root).shared_facts(skipped=lambda _: None):
                if relative_posix == fact["path"] and start == fact["cardLine"]:
                    rendered = f"{start}: {fact['text']}" if numbered else fact["text"]
                    return {"path": relative_posix, "start": start, "end": start, "text": rendered}
        raise ValueError("Укажите одну подтверждённую общую строку карточки человека.")
    original = relative_posix.startswith(("Inbox/", "Sources/Originals/", "Sources/Extracted/"))
    with storage.vault_lock(resolved_root, write=False):
        if original:
            if relative_posix.startswith("Inbox/") and target in PendingArrivals(resolved_root):
                raise storage.ConflictError("Приём не завершён. Проверьте состояние операции перед продолжением.")
            text, data = _read_regular_text(target, relative_posix)
        else:
            _, text = document_text(resolved_root, relative_posix)
    lines = text.splitlines()
    total = len(lines)
    if start > total:
        raise ValueError(f"В файле только {total} строк.")
    actual_end = min(end, total)
    slice_lines = lines[start - 1 : actual_end]
    if original:
        digest = bytes_digest(data)
        if not original_matches(relative_posix, digest):
            raise storage.ConflictError("Архивный оригинал изменился.")
        protected = private_source_lines(resolved_root, digest)
        for number in range(start, actual_end + 1):
            if number in protected:
                if start == actual_end:
                    raise ValueError("Личная строка недоступна для общего чтения.")
                slice_lines[number - start] = PRIVATE_MARKER
    rendered = (
        "\n".join(f"{num}: {line}" for num, line in enumerate(slice_lines, start))
        if numbered
        else "\n".join(slice_lines)
    )
    return {
        "path": relative_posix,
        "start": start,
        "end": actual_end,
        "totalLines": total,
        "text": rendered,
    }
