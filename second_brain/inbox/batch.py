"""Apply a Codex inbox review and keep owner questions in the source receipt."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from . import inbox, inbox_archive, inbox_core
from ..core import state_store, storage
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


def _identity(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}:[0-9a-f]{20}", value):
        raise ValueError("Укажите ID вопроса из очереди владельца.")
    return value.split(":")[0]


class Batch:
    def __init__(self, root):
        self.inbox = inbox.Inbox(root)
        self.root = self.inbox.root
        self.routing = Routing(self.root)

    def receipts(self):
        for path in sorted(storage.inside_vault(self.root, "Sources/Processed").glob("*.md")):
            if re.fullmatch("[0-9a-f]{64}", path.stem):
                try:
                    raw = self.inbox.receipt_bytes(self.inbox.receipt(path.stem), path.stem)
                    jobs, questions = read_journal(raw, path.stem, root=self.root)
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
    def _pending_from_journal(digest, jobs, questions):
        if not jobs:
            return []
        first = jobs.get(INITIAL_JOB) or next(iter(jobs.values()))
        base = {"path": first["path"], "revision": digest, "source_path": first["source_path"]}
        if Path(first["path"]).suffix.lower() not in inbox.EXTENSIONS:
            base["attachment"] = True
        result = []
        win_rem = inbox_core.window_remaining(jobs)
        if win_rem:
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

    def pending(self):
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
        return result

    def triage(self):
        return [{**item, "applying": True} if item["id"] in jobs else item
                for _, jobs, questions, _ in self.receipts() for item in questions.values()]

    def _append(self, path, digest, event, label=""):
        previous = self.inbox.receipt_bytes(path, digest)
        retiring_remainder = (
            event["op"] == "begin"
            and (event["job"] == INITIAL_JOB or inbox_core.parse_window_job(event["job"]) is not None)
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
                text = inbox.without_remainder(text)
        existing_state = inbox_core.load_receipt_state(self.root, digest) or {}
        events = list(existing_state.get("events", [])) if isinstance(existing_state.get("events"), list) else []
        events.append(event)
        domains = {"events": events}
        if retiring_remainder and existing_state.get("remaining") is not None:
            domains["remaining"] = None
        s_path, s_before, s_after = state_store.prepare_domains(self.root, "receipt", digest, domains)
        md_changed = previous is None or bool(label) or (retiring_remainder and inbox_core.REMAINDER_MARKER in (previous.decode("utf-8") if previous else ""))
        tx = []
        if md_changed:
            newline = storage.header_newline(previous or b"")
            if not text.endswith(("\n", "\r")):
                text += newline
            suffix = (newline + label + newline) if label else ""
            content = (text + suffix).encode("utf-8")
            tx.append((path, previous, content))
        if s_after != s_before:
            tx.append((s_path, s_before, s_after, path if md_changed else None))
        storage.publish_transaction(self.root, tx)

    def resolve(self, identifier, clarification, *, revision=None):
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
            if item.get("clarification") == clarification:
                return item
            event = {"op": "clarify", "id": identifier, "clarification": clarification}
            if item["status"] == "ready":
                if revision is None:
                    raise storage.ConflictError("Уже сохранено другое уточнение. Для исправления укажите ревизию ответа.")
                event.update(op="correct", previous=revision)
            self._append(path, digest, event, f'- Уточнение владельца к строке {item["line"]}: {storage.markdown_label(clarification)}')
            return {**item, "status": "ready", "clarification": clarification, "corrected": event["op"] == "correct",
                    "clarification_revision": inbox_core.bytes_digest(people.format_marker(BATCH_MARKER, event).encode())}

    @staticmethod
    def _review_conflicts(actions, digest):
        """Catch incompatible choices before either value is published to a card."""
        destinations, choices = [], {}
        for action in actions:
            destination = None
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
                    for field in ("text", "date", "summary"):
                        if action.get(field) is not None and not people.is_single_line(action[field]):
                            raise ValueError("Текст события, его дата и сводка должны занимать по одной строке.")
                    target = action["project"] if kind == "project_event" else action["direction"]
                    destination = (kind, target, action["line"], action["quote"])
                    value = (action.get("text") or action["quote"], action.get("date"), action.get("summary"))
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
                reviewed.append({"kind": "triage", "line": action["line"], "quote": action["quote"], "reason": reason})
                disputed.add(conflict)
        return reviewed

    @staticmethod
    def _attachment_actions(actions, question):
        empty = {"line": 0, "quote": ""}
        if not actions:
            return [{**empty, "kind": "triage", "reason": "Как разобрать это вложение? Нужны текст или уточнение."}]
        if len(actions) == 1 and isinstance(actions[0], dict):
            action = actions[0]
            if action == {**empty, "kind": "context"} and question:
                return actions
            if action.get("quote") == "" and type(action.get("line")) is int and action["line"] == 0:
                if action.get("kind") == "triage" and people.is_single_line(action.get("reason")):
                    return actions
                if action.get("kind") == "transcript":
                    text = action.get("text")
                    if isinstance(text, str) and text.strip() and "\0" not in text:
                        return actions
        raise ValueError("Для вложения нужна одна расшифровка или вопрос со строкой 0 и пустой цитатой.")

    def _transcribe(self, source, text):
        folder = storage.inside_vault(self.root, "Inbox/Transcripts")
        if folder.exists() and not folder.is_dir():
            raise storage.ConflictError("Путь Inbox/Transcripts занят файлом. Уточните расположение расшифровки.")
        folder.mkdir(exist_ok=True)
        path = storage.inside_vault(folder, source["id"] + ".md")
        link = storage.markdown_link("исходного вложения", self.root / source["path"], folder)
        body = (f"# Расшифровка {link}\n\n" + text).encode("utf-8")
        with storage.staged_write(path, body) as staged:
            try:
                os.link(staged, path)
            except FileExistsError:
                if not path.is_file() or path.is_symlink() or path.read_bytes() != body:
                    raise storage.ConflictError("По этому пути уже лежит другая расшифровка. Сверьте её в Inbox.")
        return {"path": path.relative_to(self.root).as_posix()}

    @staticmethod
    def _actions(actions, raw, question, digest, remaining=None, *, markdown=True, window=None, default_context=False):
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
        win_start, win_end = window if window is not None else (None, None)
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
            number, quote = action.get("line"), action.get("quote")
            if (type(number) is not int or not 1 <= number <= len(lines) or not people.is_single_line(quote)
                    or quote not in lines[number - 1]):
                raise ValueError("Проверьте номер строки и дословную цитату в каждом действии.")
            if question and (number != question["line"] or quote not in question["quote"]):
                raise ValueError("Уточнение относится только к исходному отложенному фрагменту.")
            if window is not None:
                if not win_start <= number <= win_end:
                    raise ValueError(f"Строка {number} выходит за пределы окна [{win_start}, {win_end}].")
                if remaining is not None and action["kind"] != "context" and number not in remaining and number in inbox.review_lines(lines, markdown=markdown):
                    raise storage.ConflictError("Эта строка уже разобрана или не входит в оставшиеся строки окна.")
            elif remaining is not None and number not in remaining:
                raise storage.ConflictError("Эта строка не входит в оставшиеся для разбора. Перечитайте очередь.")
            if action["kind"] == "triage" and not people.is_single_line(action.get("reason")):
                raise ValueError("Для вопроса владельцу нужна причина.")
            covered.add(number)
            normalized.append(action)
        reviewed = Batch._review_conflicts(normalized, digest)
        if question:
            if not actions:
                raise ValueError("Укажите действие для уточнённого фрагмента.")
            return reviewed
        candidates = inbox.review_lines(lines, markdown=markdown) if remaining is None else remaining
        if window is not None:
            candidates = {n for n in candidates if win_start <= n <= win_end}
        if default_context:
            skipped = [{"kind": "context", "line": num, "quote": lines[num - 1].strip() or lines[num - 1]}
                       for num in sorted(candidates - covered)]
        else:
            skipped = [{"kind": "triage", "line": num, "quote": lines[num - 1],
                        "reason": "Для этой строки не указано подтверждённое действие."}
                       for num in sorted(candidates - covered)]
        return [*reviewed, *skipped]

    def _person(self, action, source, incoming, raw, owner_reviewed):
        self.routing.validate_person(action)
        fact = {"kind": action.get("fact_kind"), "visibility": action.get("visibility"),
                "direction": action.get("direction"), "line": action["line"], "text": action["quote"]}
        choice = action.get("person")
        if isinstance(choice, dict) and choice.get("new") is True:
            candidates = people.People(self.root).candidates(choice.get("name"), limit=10)
            key = people.selected_id(choice, source["id"])
            if any(candidate["id"] != key for candidate in candidates) and not (owner_reviewed and choice.get("key")):
                raise storage.ConflictError("Найдена карточка с похожим именем. Уточните личность.")
        result = self.inbox.process_person(incoming, raw, source["id"], choice, [fact])
        return {"person": result["personId"], "path": result["person"]["path"]}

    def _step(self, action, source, incoming, raw, chained, question):
        kind = action["kind"]
        if kind == "transcript":
            return self._transcribe(source, action["text"])
        if kind in PROJECT_ACTIONS:
            initial = action.get("expected_revision")
            project = action.get("project")
            if not isinstance(initial, str) or not isinstance(project, str):
                raise ValueError("Нужны ID проекта и прочитанная версия карточки.")
            key = (project, initial)
            effective = {**action, "expected_revision": chained.get(key, initial)}
            if kind == "project":
                saved = self.routing.apply_project_locked(effective, source,
                                                          clarification=question.get("clarification") if question else None)
                detail = {"field": action["field"], "value": action["value"]}
            else:
                saved = self.routing.apply_project_event_locked(effective, source)
                detail = {"eventId": saved["eventId"], "summaryStatus": saved["summaryStatus"]}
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
                saved = self.routing.apply_direction_event_locked(effective, source)
                detail = {"eventId": saved["eventId"], "summaryStatus": saved["summaryStatus"]}
            return {"direction": direction, "path": saved["path"], **detail, "revision": saved["revision"],
                    "chain_revision": saved["chain_revision"], "initial_revision": initial}
        if kind == "person":
            return self._person(action, source, incoming, raw, bool(question))
        return {"reason": action["reason"]} if kind == "triage" else {}

    @staticmethod
    def _result(job, source, receipt):
        steps = list(job["steps"].values())
        result = {"path": job["path"], "revision": source["id"], "source": source, "processedPath": receipt,
                "applied": [s for s in steps if s["kind"] in DECISION_FIELDS],
                "triage": [s for s in steps if s["kind"] == "triage"],
                "context": sum(s["kind"] == "context" for s in steps)}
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
        return result

    def apply(self, plan):
        result = self._apply(plan)
        return {**result, **inbox_archive.finish_review(self.inbox, result["path"], result["revision"])}

    def _apply(self, plan):
        allowed_keys = {"path", "revision", "actions", "triage_id", "clarification_revision", "window", "default_context"}
        if (not isinstance(plan, dict) or plan.keys() - allowed_keys
                or not isinstance(plan.get("actions"), list) or not isinstance(plan.get("path"), str)):
            raise ValueError("Передайте path, revision и список actions для одного документа.")
        digest = plan.get("revision")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Нужна прочитанная ревизия входящего.")
        window = plan.get("window")
        default_context = bool(plan.get("default_context", False))
        if window is not None:
            if (not isinstance(window, (list, tuple)) or len(window) != 2
                    or type(window[0]) is not int or type(window[1]) is not int
                    or not 1 <= window[0] <= window[1]):
                raise ValueError("Для оконного разбора укажите window: [start_line, end_line].")
            if "triage_id" in plan:
                raise ValueError("Нельзя одновременно указывать window и triage_id.")
            window = (window[0], window[1])
            name = inbox_core.window_job_name(*window)
        else:
            name = plan.get("triage_id", INITIAL_JOB)
            if name != INITIAL_JOB and _identity(name) != digest:
                raise ValueError("Вопрос относится к другому источнику.")
        receipt = self.inbox.receipt(digest)
        with storage.write_lock(self.root):
            previous = self.inbox.receipt_bytes(receipt, digest)
            jobs, questions = read_journal(previous, digest, root=self.root)
            remainder = inbox.manual_remainder(previous, root=self.root, digest=digest)
            if previous and not jobs and not remainder:
                raise storage.ConflictError("Этот источник уже разобран вручную.")
            raw = None
            if jobs or remainder:
                first = (jobs.get(INITIAL_JOB) or next(iter(jobs.values()))) if jobs else remainder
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
                    self._attachment_actions(plan["actions"], None)
                    original = self.inbox.archive_attachment(incoming, digest)
            elif not jobs and not remainder:
                raw = incoming.read_bytes()
                if inbox_core.bytes_digest(raw) != digest:
                    raise storage.ConflictError("Входящий изменился. Перечитайте его и проверьте строки.")
            if not attachment and original.exists():
                raw = original.read_bytes()
                if inbox_core.bytes_digest(raw) != digest:
                    raise storage.ConflictError("Архивный оригинал изменился.")
            source = {"id": digest, "path": original.relative_to(self.root).as_posix()}
            result_path = receipt.relative_to(self.root).as_posix()
            job = jobs.get(name)
            if job and job["done"]:
                return self._result(job, source, result_path)
            is_markdown = incoming.suffix.lower() == ".md"
            available_remaining = None
            if window is not None:
                if INITIAL_JOB in jobs:
                    raise storage.ConflictError("Этот источник уже разбирается полным пакетом.")
                win_rem = inbox_core.window_remaining(jobs)
                if win_rem is not None:
                    available_remaining = set(win_rem)
                elif remainder:
                    available_remaining = set(remainder["lines"])
                else:
                    available_remaining = inbox.review_lines(inbox_core.decode_lines(raw), markdown=is_markdown)
            if job is None:
                question = questions.get(name)
                if name != INITIAL_JOB and window is None and (not question or question["status"] != "ready"):
                    raise storage.ConflictError("Для повторного разбора дождитесь уточнения владельца.")
                if question and ("clarification_revision" in plan or question["corrected"]):
                    if plan.get("clarification_revision") != question["clarification_revision"]:
                        raise storage.ConflictError("Уточнение изменилось. Перечитайте ответ владельца перед разбором.")
                actions = (self._attachment_actions(plan["actions"], question) if attachment
                           else self._actions(
                               plan["actions"], raw, question, digest,
                               available_remaining if window is not None else (set(remainder["lines"]) if remainder else None),
                               markdown=is_markdown, window=window, default_context=default_context,
                           ))
                if not original.exists():
                    with storage.staged_write(original, raw) as staged:
                        os.link(staged, original)
                event = {"op": "begin", "job": name, "path": incoming.relative_to(self.root).as_posix(),
                         "source_path": source["path"], "actions": actions}
                if window is not None:
                    event["window"] = [window[0], window[1]]
                label = f"## Пакетный разбор (строки {window[0]}–{window[1]})" if window is not None else "## Пакетный разбор"
                self._append(receipt, digest, event, label)
                job = {**event, "steps": {}}
            chained = {}
            for index, action in enumerate(job["actions"]):
                result = job["steps"].get(index)
                if result is None:
                    base = {"kind": action["kind"], "line": action["line"], "quote": action["quote"]}
                    try:
                        result = {**base, **self._step(action, source, incoming, raw, chained, questions.get(name))}
                    except (ValueError, FileNotFoundError) as error:
                        result = {**base, "kind": "triage", "reason": str(error)}
                    label = ""
                    if result["kind"] == "triage":
                        result.update(id=question_id(digest, name, index), path=job["path"],
                                      source_path=source["path"], revision=digest, status="open")
                        label = (f'- Вопрос владельцу · строка {result["line"]} — {storage.markdown_label(result["quote"])}. '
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
                    self._append(receipt, digest, {"op": "step", "job": name, "index": index,
                                                  "result": result}, label)
                    job["steps"][index] = result
                if result["kind"] in PROJECT_ACTIONS:
                    chained[(result["project"], result["initial_revision"])] = result["chain_revision"]
                elif result["kind"] in DIRECTION_ACTIONS:
                    chained[("direction", result["direction"], result["initial_revision"])] = result["chain_revision"]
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
