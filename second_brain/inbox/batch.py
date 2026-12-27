"""Apply a Codex inbox review and keep owner questions in the source receipt."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Sequence

from . import batch_apply, batch_models, inbox, inbox_core
from .batch_models import Action, Journal, RevisionChain
from .card_questions import CardQuestions
from .inbox_core import BATCH_MARKER, INITIAL_JOB, question_id, read_journal
from .receipt_visibility import private_excerpts, private_source_lines, visible_step
from .routing import Routing
from ..core import storage
from ..people import api as people
from ..people.visibility_api import private_fact_lines


class Batch:
    def __init__(self, root: Path | str, *, people_root: Path | str | None = None) -> None:
        self.inbox = inbox.Inbox(root)
        self.root = self.inbox.root
        self.people_root = Path(people_root).resolve() if people_root is not None else self.root
        self.routing = Routing(self.root)

    def receipts(self) -> Iterator[tuple[str, Journal, Journal, dict[str, Any] | None]]:
        cache: dict[Path, Any] = {}
        for path in sorted(storage.inside_vault(self.root, "Sources/Processed").glob("*.md")):
            if re.fullmatch("[0-9a-f]{64}", path.stem):
                try:
                    raw = self.inbox.receipt_bytes(self.inbox.receipt(path.stem), path.stem)
                    jobs, questions = read_journal(raw, path.stem, root=self.root)
                    if questions:
                        protected = set(private_excerpts(raw, jobs)) | private_fact_lines(self.people_root, path.stem, cache=cache)
                        questions = {key: visible_step(q, protected) for key, q in questions.items()}
                    remainder = inbox.manual_remainder(raw, root=self.root, digest=path.stem)
                    win_rem = inbox_core.window_remaining(jobs)
                    if remainder or win_rem or questions or any(not job["done"] for job in jobs.values()):
                        archived = self.inbox.original_path(path.stem)
                        if inbox_core.file_digest(archived)[0] != path.stem:
                            raise storage.ConflictError("Архивный оригинал изменился. Проверьте сохранённую версию.")
                        if remainder:
                            remainder = {
                                "path": remainder["path"], "revision": path.stem, "status": "remaining",
                                "source_path": archived.relative_to(self.root).as_posix(),
                                "remainingLines": len(remainder["lines"]),
                            }
                except (OSError, ValueError) as error:
                    receipt_path = path.relative_to(self.root).as_posix()
                    source = ""
                    try:
                        source = self.inbox.original_path(path.stem).relative_to(self.root).as_posix()
                    except (OSError, ValueError):
                        pass
                    identifier = question_id(path.stem, "damaged", 0)
                    damaged = {
                        "id": identifier, "kind": "triage", "status": "damaged",
                        "triageKind": "technical", "reasonCode": "storage_error", "retryable": False,
                        "reason": "Ошибка доступа к хранилищу при чтении квитанции.",
                        "revision": path.stem, "path": receipt_path,
                        "receipt_path": receipt_path, "source_path": source, "line": 0, "quote": "",
                    }
                    jobs, questions, remainder = {}, {identifier: damaged}, None
                yield path.stem, jobs, questions, remainder

    @staticmethod
    def _pending_from_journal(digest: str, jobs: Journal, questions: Journal) -> list[dict[str, Any]]:
        return batch_models.pending_from_journal(digest, jobs, questions)

    def pending(self, *, include_cards: bool = True) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        for digest, jobs, questions, remainder in self.receipts():
            seen.add(digest)
            if remainder:
                result.append(remainder)
            result.extend(self._pending_from_journal(digest, jobs, questions))
        for path in self.inbox.files():
            attachment = path.suffix.lower() not in inbox.EXTENSIONS
            try:
                if attachment:
                    digest, size = inbox_core.file_digest(path)
                else:
                    raw = path.read_bytes()
                    digest, size = inbox_core.bytes_digest(raw), len(raw)
            except FileNotFoundError:
                continue  # Obsidian moved this entry during the scan.
            if digest in seen:
                continue
            seen.add(digest)
            item: dict[str, Any] = {
                "path": path.relative_to(self.root).as_posix(), "revision": digest,
                "size": size, "status": "new",
            }
            if attachment:
                item.update(attachment=True, status="attachment")
            else:
                try:
                    inbox_core.decode_lines(raw)
                except ValueError as error:
                    item.update(status="unreadable", reason=str(error))
            result.append(item)
        return result + CardQuestions(self.root).items(ready=True) if include_cards else result

    def triage(self, *, include_cards: bool = True) -> list[dict[str, Any]]:
        result = [
            {**item, "applying": True} if item["id"] in jobs else item
            for _, jobs, questions, _ in self.receipts()
            for item in questions.values()
        ]
        return result + CardQuestions(self.root).items() if include_cards else result

    def _append(self, path: Path, digest: str, event: Mapping[str, Any], label: str = "") -> None:
        self.inbox.append_review_locked(path, digest, [(event, label)])

    def resolve(self, identifier: str, clarification: str, *, revision: str | None = None) -> dict[str, Any]:
        digest = batch_models.question_digest(identifier)
        if not people.is_single_line(clarification):
            raise ValueError("Введите уточнение для этого фрагмента в одной строке.")
        path = self.inbox.receipt(digest)
        with storage.write_lock(self.root):
            jobs, questions = read_journal(self.inbox.receipt_bytes(path, digest), digest, root=self.root)
            item = questions.get(identifier)
            if not item:
                raise FileNotFoundError("Открытый вопрос не найден.")
            if identifier in jobs:
                raise storage.ConflictError("Разбор уже начался. Сверьте результат перед следующей правкой.")
            if revision is not None and item.get("clarification_revision") != revision:
                raise storage.ConflictError("Уточнение изменилось. Перечитайте ответ владельца.")
            protected = private_source_lines(self.root, digest)
            if item.get("clarification") == clarification:
                return visible_step(item, protected)
            event: dict[str, Any] = {"op": "clarify", "id": identifier, "clarification": clarification, "author": "owner"}
            if item["status"] == "ready":
                if revision is None:
                    raise storage.ConflictError("Уже сохранено другое уточнение. Для исправления укажите ревизию ответа.")
                event.update(op="correct", previous=revision)
            self._append(path, digest, event, f'- Уточнение владельца к строке {item["line"]}: {storage.markdown_label(clarification)}')
            revised = {
                **item, "status": "ready", "author": "owner", "retryable": False,
                "clarification": clarification, "corrected": event["op"] == "correct",
                "clarification_revision": inbox_core.bytes_digest(people.format_marker(BATCH_MARKER, event).encode()),
            }
            return visible_step(revised, protected)

    @staticmethod
    def _review_conflicts(actions: Sequence[Action], digest: str) -> list[Action]:
        return batch_models.review_conflicts(actions, digest)

    @staticmethod
    def _actions(
        actions: list[Action], raw: bytes, question: Mapping[str, Any] | None, digest: str, remaining: set[int] | None = None,
        *, markdown: bool = True, window: tuple[int, int] | None = None, default_context: bool = False,
    ) -> list[Action]:
        return batch_models.normalize_actions(
            actions, raw, question, digest, remaining,
            markdown=markdown, window=window, default_context=default_context,
        )

    def _step(
        self, action: Action, source: dict[str, str], incoming: Path, raw: bytes | None,
        chained: RevisionChain, question: Mapping[str, Any] | None, effects: list[tuple[Any, ...]],
    ) -> dict[str, Any]:
        return batch_apply.execute_step(
            self.root, self.inbox, self.routing, action, source, incoming, raw, chained, question, effects,
        )

    @staticmethod
    def _result(job: Mapping[str, Any], source: Mapping[str, str], receipt: str) -> dict[str, Any]:
        return batch_models.format_batch_result(job, source, receipt)

    @storage.header_indexes()
    def retry(self, identifier: str, actions: list[dict[str, Any]]) -> dict[str, Any]:
        """Retry one failed technical action with its fresh evidence; no owner answer is recorded."""
        digest = batch_models.question_digest(identifier)
        plan = {"path": "", "revision": digest, "actions": actions, "triage_id": identifier}
        return self._finish(self._apply(plan, retry=True))

    @storage.header_indexes()
    def apply(self, plan: Mapping[str, Any], *, live_incoming: Path | None = None) -> dict[str, Any]:
        return self._finish(self._apply(plan), live_incoming=live_incoming)

    def _finish(self, result: Action, *, live_incoming: Path | None = None) -> Action:
        return batch_apply.finish_batch(
            self.root, self.inbox, result,
            people_root=self.people_root, live_incoming=live_incoming,
        )

    def _apply(self, plan: Mapping[str, Any], *, retry: bool = False) -> dict[str, Any]:
        return batch_apply.execute_apply(
            self.root, self.inbox, plan,
            append_fn=self._append, step_fn=self._step, retry=retry,
        )
