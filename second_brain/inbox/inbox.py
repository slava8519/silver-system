"""Import confirmed passages from one inbox document into a person's record."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Sequence

from . import inbox_archive, inbox_core
from .receipt_visibility import private_excerpts, require_public_quote
from ..core import state_store, storage
from ..core.types import IntakeStepError
from ..people import api as people
from ..people.visibility_api import protect_fact_excerpts
from ..core.originals import original_line
from .inbox_core import (
    EXTENSIONS as EXTENSIONS,
    KINDS as KINDS,
    VISIBILITY as VISIBILITY,
    ARCHIVE_SUFFIX,
    REMAINDER_MARKER,
    TRANSCRIPT_HEADING_RE,
    bytes_digest,
    file_digest,
    frontmatter_formatting,
    decode_lines,
    manual_remainder as manual_remainder,
    review_lines as review_lines,
    without_remainder as without_remainder,
)
from ..core.storage import id_marker as _receipt_marker, markdown_label as _label, markdown_link as _link


OriginalText = tuple[Path, list[str]]
Directions = dict[str, tuple[str, Path]]


def _check_range(start: int, limit: int) -> None:
    if type(start) is not int or start < 1 or type(limit) is not int or limit < 1:
        raise ValueError("Укажите положительные целые числа для первой строки и количества строк.")


def _page(lines: Sequence[str], start: int, limit: int) -> dict[str, Any]:
    _check_range(start, limit)
    if start > max(1, len(lines)):
        raise ValueError(f"В документе только {len(lines)} строк.")
    offset = start - 1
    rows = [{"n": number, "text": text} for number, text in enumerate(lines[offset:offset + limit], start)]
    page: dict[str, Any] = {"total": len(lines), "lines": rows}
    if offset + limit < len(lines):
        page["nextStart"] = start + limit
    return page


class Inbox:
    def __init__(self, root: Path | str) -> None:
        self.root = inbox_core.ensure_inbox_folders(root)

    def incoming(self, name: str, *, attachments: bool = False, missing_ok: bool = False) -> Path:
        return inbox_core.incoming_path(self.root, name, attachments=attachments, missing_ok=missing_ok)

    def receipt(self, source_id: str) -> Path:
        return inbox_core.receipt_path(self.root, source_id)

    def original_path(self, source_id: str, extension: str | None = None) -> Path:
        return inbox_core.original_path(self.root, source_id, extension)

    def archive_attachment(self, incoming: Path, revision: str) -> Path:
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
            storage.link_exclusive(staged, target)
        return target

    def attachment(self, source_id: str) -> tuple[Path, bytes]:
        """Return the archived bytes for an explicit owner download."""
        path = self.original_path(source_id)
        if path.suffix in EXTENSIONS:
            raise ValueError("Укажите ID архивного вложения.")
        raw = path.read_bytes()
        if bytes_digest(raw) != source_id:
            raise storage.ConflictError("Содержимое вложения не совпадает с сохранённой версией.")
        return path, raw

    def files(self) -> Iterator[Path]:
        yield from inbox_core.list_inbox_files(self.root)

    def _review_status(self, digest: str) -> dict[str, bool]:
        receipt = self.receipt(digest)
        if not receipt.is_file():
            return {"processed": False}
        try:
            queued = manual_remainder(receipt.read_bytes(), root=self.root, digest=digest)
        except (ValueError, OSError):
            queued = None  # The owner can still open the incoming text; integrity checks explain the receipt.
        return {"processed": True, **({"remainingQueued": True} if queued else {})}

    def list_items(self) -> list[dict[str, Any]]:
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

    def preview(self, path: str, start: int = 1, limit: int = 30) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            file = self.incoming(path)
            data = file.read_bytes()
            revision = bytes_digest(data)
            return {"path": file.relative_to(self.root).as_posix(), "revision": revision,
                    **self._review_status(revision), **_page(decode_lines(data), start, limit)}

    def _facts(self, items: object, lines: Sequence[str]) -> tuple[list[dict[str, Any]], Directions]:
        if not isinstance(items, list) or not items:
            raise ValueError("Выберите хотя бы один подтверждённый фрагмент.")
        fields = {"kind", "visibility", "line", "text", "direction"}
        directions = {}
        facts: dict[tuple[str, str, int, str], dict[str, Any]] = {}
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
    def _receipt_inbox_path(raw: bytes) -> str | None:
        for line in raw.splitlines()[1:]:
            if line == b"---":
                break
            if line.startswith(b"inbox_path:"):
                return storage.parse_scalar(line.partition(b":")[2].decode())
        return None

    def receipt_bytes(self, path: Path, source_id: str) -> bytes | None:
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

    def append_review_locked(
        self, path: Path, digest: str, entries: Sequence[tuple[Mapping[str, Any], str]],
        *, effects: Sequence[tuple[Any, ...]] = (),
    ) -> None:
        """Publish a reviewed step and its staged consequences as one transaction."""
        if not entries:
            return
        event, _ = entries[0]
        previous = self.receipt_bytes(path, digest)
        retiring_remainder = (
            event["op"] == "begin"
            and (event["job"] == inbox_core.INITIAL_JOB or inbox_core.parse_window_job(event["job"]) is not None)
        )
        if previous is None:
            if event["op"] != "begin":
                raise storage.ConflictError("Разбор удалён во время записи.")
            relative = json.dumps(event["path"], ensure_ascii=False)
            original = storage.markdown_link("Оригинал", self.root / event["source_path"], path.parent)
            text = ('---\ntype: processed_source\nschema_version: 1\n'
                    f'source_id: "{digest}"\ninbox_path: {relative}\n---\n\n# Разбор входящего\n\n{original}\n')
        else:
            text = previous.decode("utf-8")
            if retiring_remainder and inbox_core.REMAINDER_MARKER in text:
                # Publish the batch job and retire the manual selection in the same receipt write.
                text = inbox_core.without_remainder(text)
        existing_state = inbox_core.load_receipt_state(self.root, digest) or {}
        events = list(existing_state.get("events", [])) if isinstance(existing_state.get("events"), list) else []
        events.extend(row for row, _ in entries)
        domains: dict[str, object] = {"events": events}
        if retiring_remainder and existing_state.get("remaining") is not None:
            domains["remaining"] = None
        s_path, s_before, s_after = state_store.prepare_domains(self.root, "receipt", digest, domains)
        labels = [label for _, label in entries if label]
        md_changed = previous is None or bool(labels) or (retiring_remainder and text != previous.decode("utf-8"))
        tx: list[tuple[Path, bytes | None, bytes] | tuple[Path, bytes | None, bytes, Path | None]] = []
        if md_changed:
            newline = storage.header_newline(previous or b"")
            if not text.endswith(("\n", "\r")):
                text += newline
            suffix = "".join(newline + label + newline for label in labels)
            content = (text + suffix).encode("utf-8")
            tx.append((path, previous, content))
        if s_after != s_before:
            tx.append((s_path, s_before, s_after, path if md_changed else None))
        storage.publish_transaction(self.root, [*effects, *tx])

    def _save_receipt(
        self, path: Path, previous: bytes | None, incoming: Path, source: Mapping[str, str],
        person: Mapping[str, str], facts: Sequence[Mapping[str, Any]], directions: Directions,
        old_queue: Mapping[str, object] | None, new_queue: Mapping[str, object] | None,
        tx: list[tuple[Any, ...]],
    ) -> None:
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
        if md_changed:
            newline = storage.header_newline(previous or b"")
            prefix = initial if initial.endswith(("\n", "\r")) else initial + newline
            suffix = (newline + newline.join(rows) + newline) if rows else ""
            content = (prefix + suffix).encode("utf-8")
            tx.append((path, previous, content))
        if state_changed:
            tx.append((s_path, s_before, s_after, path if md_changed else None))
        storage.publish_transaction(self.root, tx)

    def process(self, data: Mapping[str, Any]) -> dict[str, Any]:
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

    def process_person(
        self, incoming: Path, raw: bytes, digest: str, choice: object, items: object, *, remaining: str | None = None,
    ) -> dict[str, Any]:
        """Import one identity and its evidence under the caller's vault lock."""
        lines = decode_lines(raw)
        facts, directions = self._facts(items, lines)
        original = self.original_path(digest, incoming.suffix.lower())
        if original.exists() and original.read_bytes() != raw:
            raise storage.ConflictError("Содержимое сохранённого оригинала изменилось.")
        receipt = self.receipt(digest)
        previous = self.receipt_bytes(receipt, digest)
        jobs, _ = inbox_core.read_journal(previous, digest, root=self.root)
        protected = private_excerpts(previous, jobs)
        if any(f["visibility"] == "shared" for f in facts):
            protect_fact_excerpts(self.root, digest, protected)
        for fact in facts:
            if fact["visibility"] == "personal":
                protected.setdefault(fact["line"], []).append(_label(fact["text"]))
        for fact in facts:
            if fact["visibility"] == "shared":
                try:
                    require_public_quote(protected, fact["line"], fact["text"], lines[fact["line"] - 1])
                except storage.ConflictError as error:
                    raise inbox_core.StepConflictError(
                        str(error), reason_code="source_restricted", mask_reason=True,
                    ) from error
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
        source = {"id": digest, "path": original.relative_to(self.root).as_posix()}
        selected = {"id": person_id} if known_person else choice
        tx: list[tuple[Any, ...]] = [] if original.exists() else [(original, None, raw)]
        try:
            person, edits = service.prepare_import(selected, source, facts, confirmed_ids=confirmed)
        except FileNotFoundError as error:
            if known_person:
                raise inbox_core.StepConflictError(
                    "Карточка участника прежнего разбора удалена. Сверьте выбор человека.",
                    reason_code="invalid_target_link",
                ) from error
            raise IntakeStepError(str(error), reason_code="invalid_target_link") from error
        private = [fact for fact in facts if fact["visibility"] == "personal"]
        if private:
            # A failed receipt must never make an already classified private quote public.
            # Commit that protection first, then publish all shared facts with the receipt.
            protected_edits = edits
            if len(private) < len(facts):
                _, protected_edits = service.prepare_import(selected, source, private, confirmed_ids=confirmed)
                expected = {row[0]: row[1] for row in edits}
                if any(path not in expected or expected[path] != before for path, before, *_ in protected_edits):
                    raise storage.ConflictError("Карточка человека изменилась. Перечитайте её.")
            storage.publish_transaction(self.root, [*tx, *protected_edits])
            protected_bytes = {row[0]: row[2] for row in protected_edits}
            tx = [] if protected_edits == edits else [
                (path, protected_bytes.get(path, before), after, *pair) for path, before, after, *pair in edits
            ]
        else:
            tx.extend(edits)
        self._save_receipt(receipt, previous, incoming, source, person, facts, directions, old_queue, new_queue, tx)
        return {"source": source, "processedPath": receipt.relative_to(self.root).as_posix(),
                "personId": person["id"], "person": {key: person[key] for key in ("id", "name", "path")},
                "facts": len(facts), "remainingQueued": bool(new_queue)}

    def remaining(self, source_id: str, start: int = 1, limit: int = 20) -> dict[str, Any]:
        with storage.vault_lock(self.root, write=False):
            path, lines = self.original_text(source_id)
            _check_range(start, limit)
            queue = manual_remainder(self.receipt_bytes(self.receipt(source_id), source_id), root=self.root, digest=source_id)
            if queue is None:
                raise storage.ConflictError("У этого материала нет оставшихся строк для разбора.")
            numbers = [n for n in queue["lines"] if n >= start]
            if numbers and numbers[-1] > len(lines):
                raise storage.ConflictError("Квитанция указывает на отсутствующую строку оригинала.")
            return {"path": path.relative_to(self.root).as_posix(), "revision": source_id, "total": len(queue["lines"]),
                    "lines": [{"n": n, "text": lines[n - 1]} for n in numbers[:limit]],
                    "nextStart": numbers[limit] if len(numbers) > limit else None}

    def original_text(self, source_id: str) -> OriginalText:
        """Return the original path and decoded lines after validating the archived bytes."""
        return inbox_core.original_text(self.root, source_id)

    def original(self, source_id: str, start: int = 1, limit: int = 30) -> dict[str, Any]:
        """Explicit owner view of the archived document, including any personal passages."""
        path, lines = self.original_text(source_id)
        page = _page(lines, start, limit)
        attachment = TRANSCRIPT_HEADING_RE.fullmatch(lines[0]) if lines else None
        if attachment:
            page["attachmentId"] = attachment[1]
        return {"path": path.relative_to(self.root).as_posix(), "revision": source_id, **page}

    def evidence(self, source_id: str, line: int) -> dict[str, Any]:
        return dict(original_line(self.root, source_id, line))

    def fact_evidence(self, person_id: str, fact_id: str, personal: bool = False) -> dict[str, Any]:
        card = people.People(self.root).detail(person_id, personal=personal)
        fact = next((item for item in card["facts"] if item["id"] == fact_id), None)
        if not fact:
            raise FileNotFoundError("Фрагмент в выбранной области не найден.")
        return self.read_fact_quote(fact)

    def read_fact_quote(
        self, fact: Mapping[str, Any], *, originals: dict[str, OriginalText] | None = None
    ) -> dict[str, Any]:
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
