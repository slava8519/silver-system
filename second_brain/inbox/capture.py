"""Save a new text capture or an unchanged attachment in the selected Inbox."""

from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path, PureWindowsPath
from typing import Any

from ..core import state_store, storage
from ..core.import_files import read_import


MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024


class CaptureTooLarge(ValueError):
    """The submitted body exceeds the capture limit."""


class Capture:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).expanduser().resolve()

    def save_text(self, text: str, title: str | None = None, *, request_id: str | None = None) -> dict[str, Any]:
        if not isinstance(text, str) or not text.strip() or "\0" in text:
            raise ValueError("Введите непустой текст без нулевых символов.")
        if title is not None and not isinstance(title, str):
            raise ValueError("Название заметки должно быть текстом.")
        data = text.encode("utf-8")
        if len(data) > MAX_TEXT_BYTES:
            raise CaptureTooLarge("Текст превышает 1 МиБ. Сохраните его как файл и добавьте во входящие.")
        name = (title or "").strip() or "Заметка"
        if name.lower().endswith(".md"):
            name = name[:-3]
        stem = storage.safe_filename(name or "Заметка")
        if request_id is None:
            return self._save(stem, ".md", data)
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            raise ValueError("Укажите непустой request_id длиной до 128 символов.")
        key = sha256(request_id.encode()).hexdigest()
        return self._save(stem, ".md", data, key=key, title=title or "")

    def save_file(self, name: str, data: bytes) -> dict[str, Any]:
        if not isinstance(data, bytes):
            raise ValueError("Передайте содержимое файла.")
        if len(data) > MAX_FILE_BYTES:
            raise CaptureTooLarge("Размер файла превышает 32 МиБ.")
        if (not isinstance(name, str) or not name.strip(" .") or "/" in name or "\\" in name
                or "\0" in name or PureWindowsPath(name).drive):
            raise ValueError("Укажите имя файла без пути.")
        visible_name = name.strip(" .")
        suffix = Path(visible_name).suffix
        stem = visible_name[:-len(suffix)] if suffix else visible_name
        # Use the vault's filename policy on both parts, so shortening a long
        # basename still preserves the format. The prefix keeps a literal dot.
        extension = storage.safe_filename("x" + suffix)[1:].encode()[:64].decode(errors="ignore")
        return self._save(storage.safe_filename(stem), extension, data)

    def _save(
        self, stem: str, suffix: str, data: bytes, *, key: str | None = None, title: str = "",
    ) -> dict[str, Any]:
        from .inbox_activity import prepare_arrival, record_arrival
        from .inbox_archive import completed_original

        folder = storage.inside_vault(self.root, "Inbox")
        if not folder.is_dir():
            raise ValueError("Сначала подготовьте Inbox хранилища командой init.")
        digest = sha256(data).hexdigest()
        intent = sha256(digest.encode() + title.encode()).hexdigest() if key else None
        with storage.write_lock(self.root):
            stored = state_store.read_state(self.root, "capture", key) if key else None
            if stored is not None and (stored.get("intent") != intent or stored.get("revision") != digest):
                raise storage.ConflictError("Этот request_id уже использован для другого текста или заголовка.")
            try:
                reviewed = completed_original(self.root, digest)
            except (OSError, ValueError):
                if stored is not None:
                    raise
                # Preserve a new upload when an earlier review needs repair.
                reviewed = None
            if stored is not None and not reviewed:
                # Replay the historical receipt without recreating a renamed or removed file.
                previous = stored.get("path")
                if not isinstance(previous, str) or Path(previous).parent != Path("Inbox"):
                    raise storage.ConflictError("Проверьте квитанцию приёма текста и архив оригинала.")
                return {"path": previous, "size": len(data), "revision": digest}
            if key and stored is None:
                changes: list[tuple[Path, None, bytes]] = []
                if reviewed:
                    relative = reviewed.relative_to(self.root).as_posix()
                else:
                    target = folder / f"{stem}.md"
                    number = 1
                    while target.exists() or target.is_symlink():
                        number += 1
                        target = folder / f"{stem} ({number}).md"
                    relative = target.relative_to(self.root).as_posix()
                    changes.append((target, None, data))
                    arrival = prepare_arrival(self.root, relative, digest)
                    if arrival:
                        changes.append(arrival)
                receipt = state_store.state_path(self.root, "capture", key)
                payload = state_store.serialize("capture", key, {"intent": intent, "path": relative, "revision": digest})
                changes.append((receipt, None, payload))
                storage.publish_transaction(self.root, changes)
                if not reviewed:
                    return {"path": relative, "size": len(data), "revision": digest}
            if reviewed:
                return {"path": reviewed.relative_to(self.root).as_posix(), "size": len(data),
                        "revision": digest, "alreadyProcessed": True}
            with storage.staged_write(folder / stem, data) as staged:
                number = 0
                while True:
                    number += 1
                    name = (stem if number == 1 else f"{stem} ({number})") + suffix
                    target = storage.inside_vault(self.root, "Inbox") / name
                    try:
                        # Publish the complete file at a fresh name in one step.
                        storage.link_exclusive(staged, target)
                    except FileExistsError:
                        continue
                    published = target.stat()
                    relative = target.relative_to(self.root).as_posix()
                    try:
                        record_arrival(self.root, relative, digest)
                    except Exception:
                        if (not target.is_symlink() and target.is_file()
                                and os.path.samestat(target.stat(), published) and target.read_bytes() == data):
                            target.unlink()
                        raise
                    return {"path": relative, "size": len(data), "revision": digest}


def import_file(root: Path, source: Path, *, allow_inbox: bool = False) -> dict[str, Any]:
    data = read_import(root, source, MAX_FILE_BYTES, allow_inbox=allow_inbox)
    return Capture(root).save_file(source.name, data)
