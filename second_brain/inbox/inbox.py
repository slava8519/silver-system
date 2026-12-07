"""Import confirmed passages from one inbox document into a person's record."""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat

from . import inbox_archive, inbox_core
from ..core import state_store, storage
from ..people import people
from .inbox_core import (
    EXTENSIONS,
    KINDS,
    VISIBILITY,
    ARCHIVE_SUFFIX,
    HEADING_RE,
    REMAINDER_MARKER,
    SECTION_LABELS,
    TRANSCRIPT_HEADING_RE,
    bytes_digest,
    file_digest,
    frontmatter_formatting,
    decode_lines,
    manual_remainder,
    review_lines,
    without_remainder,
)
from ..core.storage import id_marker as _receipt_marker, markdown_label as _label, markdown_link as _link


def _page(lines, start, limit):
    if type(start) is not int or start < 1 or type(limit) is not int or not 1 <= limit <= 80:
        raise ValueError("Укажите первую строку от 1 и количество строк от 1 до 80.")
    if start > max(1, len(lines)):
        raise ValueError(f"В документе только {len(lines)} строк.")
    offset = start - 1
    return {"total": len(lines), "lines": [
        {"n": number, "text": text} for number, text in enumerate(lines[offset:offset + limit], start)
    ]}


class Inbox:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        for folder in ("Inbox", "Sources/Originals", "Sources/Processed"):
            if not storage.inside_vault(self.root, folder).is_dir():
                raise ValueError("Сначала подготовьте хранилище командой init.")

    def incoming(self, name, *, attachments=False, missing_ok=False):
        if not isinstance(name, str) or not name or "\0" in name:
            raise ValueError("Укажите путь к файлу в Inbox.")
        path = Path(name)
        if (path.is_absolute() or len(path.parts) < 2 or path.parts[0] != "Inbox"
                or any(part.startswith(".") for part in path.parts)):
            raise ValueError("Нужен относительный путь к файлу внутри Inbox.")
        if not attachments and path.suffix.lower() not in EXTENSIONS:
            raise ValueError("Для вложения откройте сам файл. Построчный просмотр доступен для Markdown и TXT.")
        file = storage.inside_vault(self.root, path)
        if not file.is_file() and not (missing_ok and not file.exists()):
            raise FileNotFoundError("Входящий файл не найден.")
        return file

    def receipt(self, source_id):
        return storage.inside_vault(self.root, Path("Sources/Processed") / (source_id + ".md"))

    def original_path(self, source_id, extension=None):
        if not isinstance(source_id, str) or not re.fullmatch("[0-9a-f]{64}", source_id):
            raise ValueError("Некорректный ID оригинала.")
        folder = storage.inside_vault(self.root, "Sources/Originals")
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

    def archive_attachment(self, incoming, revision):
        """Publish the exact version read by the reviewer under the caller's write lock."""
        target = self.original_path(revision, incoming.suffix.lower())
        if target.exists():
            if file_digest(incoming)[0] != revision or file_digest(target)[0] != revision:
                raise storage.ConflictError("Вложение или его оригинал изменились. Сверьте сохранённую версию.")
            return target
        with storage.staged_write(target, b"") as staged:
            with staged.open("wb") as output:
                digest, _ = file_digest(incoming, output)
                output.flush()
                os.fsync(output.fileno())
            if digest != revision:
                raise storage.ConflictError("Вложение изменилось. Откройте новую версию и повторите разбор.")
            os.link(staged, target)
        return target

    def attachment(self, source_id):
        """Return the archived bytes for an explicit owner download."""
        path = self.original_path(source_id)
        if path.suffix in EXTENSIONS:
            raise ValueError("Укажите ID архивного вложения.")
        raw = path.read_bytes()
        if bytes_digest(raw) != source_id:
            raise storage.ConflictError("Содержимое вложения не совпадает с сохранённой версией.")
        return path, raw

    def files(self):
        for parent, dirs, files in os.walk(storage.inside_vault(self.root, "Inbox")):
            parent = Path(parent)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink())
            for name in sorted(files):
                file = parent / name
                if name.startswith(".") or file.is_symlink() or not file.is_file():
                    continue
                yield file

    def _review_status(self, digest):
        receipt = self.receipt(digest)
        if not receipt.is_file():
            return {"processed": False}
        try:
            queued = manual_remainder(receipt.read_bytes(), root=self.root, digest=digest)
        except (ValueError, OSError):
            queued = None  # The owner can still open the incoming text; integrity checks explain the receipt.
        return {"processed": True, **({"remainingQueued": True} if queued else {})}

    def list_items(self):
        result = []
        for file in self.files():
            try:
                digest, size = file_digest(file)
            except FileNotFoundError:
                continue
            result.append({"path": file.relative_to(self.root).as_posix(), "size": size,
                           **self._review_status(digest),
                           **({"attachment": True} if file.suffix.lower() not in EXTENSIONS else {})})
        return result

    def preview(self, path, start=1, limit=30):
        file = self.incoming(path)
        data = file.read_bytes()
        revision = bytes_digest(data)
        return {"path": file.relative_to(self.root).as_posix(), "revision": revision,
                **self._review_status(revision), **_page(decode_lines(data), start, limit)}

    def _facts(self, items, lines):
        if not isinstance(items, list) or not items:
            raise ValueError("Выберите хотя бы один подтверждённый фрагмент.")
        fields = {"kind", "visibility", "line", "text", "direction"}
        directions = {}
        facts = {}
        for item in items:
            if not isinstance(item, dict) or item.keys() != fields:
                raise ValueError("Каждому фрагменту нужны вид, видимость, направление, строка и текст.")
            kind, scope, line = item["kind"], item["visibility"], item["line"]
            if not isinstance(kind, str) or kind not in KINDS or not isinstance(scope, str) or scope not in VISIBILITY:
                raise ValueError("Выберите вид и область видимости фрагмента.")
            if type(line) is not int or not 1 <= line <= len(lines):
                raise ValueError("Укажите существующую строку входящего.")
            text = item["text"]
            if (not isinstance(text, str) or not text.strip() or re.search(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]", text)
                    or text not in lines[line - 1]):
                raise ValueError(f"Фрагмент должен дословно входить в строку {line}.")
            direction = item["direction"]
            if not isinstance(direction, str) or not direction:
                raise ValueError("Укажите ID направления для каждого фрагмента.")
            if direction not in directions:
                path = storage.find_record(self.root, direction)
                record = storage.read_record(path)
                if record["type"] != "direction":
                    raise ValueError("Связь фрагмента должна вести к направлению.")
                directions[direction] = (record["title"], path)
            key = (kind, direction, line, text)
            if key in facts and facts[key]["visibility"] != scope:
                raise ValueError("Один и тот же фрагмент указан с разной видимостью.")
            facts[key] = item
        return list(facts.values()), directions

    @staticmethod
    def _receipt_inbox_path(raw):
        for line in raw.splitlines()[1:]:
            if line == b"---":
                break
            if line.startswith(b"inbox_path:"):
                return storage.parse_scalar(line.partition(b":")[2].decode())
        return None

    def receipt_bytes(self, path, source_id):
        if not path.exists():
            return None
        data = path.read_bytes()
        with io.BytesIO(data) as stream:
            if not storage.frontmatter_start(stream.readline()):
                raise storage.ConflictError("У существующего разбора изменилась шапка.")
            ids = []
            inbox_paths = []
            for raw in stream:
                line = raw.rstrip(b"\r\n")
                if line == b"---":
                    break
                if line.startswith(b"source_id:"):
                    ids.append(storage.parse_scalar(line.partition(b":")[2].decode("utf-8")))
                elif line.startswith(b"inbox_path:"):
                    inbox_paths.append(storage.parse_scalar(line.partition(b":")[2].decode("utf-8")))
            else:
                raise storage.ConflictError("У существующего разбора изменилась шапка.")
        if ids != [source_id]:
            raise storage.ConflictError("Существующий разбор указывает на другой источник.")
        if len(inbox_paths) > 1 or (inbox_paths and not inbox_core.is_stored_path(inbox_paths[0], "Inbox")):
            raise storage.ConflictError("У существующего разбора указан некорректный путь входящего.")
        return data

    def _save_receipt(self, path, previous, incoming, source, person, facts, directions, old_queue, new_queue):
        base = path.parent
        link_original = _link("Оригинал", self.root / source["path"], base)
        if previous is None:
            relative = incoming.relative_to(self.root).as_posix()
            initial = ("---\ntype: processed_source\nschema_version: 1\n"
                       f'source_id: "{source["id"]}"\ninbox_path: {json.dumps(relative, ensure_ascii=False)}\n'
                       f"---\n\n# Разбор входящего\n\n{link_original}\n\n## Подтверждённые фрагменты\n")
        else:
            initial = previous.decode("utf-8")
        known_participants, known_facts = inbox_core.receipt_participants_and_facts(self.root, previous, source["id"])
        next_participants = list(dict.fromkeys([*sorted(known_participants), person["id"]]))
        next_facts = list(dict.fromkeys(sorted(known_facts)))
        rows = []
        for fact in facts:
            fid = people.fact_id(person["id"], source["id"], fact)
            if fid in known_facts:
                continue
            next_facts.append(fid)
            name_link = _link(person["name"], self.root / person["path"], base)
            direction = _link(*directions[fact["direction"]], base)
            row = (f'- {name_link} · {KINDS[fact["kind"]]} · {direction} · {VISIBILITY[fact["visibility"]]}'
                   f' · строка {fact["line"]} — {_label(fact["text"])}')
            rows.append(row)
        if old_queue != new_queue and old_queue and REMAINDER_MARKER in initial:
            initial = without_remainder(initial)
        state_updates = {"participants": next_participants, "facts": next_facts, "remaining": new_queue}
        s_path, s_before, s_after = state_store.prepare_domains(self.root, "receipt", source["id"], state_updates)
        md_changed = bool(rows) or previous is None or (old_queue != new_queue and REMAINDER_MARKER in (previous.decode("utf-8") if previous else ""))
        state_changed = s_after != s_before
        if not md_changed and not state_changed:
            return
        tx = []
        if md_changed:
            newline = storage.header_newline(previous or b"")
            prefix = initial if initial.endswith(("\n", "\r")) else initial + newline
            suffix = (newline + newline.join(rows) + newline) if rows else ""
            content = (prefix + suffix).encode("utf-8")
            tx.append((path, previous, content))
        if state_changed:
            tx.append((s_path, s_before, s_after, path if md_changed else None))
        storage.publish_transaction(self.root, tx)

    def process(self, data):
        required = {"path", "revision", "person", "facts"}
        if (not isinstance(data, dict) or not required <= data.keys() <= required | {"remaining"}
                or data.get("remaining", "finish") not in ("queue", "finish")):
            raise ValueError("Передайте входящий файл, его прочитанную версию, участника и фрагменты.")
        with storage.write_lock(self.root):
            incoming = self.incoming(data["path"], missing_ok=True)
            if incoming.exists():
                raw = incoming.read_bytes()
            else:
                # A retry can arrive after the completed source has left Inbox.
                original = self.original_path(data["revision"])
                receipt = self.receipt_bytes(self.receipt(data["revision"]), data["revision"])
                if not receipt or data["path"] != self._receipt_inbox_path(receipt):
                    raise FileNotFoundError("Входящий файл не найден.")
                raw = original.read_bytes()
            digest = bytes_digest(raw)
            if data["revision"] != digest:
                raise storage.ConflictError("Входящий изменился. Перечитайте файл и снова выберите строки.")
            result = self.process_person(incoming, raw, digest, data["person"], data["facts"],
                                          remaining=data.get("remaining", "finish"))
        if "remaining" not in data:
            result.pop("remainingQueued")
        return {**result, **inbox_archive.finish_review(self, data["path"], digest)}

    def process_person(self, incoming, raw, digest, choice, items, *, remaining=None):
        """Import one identity and its evidence under the caller's vault lock."""
        lines = decode_lines(raw)
        facts, directions = self._facts(items, lines)
        original = self.original_path(digest, incoming.suffix.lower())
        if original.exists() and original.read_bytes() != raw:
            raise storage.ConflictError("Содержимое сохранённого оригинала изменилось.")
        receipt = self.receipt(digest)
        previous = self.receipt_bytes(receipt, digest)
        old_queue = manual_remainder(previous, root=self.root, digest=digest)
        new_queue = old_queue
        if remaining == "finish":
            new_queue = None
        elif remaining == "queue" and (previous is None or old_queue):
            candidates = set(old_queue["lines"]) if old_queue else review_lines(lines, markdown=incoming.suffix.lower() == ".md")
            candidates.difference_update(f["line"] for f in facts)
            label = old_queue["path"] if old_queue else incoming.relative_to(self.root).as_posix()
            new_queue = {"path": label, "lines": sorted(candidates)} if candidates else None
        service = people.People(self.root)
        person_id = people.selected_id(choice, digest)
        known_participants, known_facts = inbox_core.receipt_participants_and_facts(self.root, previous, digest)
        proposed = (people.fact_id(person_id, digest, fact) for fact in facts)
        confirmed = {key for key in proposed if key in known_facts}
        # Older receipts contain only fact IDs. A matching fact still proves the
        # person once existed, including when the original choice was "create".
        known_person = person_id in known_participants or bool(confirmed)
        try:
            person = service.resolve({"id": person_id} if known_person else choice, digest)
        except FileNotFoundError as error:
            if known_person:
                raise storage.ConflictError("Карточка участника прежнего разбора удалена. Сверьте выбор человека.") from error
            raise
        source = {"id": digest, "path": original.relative_to(self.root).as_posix()}
        if not original.exists():
            with storage.staged_write(original, raw) as staged:
                os.link(staged, original)
        service.apply(person, source, facts, confirmed_ids=confirmed)
        self._save_receipt(receipt, previous, incoming, source, person, facts, directions, old_queue, new_queue)
        return {"source": source, "processedPath": receipt.relative_to(self.root).as_posix(),
                "personId": person["id"], "person": {key: person[key] for key in ("id", "name", "path")},
                "facts": len(facts), "remainingQueued": bool(new_queue)}

    def remaining(self, source_id, start=1, limit=20):
        with storage.vault_lock(self.root, write=False):
            path, lines = self.original_text(source_id)
            if type(start) is not int or start < 1 or type(limit) is not int or not 1 <= limit <= 80:
                raise ValueError("Укажите положительный номер строки и размер страницы от 1 до 80.")
            queue = manual_remainder(self.receipt_bytes(self.receipt(source_id), source_id), root=self.root, digest=source_id)
            if queue is None:
                raise storage.ConflictError("У этого материала нет оставшихся строк для разбора.")
            numbers = [n for n in queue["lines"] if n >= start]
            if numbers and numbers[-1] > len(lines):
                raise storage.ConflictError("Квитанция указывает на отсутствующую строку оригинала.")
            return {"path": path.relative_to(self.root).as_posix(), "revision": source_id, "total": len(queue["lines"]),
                    "lines": [{"n": n, "text": lines[n - 1]} for n in numbers[:limit]],
                    "nextStart": numbers[limit] if len(numbers) > limit else None}

    def original_text(self, source_id):
        """Return the original path and decoded lines after validating the archived bytes."""
        path = self.original_path(source_id)
        if path.suffix not in EXTENSIONS:
            raise ValueError("Для просмотра архивного вложения откройте исходный файл.")
        raw = path.read_bytes()
        if bytes_digest(raw) != source_id:
            raise storage.ConflictError("Содержимое оригинала не совпадает с сохранённой версией.")
        return path, decode_lines(raw)

    def original(self, source_id, start=1, limit=30):
        """Explicit owner view of the archived document, including any personal passages."""
        path, lines = self.original_text(source_id)
        page = _page(lines, start, limit)
        attachment = TRANSCRIPT_HEADING_RE.fullmatch(lines[0]) if lines else None
        if attachment:
            page["attachmentId"] = attachment[1]
        return {"path": path.relative_to(self.root).as_posix(), "revision": source_id, **page}

    def evidence(self, source_id, line):
        original = self.original(source_id, start=line, limit=1)
        if not original["lines"]:
            raise ValueError("Укажите существующую строку оригинала.")
        return {"path": original["path"], "start": line, "end": line, "text": original["lines"][0]["text"]}

    def fact_evidence(self, person_id, fact_id, personal=False):
        card = people.People(self.root).detail(person_id, personal=personal)
        fact = next((item for item in card["facts"] if item["id"] == fact_id), None)
        if not fact:
            raise FileNotFoundError("Фрагмент в выбранной области не найден.")
        return self.read_fact_quote(fact)

    def read_fact_quote(self, fact, *, originals=None):
        source_id, line = fact["sourceId"], fact["line"]
        if originals is not None and source_id in originals:
            path, lines = originals[source_id]
        else:
            path, lines = self.original_text(source_id)
            if originals is not None:
                originals[source_id] = path, lines
        if not 1 <= line <= len(lines) or not fact["quote"] or fact["quote"] not in lines[line - 1]:
            raise storage.ConflictError("Цитата не совпадает со строкой оригинала.")
        return {"path": path.relative_to(self.root).as_posix(), "start": line, "end": line, "text": fact["quote"]}
