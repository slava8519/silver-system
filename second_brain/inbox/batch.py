"""Apply a Codex inbox review and keep owner questions in the source receipt."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Sequence, Union

from . import inbox, inbox_archive, inbox_core
from ..core import storage
from ..people import api as people
from .inbox_core import (
    DECISION_FIELDS,
    DIRECTION_ACTIONS,
    INITIAL_JOB,
    BATCH_MARKER,
    PROJECT_ACTIONS,
    read_journal,
    question_id,
)
from .routing import Routing
from .card_questions import CardQuestions
from .intake_history import stage_shared_event, remember_projections
from .linked_targets import needs_joint_write
from .receipt_visibility import private_excerpts, private_source_lines, response_mask, visible_step
from ..people.visibility_api import private_fact_lines


Action = dict[str, Any]
Journal = dict[str, dict[str, Any]]
RevisionChain = dict[tuple[str, str, str], str]
Destination = tuple[Union[str, int], ...]


def _source_bytes(raw: bytes | None) -> bytes:
    if raw is None:
        raise storage.ConflictError("Текст оригинала недоступен. Перечитайте входящий.")
    return raw


def _identity(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}:[0-9a-f]{20}", value):
        raise ValueError("Укажите ID вопроса из очереди владельца.")
    return value.split(":")[0]


class Batch:
    def __init__(self, root: Path | str) -> None:
        self.inbox = inbox.Inbox(root)
        self.root = self.inbox.root
        self.routing = Routing(self.root)

    def receipts(self) -> Iterator[tuple[str, Journal, Journal, dict[str, Any] | None]]:
        cache: dict[Path, Any] = {}
        for path in sorted(storage.inside_vault(self.root, "Sources/Processed").glob("*.md")):
            if re.fullmatch("[0-9a-f]{64}", path.stem):
                try:
                    raw = self.inbox.receipt_bytes(self.inbox.receipt(path.stem), path.stem)
                    jobs, questions = read_journal(raw, path.stem, root=self.root)
                    if questions:
                        protected = set(private_excerpts(raw, jobs)) | private_fact_lines(self.root, path.stem, cache=cache)
                        questions = {key: visible_step(q, protected) for key, q in questions.items()}
                    remainder = inbox.manual_remainder(raw, root=self.root, digest=path.stem)
                    win_rem = inbox_core.window_remaining(jobs)
                    if remainder or win_rem or questions or any(not job["done"] for job in jobs.values()):
                        archived = self.inbox.original_path(path.stem)
                        if inbox_core.file_digest(archived)[0] != path.stem:
                            raise storage.ConflictError("Архивный оригинал изменился. Проверьте сохранённую версию.")
                        if remainder:
                            remainder = {"path": remainder["path"], "revision": path.stem, "status": "remaining",
                                         "source_path": archived.relative_to(self.root).as_posix(),
                                         "remainingLines": len(remainder["lines"])}
                except (OSError, ValueError) as error:
                    receipt_path = path.relative_to(self.root).as_posix()
                    source = ""
                    try:
                        source = self.inbox.original_path(path.stem).relative_to(self.root).as_posix()
                    except (OSError, ValueError):
                        pass
                    identifier = question_id(path.stem, "damaged", 0)
                    damaged = {"id": identifier, "kind": "triage", "status": "damaged",
                               "reason": str(error), "revision": path.stem, "path": receipt_path,
                               "receipt_path": receipt_path, "source_path": source, "line": 0, "quote": ""}
                    jobs, questions, remainder = {}, {identifier: damaged}, None
                yield path.stem, jobs, questions, remainder

    @staticmethod
    def _pending_from_journal(digest: str, jobs: Journal, questions: Journal) -> list[dict[str, Any]]:
        if not jobs:
            return []
        first = jobs.get(INITIAL_JOB) or next(iter(jobs.values()))
        base = {"path": first["path"], "revision": digest, "source_path": first["source_path"]}
        if Path(first["path"]).suffix.lower() not in inbox.EXTENSIONS:
            base["attachment"] = True
        result = []
        win_rem = inbox_core.window_remaining(jobs)
        if win_rem and not inbox_core.unfinished_window(jobs):
            result.append({
                **base,
                "status": "remaining",
                "remainingLines": len(win_rem),
                "nextStart": win_rem[0],
                "chunked": True,
            })
        for name, job in jobs.items():
            if not job["done"]:
                item = {**base, "status": "resume"}
                win = inbox_core.parse_window_job(name)
                if win is not None:
                    item["window"] = [win[0], win[1]]
                elif name != INITIAL_JOB:
                    item["triage_id"] = name
                result.append(item)
        for item in questions.values():
            if item["status"] == "ready" and item["id"] not in jobs:
                result.append({**base, "status": "ready", "triage_id": item["id"], "line": item["line"],
                               "quote": item["quote"], "reason": item["reason"], "clarification": item["clarification"],
                               "clarification_revision": item["clarification_revision"]})
        return result

    def pending(self, *, include_cards: bool = True) -> list[dict[str, Any]]:
        result, seen = [], set()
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
            item = {"path": path.relative_to(self.root).as_posix(), "revision": digest,
                    "size": size, "status": "new"}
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
        result = [{**item, "applying": True} if item["id"] in jobs else item
                for _, jobs, questions, _ in self.receipts() for item in questions.values()]
        return result + CardQuestions(self.root).items() if include_cards else result

    def _append(self, path: Path, digest: str, event: Mapping[str, Any], label: str = "") -> None:
        self.inbox.append_review_locked(path, digest, [(event, label)])

    def resolve(self, identifier: str, clarification: str, *, revision: str | None = None) -> dict[str, Any]:
        digest = _identity(identifier)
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
            event = {"op": "clarify", "id": identifier, "clarification": clarification, "author": "owner"}
            if item["status"] == "ready":
                if revision is None:
                    raise storage.ConflictError("Уже сохранено другое уточнение. Для исправления укажите ревизию ответа.")
                event.update(op="correct", previous=revision)
            self._append(path, digest, event, f'- Уточнение владельца к строке {item["line"]}: {storage.markdown_label(clarification)}')
            revised = {**item, "status": "ready", "author": "owner", "retryable": False,
                       "clarification": clarification, "corrected": event["op"] == "correct",
                       "clarification_revision": inbox_core.bytes_digest(people.format_marker(BATCH_MARKER, event).encode())}
            return visible_step(revised, protected)

    @staticmethod
    def _review_conflicts(actions: Sequence[Action], digest: str) -> list[Action]:
        """Catch incompatible choices before either value is published to a card."""
        destinations: list[Destination | None] = []
        choices: dict[Destination, set[object]] = {}
        for action in actions:
            destination: Destination | None = None
            kind = action["kind"]
            if kind in DECISION_FIELDS:
                if ("rule_revision" not in action
                        or (action["rule_revision"] is not None and not people.is_single_line(action["rule_revision"]))
                        or not all(people.is_single_line(action.get(key)) for key in DECISION_FIELDS[kind])):
                    raise ValueError("У действия отсутствует обязательное текстовое поле или ревизия.")
                if kind == "person":
                    identity = people.selected_id(action.get("person"), digest)
                    destination = (kind, identity, action["direction"], action["fact_kind"], action["line"], action["quote"])
                    value = action["visibility"]
                elif kind in ("project_event", "direction_event", "direction_desk"):
                    if kind == "direction_desk" and action.get("summary") is not None:
                        raise ValueError("Для пункта «На столе» сводка summary не указывается.")
                    for field in ("text", "date", "reported_on", "summary"):
                        if action.get(field) is not None and not people.is_single_line(action[field]):
                            raise ValueError("Текст события, его дата и сводка должны занимать по одной строке.")
                    target = action["project"] if kind == "project_event" else action["direction"]
                    if "fact_key" in action and (not people.is_single_line(action["fact_key"]) or len(action["fact_key"]) > 120):
                        raise ValueError("Укажите непустой ключ факта до 120 символов в одной строке.")
                    if "targets" in action and (not isinstance(action["targets"], list)
                                                or not all(isinstance(t, dict) for t in action["targets"])):
                        raise ValueError("Для targets укажите список объектов.")
                    destination = (kind, target, action["line"], action["quote"], action.get("fact_key", ""))
                    value = (action.get("text") or action["quote"], action.get("date"), action.get("summary"),
                             json.dumps(action.get("sources") or [], sort_keys=True),
                             json.dumps(action.get("date_basis"), sort_keys=True), action.get("reported_on"),
                             json.dumps(action.get("reported_basis"), sort_keys=True),
                             json.dumps(action.get("targets") or [], sort_keys=True))
                else:
                    target = action["project"] if kind == "project" else action["direction"]
                    destination = (kind, target, action["field"])
                    value = action["value"]
                choices.setdefault(destination, set()).add(value)
            destinations.append(destination)
        reviewed, disputed = [], set()
        for action, destination in zip(actions, destinations):
            if not destination or len(choices[destination]) == 1:
                reviewed.append(action)
                continue
            conflict = (destination, action["line"], action["quote"])
            if conflict not in disputed:
                reasons = {"person": "Какую видимость назначить этому факту?",
                           "project": "Для одного поля предложены разные значения. Какое решение действует?",
                           "project_event": "Для одного фрагмента предложены разные записи события. Какую сохранить?",
                           "direction": "Для одного поля направления предложены разные значения. Какое решение действует?",
                           "direction_event": "Для одного фрагмента предложены разные записи события направления. Какую сохранить?",
                           "direction_desk": "Для одного фрагмента предложены разные пункты «На столе». Какой сохранить?"}
                reason = reasons[action["kind"]]
                reviewed.append({"kind": "triage", "line": action["line"], "quote": action["quote"], "reason": reason,
                                 **({"personal": True} if action["kind"] == "person" else {})})
                disputed.add(conflict)
        return reviewed

    def _transcribe(self, source: Mapping[str, str], text: str) -> dict[str, str]:
        folder = storage.inside_vault(self.root, "Inbox/Transcripts")
        if folder.exists() and not folder.is_dir():
            raise storage.ConflictError("Путь Inbox/Transcripts занят файлом. Уточните расположение расшифровки.")
        folder.mkdir(exist_ok=True)
        path = storage.inside_vault(folder, source["id"] + ".md")
        link = storage.markdown_link("исходного вложения", self.root / source["path"], folder)
        body = (f"# Расшифровка {link}\n\n" + text).encode("utf-8")
        with storage.staged_write(path, body) as staged:
            try:
                storage.link_exclusive(staged, path)
            except FileExistsError:
                if not path.is_file() or path.is_symlink() or path.read_bytes() != body:
                    raise storage.ConflictError("По этому пути уже лежит другая расшифровка. Сверьте её в Inbox.")
        return {"path": path.relative_to(self.root).as_posix()}

    @staticmethod
    def _actions(
        actions: list[Action], raw: bytes, question: Mapping[str, Any] | None, digest: str, remaining: set[int] | None = None,
        *, markdown: bool = True, window: tuple[int, int] | None = None, default_context: bool = False,
    ) -> list[Action]:
        try:
            lines = inbox_core.decode_lines(raw)
        except ValueError as error:
            if question and actions:
                if actions == [{"kind": "context", "line": 0, "quote": ""}]:
                    return actions
                raise ValueError("Содержимое файла недоступно для извлечения фактов.")
            if actions:
                raise ValueError("Для нечитаемого файла передайте пустой список действий.")
            return [{"kind": "triage", "line": 0, "quote": "", "reason": str(error)}]
        if remaining and max(remaining) > len(lines):
            raise storage.ConflictError("Квитанция указывает на отсутствующую строку оригинала.")
        covered = set()
        normalized = []
        for raw_action in actions:
            action = raw_action
            if (isinstance(action, dict) and action.get("kind") == "project_event"
                    and "project" in action and action.get("project") is None and action.get("direction")):
                action = {k: v for k, v in action.items() if k != "project"}
                action["kind"] = "direction_event"
            if not isinstance(action, dict) or action.get("kind") not in (*DECISION_FIELDS, "triage", "context"):
                raise ValueError("Укажите вид действия: person, project, project_event, direction, direction_event, direction_desk, triage или context.")
            number, quote = action.get("line"), action.get("quote", "")
            if (type(number) is not int or not 1 <= number <= len(lines) or not people.is_single_line(quote)
                    or quote not in lines[number - 1]):
                raise ValueError("Проверьте номер строки и дословную цитату в каждом действии.")
            if question and (number != question["line"] or quote not in question["quote"]):
                raise ValueError("Уточнение относится только к исходному отложенному фрагменту.")
            if window is not None:
                win_start, win_end = window
                if not win_start <= number <= win_end:
                    raise ValueError(f"Строка {number} выходит за пределы окна [{win_start}, {win_end}].")
                if remaining is not None and action["kind"] != "context" and number not in remaining and number in inbox.review_lines(lines, markdown=markdown):
                    raise storage.ConflictError("Эта строка уже разобрана или не входит в оставшиеся строки окна.")
            elif remaining is not None and number not in remaining:
                raise storage.ConflictError("Эта строка не входит в оставшиеся для разбора. Перечитайте очередь.")
            if "skip" in action and (type(action["skip"]) is not bool or action["kind"] != "context"):
                raise ValueError("Явный пропуск skip доступен только для контекста.")
            if "same_as" in action and (question and not question.get("retryable") or action["kind"] != "context" or action.get("skip")
                                        or action.get("personal") or action.get("visibility", "shared") != "shared"):
                raise ValueError("Для второго подтверждения укажите общую строку context без уточнений.")
            if (action["kind"] not in ("direction_event", "direction_desk", "project_event")
                    and (action.get("reported_on") is not None or action.get("reported_basis") is not None)):
                raise ValueError("Укажите дату сообщения для отдельного события или пункта «На столе» без same_as.")
            if action["kind"] == "triage" and not people.is_single_line(action.get("reason")):
                raise ValueError("Для вопроса владельцу нужна причина.")
            if "citedExcerpts" in action:
                raise ValueError("Укажите подтверждающие цитаты в sources события.")
            covered.add(number)
            normalized.append(action)
        reviewed = Batch._review_conflicts(normalized, digest)
        if question:
            if not actions:
                raise ValueError("Укажите действие для уточнённого фрагмента.")
            return reviewed
        candidates = inbox.review_lines(lines, markdown=markdown) if remaining is None else remaining
        if window is not None:
            candidates = {n for n in candidates if window[0] <= n <= window[1]}
        skipped: list[Action]
        if default_context:
            skipped = [{"kind": "context", "line": num, "quote": lines[num - 1].strip() or lines[num - 1]}
                       for num in sorted(candidates - covered)]
        else:
            skipped = [{"kind": "triage", "line": num, "quote": lines[num - 1],
                        "reason": "Для этой строки не указано подтверждённое действие."}
                       for num in sorted(candidates - covered)]
            # A selected excerpt is evidence only. Keep the rest of the line in review.
            citations: dict[int, list[str]] = {}
            for item in reviewed:
                if (item["kind"] not in ("direction_event", "project_event", "direction_desk")
                        or not isinstance(item.get("sources"), list)):
                    continue
                for ref in item["sources"]:
                    if (isinstance(ref, dict) and type(ref.get("line")) is int and "path" not in ref
                            and ref.get("source_id", digest) == digest and isinstance(ref.get("quote"), str)):
                        citations.setdefault(ref["line"], []).append(ref["quote"])
            for row in skipped:
                if row["line"] in citations:
                    row["citedExcerpts"] = citations[row["line"]]
        return [*reviewed, *skipped]

    def _person(
        self, action: Action, source: Mapping[str, str], incoming: Path, raw: bytes, owner_reviewed: bool,
    ) -> dict[str, str]:
        self.routing.validate_person(action)
        fact = {"kind": action.get("fact_kind"), "visibility": action.get("visibility"),
                "direction": action.get("direction"), "line": action["line"], "text": action["quote"]}
        choice = action.get("person")
        if isinstance(choice, dict) and choice.get("new") is True:
            candidates = people.People(self.root).candidates(choice.get("name", ""), limit=10)
            key = people.selected_id(choice, source["id"])
            if any(candidate["id"] != key for candidate in candidates) and not (owner_reviewed and choice.get("key")):
                raise storage.ConflictError("Найдена карточка с похожим именем. Уточните личность.")
        result = self.inbox.process_person(incoming, raw, source["id"], choice, [fact])
        return {"person": result["personId"], "path": result["person"]["path"]}

    def _step(
        self, action: Action, source: dict[str, str], incoming: Path, raw: bytes | None,
        chained: RevisionChain, question: Mapping[str, Any] | None, effects: list[tuple[Any, ...]],
    ) -> dict[str, Any]:
        kind = action["kind"]
        shared = needs_joint_write(self.root, action)
        if shared and kind == "context" and "same_as" in action:
            return stage_shared_event(self.root, action, source, chained, effects)
        if kind == "transcript":
            return self._transcribe(source, action["text"])
        if kind in PROJECT_ACTIONS:
            initial = action.get("expected_revision")
            project = action.get("project")
            if not isinstance(initial, str) or not isinstance(project, str):
                raise ValueError("Нужны ID проекта и прочитанная версия карточки.")
            key = ("project", project, initial)
            effective = {**action, "expected_revision": chained.get(key, initial)}
            if kind == "project":
                saved = self.routing.apply_project_locked(effective, source,
                                                          clarification=question.get("clarification") if question else None)
                detail = {"field": action["field"], "value": action["value"]}
            else:
                saved = (stage_shared_event(self.root, effective, source, chained, effects) if shared
                         else self.routing.apply_project_event_locked(effective, source))
                detail = {"eventId": saved["eventId"], "summaryStatus": saved["summaryStatus"], **saved.get("dateInfo", {})}
                if shared:
                    detail["projection"] = saved["projection"]
            return {"project": project, "path": saved["path"], **detail, "revision": saved["revision"],
                    "chain_revision": saved["chain_revision"], "initial_revision": initial}
        if kind in DIRECTION_ACTIONS:
            initial = action.get("expected_revision")
            direction = action.get("direction")
            if not isinstance(initial, str) or not isinstance(direction, str):
                raise ValueError("Нужны ID направления и прочитанная версия карточки.")
            key = ("direction", direction, initial)
            effective = {**action, "expected_revision": chained.get(key, initial)}
            if kind == "direction":
                saved = self.routing.apply_direction_locked(
                    effective, source,
                    clarification=question.get("clarification") if question else None,
                )
                detail = {"field": action["field"], "value": action["value"]}
            else:
                saved = (stage_shared_event(self.root, effective, source, chained, effects) if shared and kind == "direction_event"
                         else self.routing.apply_direction_event_locked(effective, source))
                detail = {"eventId": saved["eventId"], "summaryStatus": saved["summaryStatus"], **saved.get("dateInfo", {})}
                if "projection" in saved:
                    detail["projection"] = saved["projection"]
            return {"direction": direction, "path": saved["path"], **detail, "revision": saved["revision"],
                    "chain_revision": saved["chain_revision"], "initial_revision": initial}
        if kind == "person":
            return self._person(action, source, incoming, _source_bytes(raw), bool(question))
        return {"reason": action["reason"]} if kind == "triage" else {}

    @staticmethod
    def _result(job: Mapping[str, Any], source: Mapping[str, str], receipt: str) -> dict[str, Any]:
        steps = list(job["steps"].values())
        result = {"path": job["path"], "revision": source["id"], "source": source, "processedPath": receipt, "job": job["job"],
                "applied": [{k: v for k, v in s.items() if k != "projection"} for s in steps if s["kind"] in DECISION_FIELDS],
                "triage": [s for s in steps if s["kind"] == "triage"],
                "context": sum(s["kind"] == "context" for s in steps)}
        if any(a["kind"] == "context" and "same_as" in a for a in job["actions"]):
            result["corroboration"] = True
        if "window" in job:
            rem = job.get("remaining") or []
            result.update(
                window=list(job["window"]),
                remainingLines=len(rem),
                nextStart=rem[0] if rem else None,
                fileComplete=not rem,
            )
        for step in steps:
            if step["kind"] == "transcript":
                result["transcript"] = {"path": step["path"]}
        if job.get("retry"):
            result.update(retry=job["retry"], actor="ai")
        return result

    @storage.header_indexes()
    def retry(self, identifier: str, actions: list[dict[str, Any]]) -> dict[str, Any]:
        """Retry one failed technical action with its fresh evidence; no owner answer is recorded."""
        digest = _identity(identifier)
        plan = {"path": "", "revision": digest, "actions": actions, "triage_id": identifier}
        return self._finish(self._apply(plan, retry=True))

    @storage.header_indexes()
    def apply(self, plan: Mapping[str, Any]) -> dict[str, Any]:
        return self._finish(self._apply(plan))

    def _finish(self, result: Action) -> Action:
        from .intake_history import sync_intake
        if result.get("corroboration") or any("eventId" in step for step in result["applied"]):
            result["sync"] = sync_intake(self.root, result)
        protected = response_mask(self.root, result["revision"])
        for key in ("applied", "triage"):
            result[key] = [visible_step(row, protected) for row in result[key]]
        return {**result, **inbox_archive.finish_review(self.inbox, result["path"], result["revision"])}

    def _run_step(
        self, action: Action, source: dict[str, str], incoming: Path, raw: bytes | None,
        chained: RevisionChain, owner_answer: Mapping[str, Any] | None, effects: list[tuple[Any, ...]],
    ) -> Action:
        base = {"kind": action["kind"], "line": action["line"], "quote": action["quote"]}
        try:
            return {**base, **self._step(action, source, incoming, raw, chained, owner_answer, effects)}
        except (ValueError, FileNotFoundError) as error:
            effects.clear()
            code = inbox_core.retry_code(action, str(error))
            return {**base, "kind": "triage", "reason": str(error),
                    **({"reasonCode": code, "retryable": True} if code else {})}

    def _load_input(
        self, plan: Mapping[str, Any], digest: str, name: str, jobs: Journal,
        remainder: Mapping[str, Any] | None, window: tuple[int, int] | None,
    ) -> tuple[Path, Path, bytes | None, bool]:
        raw: bytes | None = None
        if jobs or remainder:
            first = (jobs.get(INITIAL_JOB) or next(iter(jobs.values()))) if jobs else (remainder or {})
            incoming = self.root / first["path"]  # An archived review uses this only as its source label.
            original = self.inbox.original_path(digest)
        else:
            if name != INITIAL_JOB and window is None:
                raise FileNotFoundError("Разбор для этого вопроса не найден.")
            incoming = self.inbox.incoming(plan["path"], attachments=True)
            original = self.inbox.original_path(digest, incoming.suffix.lower())
        attachment = incoming.suffix.lower() not in inbox.EXTENSIONS
        if attachment:
            if window is not None:
                raise ValueError("Оконный разбор поддерживается только для текстовых материалов.")
            if jobs:
                if inbox_core.file_digest(original)[0] != digest:
                    raise storage.ConflictError("Архивное вложение изменилось.")
            else:
                inbox_core.attachment_actions(plan["actions"], False)
                original = self.inbox.archive_attachment(incoming, digest)
        elif not jobs and not remainder:
            raw = incoming.read_bytes()
            if inbox_core.bytes_digest(raw) != digest:
                raise storage.ConflictError("Входящий изменился. Перечитайте его и проверьте строки.")
        if not attachment and original.exists():
            raw = original.read_bytes()
            if inbox_core.bytes_digest(raw) != digest:
                raise storage.ConflictError("Архивный оригинал изменился.")
        return incoming, original, raw, attachment

    def _apply(self, plan: Mapping[str, Any], *, retry: bool = False) -> dict[str, Any]:
        allowed_keys = {"path", "revision", "actions", "triage_id", "clarification_revision", "window", "default_context"}
        if (not isinstance(plan, dict) or plan.keys() - allowed_keys
                or not isinstance(plan.get("actions"), list) or not isinstance(plan.get("path"), str)):
            raise ValueError("Передайте path, revision и список actions для одного документа.")
        digest = plan.get("revision")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Нужна прочитанная ревизия входящего.")
        default_context = plan.get("default_context", False)
        if type(default_context) is not bool:
            raise ValueError("Укажите логическое значение default_context.")
        if "triage_id" in plan and _identity(plan["triage_id"]) != digest:
            raise ValueError("Вопрос относится к другому источнику.")
        receipt = self.inbox.receipt(digest)
        with storage.write_lock(self.root):
            previous = self.inbox.receipt_bytes(receipt, digest)
            jobs, questions = read_journal(previous, digest, root=self.root)
            remainder = inbox.manual_remainder(previous, root=self.root, digest=digest)
            if previous and not jobs and not remainder:
                raise storage.ConflictError("Этот источник уже разобран вручную.")
            name, window = inbox_core.review_job(plan, jobs)
            incoming, original, raw, attachment = self._load_input(plan, digest, name, jobs, remainder, window)
            source = {"id": digest, "path": original.relative_to(self.root).as_posix()}
            result_path = receipt.relative_to(self.root).as_posix()
            job = jobs.get(name)
            request_hash = inbox_core.bytes_digest(json.dumps([plan["actions"], default_context], sort_keys=True).encode())
            if job and plan["actions"] and job.get("requestHash", request_hash) != request_hash:
                raise storage.ConflictError("Для этого шага уже сохранено другое решение.")
            if retry and job and (not job.get("retry") or job["actions"] != plan["actions"]):
                raise storage.ConflictError("Для этого шага уже сохранено другое решение.")
            if job and job["done"]:
                return self._result(job, source, result_path)
            is_markdown = incoming.suffix.lower() == ".md"
            available_remaining: set[int] = set()
            if window is not None:
                if INITIAL_JOB in jobs:
                    raise storage.ConflictError("Этот источник уже разбирается полным пакетом.")
                win_rem = inbox_core.window_remaining(jobs)
                if win_rem is not None:
                    available_remaining = set(win_rem)
                elif job and "manualLines" in job:
                    available_remaining = set(job["manualLines"])
                elif remainder:
                    available_remaining = set(remainder["lines"])
                else:
                    available_remaining = inbox.review_lines(inbox_core.decode_lines(_source_bytes(raw)), markdown=is_markdown)
            if job is None:
                question = questions.get(name)
                if retry and not question:
                    raise FileNotFoundError("Открытый вопрос не найден.")
                retry_reason = inbox_core.retry_target(jobs, question, plan["actions"]) if retry and question else None
                if not retry and name != INITIAL_JOB and window is None and (not question or question["status"] != "ready"):
                    raise storage.ConflictError("Для повторного разбора дождитесь уточнения владельца.")
                if not retry and question and ("clarification_revision" in plan or question["corrected"]):
                    if plan.get("clarification_revision") != question["clarification_revision"]:
                        raise storage.ConflictError("Уточнение изменилось. Перечитайте ответ владельца перед разбором.")
                actions = (inbox_core.attachment_actions(plan["actions"], bool(question)) if attachment
                           else self._actions(
                               plan["actions"], _source_bytes(raw), question, digest,
                               available_remaining if window is not None else (set(remainder["lines"]) if remainder else None),
                               markdown=is_markdown, window=window, default_context=default_context,
                           ))
                if not original.exists():
                    with storage.staged_write(original, _source_bytes(raw)) as staged:
                        storage.link_exclusive(staged, original)
                event: Action = {"op": "begin", "job": name, "path": incoming.relative_to(self.root).as_posix(),
                                 "source_path": source["path"], "actions": actions, "requestHash": request_hash}
                if window is not None:
                    event["window"] = [window[0], window[1]]
                    if remainder:
                        event["manualLines"] = remainder["lines"]
                label = f"## Пакетный разбор (строки {window[0]}–{window[1]})" if window is not None else "## Пакетный разбор"
                if retry_reason:
                    event.update(retry=retry_reason, actor="ai")
                    label = f"## Технический повтор ИИ · строка {actions[0]['line']} · {retry_reason}"
                self._append(receipt, digest, event, label)
                job = {**event, "steps": {}}
            chained: RevisionChain = {}
            # Only these two actions leave all other files untouched. Flush their
            # individual journal entries together before the next external effect.
            pending: list[tuple[Mapping[str, Any], str]] = []
            for index, action in enumerate(job["actions"]):
                receipt_only = window is not None and action["kind"] in ("context", "triage") and "same_as" not in action
                if pending and not receipt_only:
                    self.inbox.append_review_locked(receipt, digest, pending)
                    pending.clear()
                result = job["steps"].get(index)
                if result is None:
                    owner_answer = None if job.get("retry") else questions.get(name)
                    effects: list[tuple[Any, ...]] = []
                    result = self._run_step(action, source, incoming, raw, chained, owner_answer, effects)
                    label = ""
                    if result["kind"] == "triage":
                        result.update(id=question_id(digest, name, index), path=job["path"],
                                      source_path=source["path"], revision=digest, status="open")
                        heading = "Техническая проверка" if result.get("retryable") else "Вопрос владельцу"
                        label = (f'- {heading} · строка {result["line"]} — {storage.markdown_label(result["quote"])}. '
                                 f'{storage.markdown_label(result["reason"])}')
                    elif result["kind"] in PROJECT_ACTIONS:
                        link = storage.markdown_link("Проект", self.root / result["path"], receipt.parent)
                        field = result.get("field", "событие")
                        label = f'- {link} · {field} · строка {result["line"]} — {storage.markdown_label(result["quote"])}'
                    elif result["kind"] in DIRECTION_ACTIONS:
                        link = storage.markdown_link("Направление", self.root / result["path"], receipt.parent)
                        field = result.get("field") or ("на столе" if result["kind"] == "direction_desk" else "событие")
                        label = f'- {link} · {field} · строка {result["line"]} — {storage.markdown_label(result["quote"])}'
                    elif result["kind"] == "transcript":
                        label = storage.markdown_link("Расшифровка для разбора", self.root / result["path"], receipt.parent)
                    step = {"op": "step", "job": name, "index": index, "result": result}
                    if receipt_only:
                        pending.append((step, label))
                    elif effects:
                        self.inbox.append_review_locked(receipt, digest, [(step, label)], effects=effects)
                    else:
                        self._append(receipt, digest, step, label)
                    job["steps"][index] = result
                if result["kind"] in PROJECT_ACTIONS:
                    chained[("project", result["project"], result["initial_revision"])] = result["chain_revision"]
                elif result["kind"] in DIRECTION_ACTIONS:
                    chained[("direction", result["direction"], result["initial_revision"])] = result["chain_revision"]
                if "projection" in result:
                    remember_projections(chained, action, result)
            if pending:
                self.inbox.append_review_locked(receipt, digest, pending)
            if window is not None:
                rem_after = sorted(n for n in available_remaining if not window[0] <= n <= window[1])
                job["remaining"] = rem_after
                self._append(
                    receipt, digest,
                    {"op": "end", "job": name, "remaining": rem_after},
                    "Окно разбора завершено." if rem_after else "Разбор завершён.",
                )
            else:
                self._append(receipt, digest, {"op": "end", "job": name}, "Разбор завершён.")
            return self._result(job, source, result_path)
