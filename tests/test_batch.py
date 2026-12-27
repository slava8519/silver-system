from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.inbox.api import Batch, Inbox, Routing
from second_brain.people.api import People
from second_brain.projects.api import read_updates, write_update


class BatchTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Mixed")
        self.batch = Batch(self.root)
        self.inbox = Inbox(self.root)
        self.direction = storage.read_record(storage.create(self.root, "direction", "Музыка"))["id"]
        self.rule = Routing(self.root).set_rule(self.direction, "Концерт: статусы и общие роли.",
                                                 ["status", "due", "next_step"], ["shared", "personal"])
        self.project = storage.read_record(storage.create(self.root, "project", "Концерт",
                                                          direction=self.direction))

    def incoming(self, name, content):
        path = self.root / "Inbox" / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return next(row for row in self.batch.pending() if row["path"] == "Inbox/" + name)

    def plan(self, item, *actions):
        plan = {"path": item["path"], "revision": item["revision"], "actions": list(actions)}
        if item.get("triage_id"):
            plan["triage_id"] = item["triage_id"]
        return plan

    def project_action(self, field, value, line, quote):
        return {"kind": "project", "project": self.project["id"], "direction": self.direction,
                "field": field, "value": value, "line": line, "quote": quote,
                "expected_revision": self.project["revision"], "rule_revision": self.rule["revision"]}

    def person_action(self, name, line, quote, scope="shared"):
        return {"kind": "person", "person": {"name": name, "new": True}, "direction": self.direction,
                "fact_kind": "role", "visibility": scope, "line": line, "quote": quote,
                "rule_revision": self.rule["revision"]}

    def allow_project_events(self, *permissions):
        self.rule = self.batch.routing.set_rule(self.direction, self.rule["instructions"],
                                                ["status", *permissions], [], self.rule["revision"])

    def event_action(self, line, quote, **changes):
        return {"kind": "project_event", "project": self.project["id"], "direction": self.direction,
                "expected_revision": self.project["revision"], "rule_revision": self.rule["revision"],
                "line": line, "quote": quote, **changes}

    def test_project_status_allows_any_verbatim_phrase_while_preserving_structural_guards(self):
        path = storage.find_record(self.root, self.project["id"])
        # Free-text negation/question/conditional phrases are accepted when value is verbatim in quote.
        for number, (source, value, excerpt) in enumerate((
            ("Релиз не готов.", "готов", "Релиз не готов."),
            ("Проект пока не готов.", "готов", "готов"),
            ("Статус проекта готов? Когда отпуска?", "готов", "готов"),
            ("Если тест пройдёт, статус будет готов.", "готов", "готов"),
            ("Статус будет готов, если тест пройдёт.", "готов", "Статус будет готов, если тест пройдёт."),
            ("Релиз не готов к публикации.", "не готов", "не готов"),
        )):
            with self.subTest(accepted_source=source, excerpt=excerpt):
                item = self.incoming(f"статус-{number}.txt", source + f" Запись {number}.")
                self.project = state_store.apply_revision(self.root, storage.read_record(path))
                result = self.batch.apply(self.plan(item, self.project_action("status", value, 1, excerpt)))
                self.assertEqual(len(result["applied"]), 1)
                self.assertEqual(result["triage"], [])
                current = storage.read_record(path)
                self.assertEqual(current["status"], value)
                self.assertIn(result["source"]["id"], current["body"])

        # Structural guards (quote not in line, value not in quote, personal visibility) remain enforced.
        for number, (extra, expected_code, retryable) in enumerate((
            ({"quote": "Отсутствующая цитата"}, "invalid_quote", True),
            ({"value": "не готов", "quote": "Проект готов"}, "invalid_value", True),
            ({"visibility": "personal"}, "source_restricted", False),
        ), 100):
            with self.subTest(rejected_code=expected_code):
                item = self.incoming(f"статус-err-{number}.txt", f"Проект готов {number}.")
                original = path.read_bytes()
                self.project = state_store.apply_revision(self.root, storage.read_record(path))
                action = {**self.project_action("status", "готов", 1, f"Проект готов {number}."), **extra}
                result = self.batch.apply(self.plan(item, action))
                self.assertEqual(result["applied"], [])
                triage, = result["triage"]
                self.assertEqual((triage["triageKind"], triage["reasonCode"], triage["retryable"]),
                                 ("technical", expected_code, retryable))
                self.assertEqual(path.read_bytes(), original)

    def test_status_question_requires_its_own_recorded_confirmation(self):
        source = "Правильно ли я понял, что статус проекта готов?"
        item = self.incoming("Уточнить.txt", source)
        triage_action = {"kind": "triage", "line": 1, "quote": source,
                         "reason": "Уточните, подтверждён ли статус проекта.",
                         "clarification": "Подтверждаю, проект готов."}  # Only owner's saved reply counts.
        first = self.batch.apply(self.plan(item, triage_action))
        self.assertEqual(first["applied"], [])
        question, = first["triage"]
        self.assertEqual((question["quote"], question["triageKind"], question["reasonCode"], question["retryable"]),
                         (source, "owner_question", None, False))
        approved = "Подтверждаю, статус проекта готов."
        self.batch.resolve(question["id"], approved)
        ready, = self.batch.pending()
        request = self.plan(ready, self.project_action("status", "готов", 1, "готов"))
        written = self.batch.apply(request)
        self.assertEqual(len(written["applied"]), 1)
        self.assertEqual(self.batch.apply(request)["applied"], written["applied"])
        current = storage.read_record(storage.find_record(self.root, self.project["id"]))
        self.assertEqual(current["status"], "готов")
        self.assertIn(approved, (self.root / written["processedPath"]).read_text())

    def test_project_event_from_inbox_and_status_share_a_revision(self):
        self.allow_project_events("event", "summary")
        first = "2026-05-18 репетиция завершена."
        second = "2026-05-20 концерт готов."
        item = self.incoming("Репетиция.txt", first + "\n" + second)
        request = self.plan(item, self.event_action(1, first, date="2026-05-18"),
                            self.project_action("status", "готов", 2, second),
                            self.event_action(2, second, date="2026-05-20", summary="Подготовка завершена."))
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(self.batch.apply, (request, request))
        self.assertEqual(a, b)
        self.assertEqual(a["triage"], [])
        self.assertEqual([r["kind"] for r in a["applied"]], ["project_event", "project", "project_event"])
        self.assertNotEqual(a["applied"][0]["eventId"], a["applied"][2]["eventId"])
        project = storage.read_record(storage.find_record(self.root, self.project["id"]))
        self.assertEqual(project["status"], "готов")
        for value in (first, second, "Подготовка завершена.", a["source"]["id"]):
            self.assertIn(value, project["body"])
        self.assertEqual(self.batch.pending(), [])

    def test_old_rule_and_unconfirmed_event_date_leave_questions(self):
        item = self.incoming("Музыка.md", "Репетиция завершена.")
        result = self.batch.apply(self.plan(item, self.event_action(1, "Репетиция завершена.")))
        self.assertFalse(result["applied"])
        self.assertEqual(len(result["triage"]), 1)
        self.allow_project_events("event")
        quote = "Зрители заполнили зал."
        other = self.incoming("Зал.md", quote)
        result = self.batch.apply(self.plan(other, self.event_action(1, quote, date="2026-05-20")))
        self.assertFalse(result["applied"])
        self.assertEqual(len(result["triage"]), 1)
        path = storage.find_record(self.root, self.project["id"])
        self.assertEqual(storage.read_record(path)["revision"], self.project["revision"])

    def test_event_permission_preserves_fact_without_granting_summary_access(self):
        self.allow_project_events("event")
        quote = "Репетиция состоялась."
        item = self.incoming("Афиша.txt", quote)
        result = self.batch.apply(self.plan(item, self.event_action(1, quote, summary="Перейти к съёмке.")))
        self.assertEqual(result["applied"][0]["summaryStatus"], "not_permitted")
        text = storage.find_record(self.root, self.project["id"]).read_text(encoding="utf-8")
        self.assertIn(quote, text)
        self.assertNotIn("Перейти к съёмке.", text)

    def test_late_and_manually_reviewed_events_keep_the_current_summary(self):
        self.allow_project_events("event", "summary")
        project_id = self.project["id"]
        for date, fact, summary, expected_state in (
                ("2026-05-20", "Концерт состоялся.", "Готовим запись.", "updated"),
                ("2026-05-15", "Утверждена программа.", "Готовим концерт.", "older_event"),
                ("2026-05-22", "Запись передана.", "Запись передана.", "manual_preserved")):
            quote = f"{date}. {fact}"
            item = self.incoming(date + ".md", quote)
            self.project = state_store.apply_revision(
                self.root, storage.read_record(storage.find_record(self.root, project_id))
            )
            result = self.batch.apply(self.plan(item, self.event_action(1, quote, date=date, summary=summary)))
            self.assertEqual(result["applied"][0]["summaryStatus"], expected_state)
            updates = read_updates(self.root, project_id)
            if expected_state == "older_event":
                self.assertEqual(updates["brief"]["text"], "Готовим запись.")
                write_update(self.root, project_id, revision=updates["revision"], field="brief",
                             actor="manual", text="Ждём согласования записи.")
        self.assertEqual(updates["brief"]["text"], "Ждём согласования записи.")
        self.assertEqual(updates["total"], 3)
        self.assertTrue(all(e["sources"][0]["available"] for e in updates["events"]))

    def test_project_event_resume_preserves_intervening_manual_edit(self):
        self.allow_project_events("event")
        quote = "Концерт готов."
        item = self.incoming("Проверка.txt", quote)
        request = self.plan(item, self.event_action(1, quote), self.project_action("status", "готов", 1, quote))
        append = self.batch._append
        def interrupt(path, digest, event, label=""):
            if event["op"] == "step":
                raise InterruptedError
            return append(path, digest, event, label)
        with patch.object(self.batch, "_append", side_effect=interrupt), self.assertRaises(InterruptedError):
            self.batch.apply(request)
        path = storage.find_record(self.root, self.project["id"])
        with path.open("a", encoding="utf-8") as stream:
            stream.write("\nРучное уточнение между разборами.\n")
        current = path.read_bytes()
        result = self.batch.apply(request)
        self.assertEqual([r["kind"] for r in result["applied"]], ["project_event"])
        self.assertEqual(len(result["triage"]), 1)
        self.assertEqual(path.read_bytes(), current)
        self.assertEqual(self.batch.apply(request), result)

    def test_mixed_source_projects_people_and_owner_question(self):
        content = "# Протокол\r\nКонцерт готов.\r\nСрок 20 мая.\r\nАда дирижирует.\r\nМайя отвечает за свет.\r\nКто заберёт пюпитр?\r\n"
        item = self.incoming("Встреча.txt", content)
        (self.root / "Inbox/Ещё одна копия.md").write_bytes(content.encode())
        self.assertEqual(len(self.batch.pending()), 1)
        request = self.plan(item, {"kind": "context", "line": 1, "quote": "# Протокол"},
                            self.project_action("status", "готов", 2, "Концерт готов"),
                            self.project_action("due", "20 мая", 3, "Срок 20 мая"),
                            self.person_action("Ада", 4, "Ада дирижирует"),
                            self.person_action("Майя", 5, "Майя отвечает за свет", "personal"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(self.batch.apply, [request, request])
        self.assertEqual(first, second)
        self.assertEqual(len(first["applied"]), 4)
        self.assertEqual(len(first["triage"]), 1)
        self.assertEqual(self.batch.pending(), [])
        owner_item, = self.batch.triage()
        self.assertEqual(owner_item["line"], 6)
        self.assertEqual(owner_item["quote"], "Кто заберёт пюпитр?")
        self.assertEqual(owner_item["status"], "open")
        self.assertEqual((self.root / first["source"]["path"]).read_bytes(), content.encode())
        project = storage.read_record(storage.find_record(self.root, self.project["id"]))
        self.assertEqual((project["status"], project["due"]), ("готов", "20 мая"))
        self.assertEqual([f["personName"] for f in People(self.root).shared_facts()], ["Ада"])
        self.assertEqual(len(People(self.root).candidates()), 2)
        self.assertTrue(all(i["processed"] for i in self.inbox.list_items()))
        self.assertEqual(len(list((self.root / "Sources/Originals").iterdir())), 1)

    def test_owner_can_correct_an_answer_before_its_job_begins(self):
        item = self.incoming("Уточнение.md", "Ольга согласовала расходы.")
        question, = self.batch.apply(self.plan(item))["triage"]
        original = self.batch.resolve(question["id"], "Это Ольга Серова.")
        ready, = self.batch.pending()
        self.assertEqual(ready["clarification_revision"], original["clarification_revision"])
        corrected = self.batch.resolve(question["id"], "Это Ольга Седова.", revision=ready["clarification_revision"])
        with self.assertRaises(storage.ConflictError):
            self.batch.resolve(question["id"], "Третий ответ.", revision=ready["clarification_revision"])
        action = {"kind": "context", "line": question["line"], "quote": question["quote"]}
        with self.assertRaises(storage.ConflictError):
            self.batch.apply({**self.plan(ready, action), "clarification_revision": ready["clarification_revision"]})
        with self.assertRaises(storage.ConflictError):
            self.batch.apply(self.plan(ready, action))
        now, = self.batch.pending()
        self.assertEqual(now["clarification"], corrected["clarification"])
        result = self.batch.apply({**self.plan(now, action), "clarification_revision": now["clarification_revision"]})
        journal = (self.root / result["processedPath"]).read_text()
        self.assertIn(original["clarification"], journal)
        self.assertIn(corrected["clarification"], journal)
        self.assertFalse(self.batch.triage())
        with self.assertRaises(FileNotFoundError):
            self.batch.resolve(question["id"], "Запоздалое исправление.", revision=now["clarification_revision"])

    def test_owner_clarification_after_file_replaced_uses_only_old_fragment(self):
        item = self.incoming("Задача.md", "Заказ готовить. В других делах порядок.\nЧерновик.")
        result = self.batch.apply(self.plan(item, {"kind": "triage", "line": 1, "quote": "Заказ готовить",
                                                   "reason": "Укажите проект."},
                                            {"kind": "context", "line": 2, "quote": "Черновик."}))
        question, = result["triage"]
        self.assertEqual(self.batch.pending(), [])
        self.batch.resolve(question["id"], "Относится к концерту, следующий шаг.")
        self.assertEqual(self.batch.triage()[0]["status"], "ready")
        with self.assertRaises(storage.ConflictError):
            self.batch.resolve(question["id"], "Другое решение.")
        (self.root / item["path"]).write_text("Новая самостоятельная запись.")
        ready, new = self.batch.pending()
        self.assertNotEqual(ready["revision"], new["revision"])
        self.assertEqual(ready["clarification"], "Относится к концерту, следующий шаг.")
        for line, quote in [(1, "В других делах порядок"), (2, "Черновик.")]:
            with self.assertRaises(ValueError):
                self.batch.apply(self.plan(ready, self.project_action("next_step", quote, line, quote)))
        applied = self.batch.apply(self.plan(ready, self.project_action("next_step", "готовить", 1, "Заказ готовить")))
        self.assertEqual(applied["applied"][0]["value"], "готовить")
        self.assertEqual(self.batch.triage(), [])
        self.assertEqual(self.batch.pending(), [new])
        self.assertEqual(applied, self.batch.apply(self.plan(ready)))  # retries after a lost response

    def test_manual_result_is_final_and_changed_source_needs_new_read(self):
        first = self.incoming("Факт.txt", "Рита проводит сверку.")
        self.inbox.process({"path": first["path"], "revision": first["revision"],
                            "person": {"new": True, "name": "Рита"},
                            "facts": [{"kind": "role", "direction": self.direction, "visibility": "shared",
                                       "line": 1, "text": "Рита проводит сверку"}]})
        self.assertEqual(self.batch.pending(), [])
        with self.assertRaises(storage.ConflictError):
            self.batch.apply(self.plan(first))
        second = self.incoming("Изменится.md", "Первая версия.")
        (self.root / second["path"]).write_text("Другая версия.")
        with self.assertRaises(storage.ConflictError):
            self.batch.apply(self.plan(second))
        self.assertNotEqual(self.batch.pending()[0]["revision"], second["revision"])

    def test_obsidian_formatting_skips_only_metadata_and_keeps_decisions_and_source_lines(self):
        from second_brain.inbox.api import review_lines
        lines = ["---", "type: meeting", "cssclasses:", "  - minutes", "решение: Перенести встречу.", "---",
                 "# Протокол", "Подтверждена роль.", "---", "Следующая тема."]
        # Only YAML frontmatter fences (lines 1 and 6) are skipped; property words and headings stay reviewable.
        self.assertEqual(review_lines(lines), {2, 3, 4, 5, 7, 8, 9, 10})
        self.assertIn(1, review_lines(lines, markdown=False))
        self.assertIn(2, review_lines(["---", "Текст встречи.", "---"]))
        self.assertIn(2, review_lines(["---", "type: meeting"]))
        item = self.incoming("Протокол со свойствами.md", "\n".join(lines[:8]))
        result = self.batch.apply(self.plan(item))
        self.assertEqual([row["line"] for row in result["triage"]], [2, 3, 4, 5, 7, 8])

    def test_manual_and_batch_review_keep_substantive_headings_at_their_original_lines(self):
        decision = "Решено перенести испытания на 18 декабря."
        for index, heading in enumerate(("## " + decision, decision)):
            text = f"# Встреча команды\nУчастница согласовала порядок {index}.\n{heading}\n### Решения ###\n##"
            item = self.incoming(f"Встреча-{index}.md", text)
            manual = self.inbox.process({"path": item["path"], "revision": item["revision"], "remaining": "queue",
                                         "person": {"new": True, "name": f"Участница {index}"},
                                         "facts": [{"kind": "fact", "direction": self.direction, "visibility": "shared",
                                                    "line": 2, "text": f"Участница согласовала порядок {index}."}]})
            self.assertTrue(manual["remainingQueued"])
            self.assertEqual(
                self.inbox.remaining(item["revision"])["lines"],
                [{"n": 1, "text": "# Встреча команды"}, {"n": 3, "text": heading},
                 {"n": 4, "text": "### Решения ###"}, {"n": 5, "text": "##"}],
            )
            saved = self.batch.apply(self.plan(item))
            self.assertEqual(
                [(q["line"], q["quote"]) for q in saved["triage"]],
                [(1, "# Встреча команды"), (3, heading), (4, "### Решения ###"), (5, "##")],
            )
        fresh = self.incoming("Отдельный разбор.md", "# Протокол\n## Решения\n## " + decision)
        self.assertEqual(
            [(q["line"], q["quote"]) for q in self.batch.apply(self.plan(fresh))["triage"]],
            [(1, "# Протокол"), (2, "## Решения"), (3, "## " + decision)],
        )
        structure = self.incoming("Только рубрики.md", "# Протокол\n### Решения ###\n##")
        self.assertEqual(
            [(q["line"], q["quote"]) for q in self.batch.apply(self.plan(structure))["triage"]],
            [(1, "# Протокол"), (2, "### Решения ###"), (3, "##")],
        )

    def test_manual_selection_queues_only_other_lines_and_uses_archived_version(self):
        item = self.incoming("Встреча.md", "# Встреча\nЗакрытая заметка Риты.\nКонцерт готов.\nНужен зал.")
        manual = {"path": item["path"], "revision": item["revision"], "remaining": "queue",
                  "person": {"new": True, "name": "Рита"},
                  "facts": [{"kind": "fact", "direction": self.direction, "visibility": "personal",
                             "line": 2, "text": "Закрытая заметка"}]}
        first = self.inbox.process(manual)
        receipt = self.root / first["processedPath"]
        receipt_bytes = receipt.read_bytes()
        self.assertTrue(first["remainingQueued"])
        self.assertEqual(self.inbox.process(manual), first)
        self.assertEqual(receipt.read_bytes(), receipt_bytes)
        self.assertEqual(list(People(self.root).shared_facts()), [])
        path = self.root / item["path"]
        original = (self.root / first["source"]["path"]).read_bytes()
        path.write_text("Новая встреча.")
        partial, new = self.batch.pending()
        self.assertEqual((partial["status"], partial["remainingLines"], partial["revision"]), ("remaining", 3, item["revision"]))
        self.assertNotIn("Закрытая заметка", str(partial))
        page = self.inbox.remaining(item["revision"], limit=1)
        self.assertEqual((page["lines"], page["nextStart"]), ([{"n": 1, "text": "# Встреча"}], 3))
        self.assertEqual(self.inbox.remaining(item["revision"], start=4)["lines"], [{"n": 4, "text": "Нужен зал."}])
        with self.assertRaises(storage.ConflictError):
            self.batch.apply(self.plan(partial, self.person_action("Рита", 2, "Закрытая заметка")))
        self.assertEqual(receipt.read_bytes(), receipt_bytes)
        plan = self.plan(partial, self.project_action("status", "готов", 3, "Концерт готов"))
        with patch.object(self.batch, "_step", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.batch.apply(plan)
        resume, fresh = self.batch.pending()
        self.assertEqual((resume["status"], fresh), ("resume", new))
        saved = self.batch.apply(self.plan(resume))
        self.assertEqual(saved["applied"][0]["value"], "готов")
        self.assertEqual([q["line"] for q in saved["triage"]], [1, 4])
        self.assertNotIn("Закрытая заметка", str(saved))
        self.assertEqual(self.batch.apply(plan), saved)
        self.assertEqual(self.batch.pending(), [new])
        self.assertEqual((self.root / first["source"]["path"]).read_bytes(), original)

    def test_manual_remainder_can_shrink_or_finish_without_reopening_on_retry(self):
        item = self.incoming("Отчёт.md", "Первый факт.\nВторой факт.\nТретий факт.")
        fact = {"kind": "fact", "direction": self.direction, "visibility": "shared", "line": 1, "text": "Первый факт"}
        first = {"path": item["path"], "revision": item["revision"], "remaining": "queue",
                 "person": {"new": True, "name": "Рита"}, "facts": [fact]}
        self.inbox.process(first)
        second = {**first, "facts": [{**fact, "line": 2, "text": "Второй факт"}]}
        self.assertTrue(self.inbox.process(second)["remainingQueued"])
        self.assertEqual(self.inbox.remaining(item["revision"])["lines"], [{"n": 3, "text": "Третий факт."}])
        closed = self.inbox.process({**second, "remaining": "finish"})
        self.assertFalse(closed["remainingQueued"])
        self.assertFalse(self.inbox.process(first)["remainingQueued"])
        self.assertEqual(self.batch.pending(), [])
        with self.assertRaises(storage.ConflictError):
            self.batch.apply(self.plan(item))

    def test_inbox_due_before_project_start_leaves_card_unchanged_and_opens_question(self):
        path = storage.edit(self.root, self.project["id"], self.project["revision"], {"project_start": "2026-12-01"})
        self.project = storage.read_record(path)
        before = path.read_bytes()
        quote = "Согласован срок 2026-11-30."
        item = self.incoming("Срок.md", quote)
        action = self.project_action("due", "2026-11-30", 1, quote)
        result = self.batch.apply(self.plan(item, action))
        self.assertEqual(result["applied"], [])
        self.assertEqual(len(result["triage"]), 1)
        self.assertIn("начало проекта", result["triage"][0]["reason"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.batch.triage()[0]["id"], result["triage"][0]["id"])

    def test_stale_policy_or_manual_project_status_sends_only_conflict_to_owner(self):
        item = self.incoming("Протокол.md", "Проект готов.\nЯна раздаёт билеты.\nМила отвечает за зал.")
        stale = self.person_action("Мила", 3, "Мила отвечает за зал")
        stale["rule_revision"] = "old"
        storage.edit(self.root, self.project["id"], self.project["revision"], {"status": "на сверке"})
        out = self.batch.apply(self.plan(item, self.project_action("status", "готов", 1, "Проект готов"),
                                         self.person_action("Яна", 2, "Яна раздаёт билеты"), stale))
        self.assertEqual([r["kind"] for r in out["applied"]], ["person"])
        self.assertEqual([r["line"] for r in out["triage"]], [1, 3])
        self.assertEqual(storage.read_record(storage.find_record(self.root, self.project["id"]))["status"], "на сверке")
        self.assertEqual([p["name"] for p in People(self.root).candidates()], ["Яна"])

    def test_interruption_after_project_write_before_receipt_step(self):
        item = self.incoming("Выпуск.txt", "Состояние готов.\nСрок — завтра.")
        plan = self.plan(item, self.project_action("status", "готов", 1, "Состояние готов"),
                         self.project_action("due", "завтра", 2, "Срок — завтра"))
        append = self.batch._append

        def stop_after_first_write(path, digest, event, label=""):
            if event["op"] == "step":
                raise InterruptedError
            return append(path, digest, event, label)

        with patch.object(self.batch, "_append", side_effect=stop_after_first_write):
            with self.assertRaises(InterruptedError):
                self.batch.apply(plan)
        path = storage.find_record(self.root, self.project["id"])
        self.assertEqual(storage.read_record(path)["status"], "готов")
        (self.root / item["path"]).unlink()
        resume, = self.batch.pending()
        self.assertEqual(resume["status"], "resume")
        with path.open("a") as stream:
            stream.write("\nКомментарий владельца между запусками.\n")
        out = self.batch.apply(self.plan(resume))
        self.assertEqual([s["field"] for s in out["applied"]], ["status"])
        self.assertEqual([s["line"] for s in out["triage"]], [2])
        self.assertNotIn("due", storage.read_record(path))
        self.assertEqual(path.read_text().count("[Источник, строка 1]"), 1)
        self.assertTrue(path.read_text().endswith("между запусками.\n"))

    def test_conflicting_visibility_and_project_values_wait_for_owner_before_writes(self):
        item = self.incoming("Разногласия.txt", "Майя ведёт переговоры.\nСтатус готов.\nСтатус отложен.")
        person = self.person_action("Майя", 1, "Майя ведёт переговоры.")
        bad = self.plan(item, {**person, "fact_kind": ["role"]})
        with self.assertRaises(ValueError):
            self.batch.apply(bad)
        self.assertEqual(self.batch.pending(), [item])
        result = self.batch.apply(self.plan(item, person, {**person, "visibility": "personal"},
                                            self.project_action("status", "готов", 2, "Статус готов"),
                                            self.project_action("status", "отложен", 3, "Статус отложен")))
        self.assertEqual(result["applied"], [])
        self.assertEqual([q["line"] for q in result["triage"]], [1, 2, 3])
        self.assertEqual(People(self.root).candidates(), [])
        self.assertEqual(storage.read_record(storage.find_record(self.root, self.project["id"])), self.project)
        archived = self.root / result["source"]["path"]
        archived.write_text("Изменён оригинал.")
        damaged, = self.batch.triage()
        self.assertEqual(damaged["status"], "damaged")
        self.assertEqual(self.batch.pending(), [])

    def test_invalid_or_duplicate_people_leave_questions(self):
        old = self.incoming("Доклад.txt", "Алёна выбирает песни.")
        first = self.person_action("Алёна", 1, "Алёна выбирает песни")
        first["person"]["aliases"] = ["Лёля"]
        self.batch.apply(self.plan(old, first))
        self.assertEqual(People(self.root).candidates("Алена"), People(self.root).candidates("Леля"))
        second = self.incoming("Черновик.txt", "Алена пишет ноты.")
        out = self.batch.apply(self.plan(second, self.person_action("Алена", 1, "Алена пишет ноты")))
        self.assertEqual(len(out["triage"]), 1)
        self.assertEqual(len(People(self.root).candidates()), 1)
        candidate, = People(self.root).candidates()
        self.batch.resolve(out["triage"][0]["id"], "Та же Алёна.")
        ready, = self.batch.pending()
        action = self.person_action("Алена", 1, "Алена пишет ноты")
        action["person"] = {"id": candidate["id"]}
        self.batch.apply(self.plan(ready, action))
        self.assertEqual(len(People(self.root).detail(candidate["id"])["facts"]), 2)

    def test_corrupt_receipt_isolated_and_no_forged_paths_are_used(self):
        first = self.incoming("Архив.md", "Как распределить?")
        done = self.batch.apply(self.plan(first))
        path = self.root / done["processedPath"]
        valid = path.read_bytes()
        for contents in (
                valid.replace('Inbox/Архив.md'.encode(), b"Inbox/../../Elsewhere.md"),
                valid + b'\n<!-- inbox-batch: {"op":"clarify"} -->\n',
                valid.replace(b"source_id:", b"wrong_id:")):
            with self.subTest(contents=contents[-100:]):
                path.write_bytes(contents)
                other = self.incoming("Второй.md", "# Другое дело")
                self.assertEqual(self.batch.pending(), [other])
                damaged, = self.batch.triage()
                self.assertEqual((damaged["status"], damaged["receipt_path"]), ("damaged", done["processedPath"]))
                with self.assertRaises(ValueError):
                    self.batch.apply(self.plan(first))
                self.assertEqual(path.read_bytes(), contents)
                (self.root / other["path"]).unlink()
        path.write_bytes(valid)
        self.assertEqual(self.batch.triage()[0]["status"], "open")

    def test_non_utf8_file_does_not_block_another_source(self):
        broken = self.incoming("Нечитаемый.txt", b"\xff\xfe\x00")
        valid = self.incoming("Читаемый.md", "# Встреча")
        self.assertEqual(broken["status"], "unreadable")
        self.assertEqual(len(self.batch.pending()), 2)
        q, = self.batch.apply(self.plan(broken))["triage"]
        self.assertEqual((q["line"], q["quote"]), (0, ""))
        self.assertEqual((self.root / q["source_path"]).read_bytes(), b"\xff\xfe\x00")
        self.batch.apply(self.plan(valid, {"kind": "context", "line": 1, "quote": "# Встреча"}))
        self.assertEqual(self.batch.pending(), [])
        self.batch.resolve(q["id"], "Будет прислан исправленный файл, эту версию пропустить.")
        ready, = self.batch.pending()
        self.batch.apply(self.plan(ready, {"kind": "context", "line": 0, "quote": ""}))
        self.assertEqual(self.batch.triage(), [])

    def test_receipts_storage_error_sanitizes_sensitive_path(self):
        first = self.incoming("Секрет.md", "Как распределить?")
        self.batch.apply(self.plan(first))
        with patch.object(self.batch.inbox, "original_path", side_effect=PermissionError("Permission denied: 'People/secret.md'")):
            damaged, = self.batch.triage()
        self.assertEqual(damaged["triageKind"], "technical")
        self.assertEqual(damaged["reasonCode"], "storage_error")
        self.assertIs(damaged["retryable"], False)
        self.assertNotIn("People/secret.md", damaged["reason"])
