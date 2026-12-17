"""Private selections and interrupted windows must survive every review path."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.inbox import api as inbox
from second_brain.people.api import People
from second_brain.vault.api import history_operation


class InboxReviewIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.batch = inbox.Batch(self.root)
        self.directions = []
        for title in ("ИТ-проекты", "Личное", "Парфюмерия"):
            card = storage.read_record(storage.create(self.root, "direction", title))
            rule = self.batch.routing.set_rule(card["id"], "Учитывать видимость.", ["next_step"], ["shared", "personal"],
                                               direction_fields=["next_step"])
            self.directions.append((card, rule))

    def capture(self, text: str) -> dict:
        item = inbox.Capture(self.root).save_text(text)
        return {"path": item["path"], "revision": item["revision"]}

    def manual(self, item: dict, line: int, quote: str, *, remaining: str = "queue") -> dict:
        return self.batch.inbox.process({**item, "remaining": remaining, "person": {"name": "Ира", "new": True},
            "facts": [dict(kind="observation", direction=self.directions[0][0]["id"], visibility="personal",
                           line=line, text=quote)]})

    def test_private_flags_apply_to_shared_fields_and_people_in_chunk(self) -> None:
        for i, (direction, rule) in enumerate(self.directions):
            with self.subTest(direction=direction["title"]):
                project = storage.read_record(storage.create(self.root, "project", f"Проект {i}", direction=direction["id"]))
                value = f"Только для владельца {i}"
                item = self.capture("\n".join([value] * 3))
                ready = inbox.prepare_chunk(self.root, path=item["path"])
                result = inbox.apply_chunk(self.root, chunk_id=ready["chunkId"], actions=[
                    dict(kind="direction", target=direction["id"], line=1, value=value, visibility="personal"),
                    dict(kind="project", target=project["id"], field="next_step", line=2, value=value, personal=True),
                    dict(kind="person", person=dict(name=f"Анна {i}", new=True), direction=direction["id"],
                         line=3, fact_kind="observation", personal=True),
                ])
                self.assertEqual([row["kind"] for row in result["applied"]], ["person"])
                self.assertEqual(len(result["triage"]), 2)
                self.assertNotIn(value, str(result))
                self.assertNotIn(value, str(self.batch.triage()))
                self.assertNotIn(value, str(inbox.apply_chunk(self.root, chunk_id=ready["chunkId"], actions=[])))
                for card in (direction, project):
                    self.assertNotIn("next_step", storage.read_record(storage.find_record(self.root, card["id"])))
                self.assertEqual(list(People(self.root).shared_facts()), [])

    def test_shared_fields_never_copy_private_context_or_private_person_overlap(self) -> None:
        direction, rule = self.directions[0]
        value = "закрытая часть"
        text = f"Согласовано. {value}"
        item = self.capture(text + "\n" + text)
        public = dict(kind="direction", direction=direction["id"], field="next_step", value=value, quote=text,
                      expected_revision=direction["revision"], rule_revision=rule["revision"])
        person = dict(kind="person", direction=direction["id"], rule_revision=rule["revision"],
                      person=dict(name="Анна", new=True), visibility="shared", fact_kind="observation")
        result = self.batch.apply({**item, "actions": [
            dict(public, line=1), dict(kind="context", line=1, quote=value, visibility="personal"),
            dict(person, line=2, quote=text), dict(kind="context", line=2, quote=value, personal=True),
        ]})
        self.assertEqual(result["applied"], [])
        self.assertEqual(len(result["triage"]), 2)
        self.assertEqual(list(People(self.root).shared_facts()), [])

    def test_manual_private_selection_not_in_chunk_context_or_overlapping_reimport(self) -> None:
        secret = "Закрытая цитата"
        item = self.capture(secret + "\nОбщий вопрос\n" + secret + "\nОбщий ответ")
        self.manual(item, 1, secret)
        self.manual(item, 3, secret)
        packet = inbox.prepare_chunk(self.root, path=item["path"])
        self.assertEqual(packet["file"]["reviewLines"], [2, 4])
        self.assertNotIn(secret, str(packet))
        self.assertEqual(inbox.private_receipt_lines(self.root, item["revision"]), {1, 3})
        with self.assertRaises(storage.ConflictError):
            self.batch.inbox.process({**item, "person": {"name": "Ася", "new": True},
                "facts": [dict(kind="role", direction=self.directions[0][0]["id"], visibility="shared",
                               line=1, text=secret)]})
        self.assertEqual(list(People(self.root).shared_facts()), [])

    def test_failed_visibility_read_after_commit_hides_the_result_without_retry(self) -> None:
        text = "Сверить новую формулировку"
        item = self.capture(text)
        action = {"kind": "triage", "line": 1, "quote": text, "reason": "Проверить"}
        with patch("second_brain.inbox.receipt_visibility.private_fact_lines", side_effect=OSError):
            result = self.batch.apply({**item, "actions": [action]})
        self.assertNotIn(text, str(result))
        self.assertTrue(result["triage"][0]["redacted"])
        self.assertEqual(self.batch.triage()[0]["quote"], text)

    def test_interruption_between_private_fact_and_receipt_never_makes_the_fact_shared(self) -> None:
        secret = "Закрытая цитата"
        item = self.capture("Публикация\n" + secret + "\nВопрос")
        with patch.object(inbox.Inbox, "_save_receipt", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.manual(item, 2, secret)
        self.assertEqual(inbox.private_receipt_lines(self.root, item["revision"]), set())
        packet = inbox.prepare_chunk(self.root, path=item["path"])
        self.assertNotIn(secret, str(packet))
        with self.assertRaises(storage.ConflictError):
            self.batch.inbox.process({**item, "person": {"name": "Ася", "new": True},
                "facts": [dict(kind="role", direction=self.directions[0][0]["id"], visibility="shared",
                               line=2, text=secret)]})
        self.assertEqual(list(People(self.root).shared_facts()), [])
        self.manual(item, 2, secret)
        self.assertEqual(inbox.private_receipt_lines(self.root, item["revision"]), {2})

    def test_resume_from_empty_actions_uses_interrupted_window_and_manual_remainder(self) -> None:
        item = self.capture("\n".join(f"Строка {n}" for n in range(1, 15)))
        self.manual(item, 13, "Строка 13")
        first = inbox.prepare_chunk(self.root, path=item["path"], window_size=10)
        with patch.object(inbox.Batch, "_step", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                inbox.apply_chunk(self.root, chunk_id=first["chunkId"], actions=[], default_context=True)
        resume, = self.batch.pending()
        self.assertEqual(resume["status"], "resume")
        result = self.batch.apply({**item, "actions": []})
        self.assertEqual(result["triage"], [])
        self.assertEqual(result["remainingLines"], 3)
        history = history_operation(self.root, {"action": "history_sources"})
        self.assertTrue(history["items"][0]["remaining"])
        self.assertNotIn("Строка 13", str(history_operation(
            self.root, {"action": "history_sources", "source_id": item["revision"]})))
        with self.assertRaises(storage.ConflictError):
            self.batch.apply({**item, "actions": []})
        second = inbox.prepare_chunk(self.root, path=item["path"])
        self.assertEqual(second["file"]["reviewLines"], [11, 12, 14])
        self.assertNotIn("Строка 13", str(second))
        saved = inbox.apply_chunk(self.root, chunk_id=second["chunkId"], actions=[], default_context=True)
        self.assertTrue(saved["fileComplete"])
        self.assertEqual(self.batch.pending(), [])
        self.assertFalse(history_operation(self.root, {"action": "history_sources"})["items"][0]["remaining"])
        self.assertFalse((self.root / item["path"]).exists())

    def test_receipt_only_runs_flush_before_card_write_and_resume_once(self) -> None:
        rows = [f"Строка встречи {n}" for n in range(1, 1001)]
        item = self.capture("\n".join(rows))
        window = inbox.prepare_chunk(self.root, window_size=1000, max_chars=120_000)
        actions = [
            dict(kind="context", lines=list(range(1, 498))),
            dict(kind="triage", line=498, reason="Кто отвечает?"),
            dict(kind="triage", line=499, reason="Какой срок?"),
            dict(kind="direction", target=self.directions[0][0]["id"], line=500,
                 field="next_step", value=rows[499]),
        ]
        step = inbox.Batch._step

        def interrupt(service, action, *args):
            if action["kind"] == "direction":
                raise InterruptedError
            return step(service, action, *args)

        with patch.object(inbox.Batch, "_step", interrupt), self.assertRaises(InterruptedError):
            inbox.apply_chunk(self.root, chunk_id=window["chunkId"], actions=actions, default_context=True)
        questions = self.batch.triage()
        self.assertEqual([q["line"] for q in questions], [498, 499])
        receipt = self.batch.apply({**item, "actions": []})
        self.assertEqual(receipt["context"], 997)
        self.assertTrue(receipt["fileComplete"])
        self.assertEqual([q["id"] for q in receipt["triage"]], [q["id"] for q in questions])
        self.assertEqual([a["line"] for a in receipt["applied"]], [500])
        self.assertEqual([q["id"] for q in self.batch.triage()], [q["id"] for q in questions])
        self.assertEqual(self.batch.apply({**item, "actions": [], "window": [1, 1000]})["applied"], receipt["applied"])

    def test_conflicting_nonempty_replay_is_not_accepted_as_an_identical_write(self) -> None:
        item = self.capture("Проверили результат.")
        initial = dict(kind="context", line=1, quote="Проверили результат.")
        first = self.batch.apply({**item, "actions": [initial]})
        with self.assertRaises(storage.ConflictError):
            self.batch.apply({**item, "actions": [{**initial, "kind": "triage", "reason": "Повторить?"}]})
        self.assertEqual(first, self.batch.apply({**item, "actions": []}))

    def test_personal_question_never_exposes_quote_or_answer_outside_owner_review(self) -> None:
        secret = "Закрытая цитата"
        item = self.capture(secret)
        question = dict(kind="triage", line=1, quote=secret, reason=secret + "?", personal=True)
        saved = self.batch.apply({**item, "actions": [question]})
        resolved = self.batch.resolve(saved["triage"][0]["id"], secret)
        self.assertNotIn(secret, str([saved, resolved, self.batch.pending(), self.batch.triage()]))
