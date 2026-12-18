"""A card review is actionable only after an answer, even with no incoming files."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from examples.planning_vault import generate
from second_brain.__main__ import command_line, run
from second_brain.core import state_store, storage
from second_brain.inbox.api import CardQuestions
from second_brain.planning.api import Schedule
from second_brain.projects.api import write_update


class CardQuestionCLI(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = generate(Path(temp.name).resolve() / "Vault")
        self.parser = command_line()
        self.questions = CardQuestions(self.root)
        home, = self.cli("list", "--type", "direction", "--match", "Личное")["items"]
        self.home = home["id"]
        self.before = self.note("Дневник", "Ключ в синем чехле.")
        self.after = self.note("Итог сборов", "Ключ переложили в красный чехол.")
        self.proposal = dict(action="append", target=self.before["id"], value=self.after["quote"])

    def cli(self, *args: str, data: Any = None) -> dict[str, Any]:
        request = self.parser.parse_args(["--vault", str(self.root), "--json", *args])
        with patch("sys.stdin", io.StringIO(json.dumps(data, ensure_ascii=False))):
            return run(request)

    def note(self, title: str, text: str) -> dict[str, Any]:
        row = self.cli("create", "note", title, "--body", text, "--direction", self.home)
        card = self.cli("show", row["id"])
        return dict(id=row["id"], revision=card["revision"], line=card["body_start"], quote=text)

    def ask(self, *refs: dict[str, Any], reason: str = "Где ключ?") -> dict[str, Any]:
        return self.cli("inbox-triage", "--ask", data=dict(reason=reason, sources=refs or [self.before, self.after]))

    def owner(self, item: dict[str, Any], action: str = "answer", **kwargs: Any) -> dict[str, Any]:
        return self.questions.owner(dict(id=item["id"], revision=item["revision"], action=action, **kwargs))

    def apply(self, item: dict[str, Any], action: str = "append", **kwargs: Any) -> dict[str, Any]:
        return self.cli("inbox-apply", data=dict(card_question=item["id"], revision=item["revision"],
                                                action=action, **kwargs))

    def test_existing_lines_only_no_synthetic_document_or_requeue(self) -> None:
        question = self.ask()
        self.assertEqual(self.ask(self.after, self.before, reason="Другой вопрос о том же"), question)
        self.assertEqual(self.cli("inbox-new")["total"], 0)
        self.assertEqual(self.cli("inbox-triage")["total"], 1)
        later = self.owner(question, "defer")
        self.assertEqual(self.ask(), later)
        self.assertEqual(self.cli("inbox-new")["total"], 0)
        with self.assertRaises(storage.ConflictError):
            self.owner(question, clarification="Ответ из старой вкладки")
        resumed = self.owner(later, "resume")
        args = ("inbox-resolve", question["id"], "Уточняю.", "--revision", resumed["revision"])
        with self.assertRaises(ValueError):
            self.cli(*args)
        free = self.cli(*args, "--owner-confirmed")
        with self.assertRaises(ValueError):
            self.apply(free)
        self.assertEqual(self.cli("inbox")["total"], 0)
        item, = self.cli("inbox-new")["items"]
        self.assertEqual((item["kind"], item["revision"]), ("card_question", free["revision"]))
        self.assertNotIn("history", item)
        self.assertNotIn("path", item)
        returned = self.apply(item, "review", text="Какой чехол оставить в памятке?")
        self.assertEqual(returned["status"], "open")
        self.assertEqual(self.cli("inbox-new")["total"], 0)
        keep = self.owner(returned, clarification="Оставь как есть.")
        result = self.apply(keep, "keep", text="Обе записи остаются в дневнике.")
        self.assertEqual(self.ask(), result)
        self.assertEqual(self.cli("inbox-new")["total"], 0)
        self.assertEqual(self.cli("inbox-triage")["total"], 0)
        archived, = self.cli("inbox-triage", "--resolved")["items"]
        self.assertEqual([x["action"] for x in archived["history"]],
                         ["ask", "defer", "resume", "answer", "review", "answer", "keep"])
        for ref in (self.before, self.after):
            self.assertEqual(self.cli("show", ref["id"])["revision"], ref["revision"])
        for folder in ("Inbox", "Sources/Originals", "Sources/Processed"):
            self.assertFalse(any(f.is_file() for f in (self.root / folder).rglob("*")))

    def test_exact_approval_correction_atomic_rollback_and_retry(self) -> None:
        question = self.ask()
        old = self.owner(question, clarification="Допиши уточнение.", change=self.proposal)
        text = "Перед поездкой ключ переложили в красный чехол."
        ready = self.owner(old, clarification="Исправляю текст.", change={**self.proposal, "value": text})
        for item, args in [(old, {}), (ready, dict(target=self.after["id"])), (ready, dict(text="Любой абзац")),
                           (ready, dict(action="keep", text="Отменено.")), (ready, dict(action="brief")),
                           (ready, dict(actor="manual")), (ready, dict(source="unknown"))]:
            with self.assertRaises(ValueError):
                self.apply(item, **args)
        original = storage.replace_bytes

        def stop(path: Path, before: bytes | None, after: bytes) -> None:
            if path.stem == ready["id"] and b'"resolved"' in after:
                raise OSError("disk full")
            original(path, before, after)

        with patch.object(storage, "replace_bytes", side_effect=stop), self.assertRaises(OSError):
            self.apply(ready)
        self.assertEqual(self.cli("show", self.before["id"])["revision"], self.before["revision"])
        self.assertEqual(self.cli("inbox-new")["items"][0]["revision"], ready["revision"])
        self.assertEqual(self.cli("inbox-archive", "--apply")["archived"], 0)
        result = self.apply(ready)
        self.assertEqual(result["status"], "resolved")
        self.assertTrue(self.apply(ready)["replayed"])
        self.assertEqual(self.cli("inbox-new")["total"], 0)
        self.assertEqual(self.cli("inbox-triage", "--resolved")["items"], [result])
        note = self.cli("show", self.before["id"])
        self.assertEqual(note["body"], self.before["quote"] + "\n\n" + text + "\n")
        self.assertEqual(result["outcome"]["revision"], note["revision"])
        self.assertEqual(result["history"][-2]["action"], "correct")
        with self.assertRaises(storage.ConflictError):
            self.owner(ready, clarification="Уже поздно.")
        with self.assertRaises(storage.ConflictError):
            self.apply(ready, text="Подмена.")
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

    def test_manual_summary_requires_the_specific_choice_and_links_the_other_card(self) -> None:
        project, = self.cli("list", "--type", "project", "--match", "Кедровая серия")["items"]
        key = project["id"]
        original = write_update(self.root, key, field="brief", text="Утверждена только проба А.", actor="manual",
                                revision=self.cli("show", key)["revision"])
        old = dict(id=key, revision=original["revision"], line=original["brief"]["line"], quote=original["brief"]["text"])
        self.home = project["direction"]
        note = self.note("Дегустация", "Утверждена только проба Б.")
        question = self.ask(old, note, reason="Какую пробу выпускать?")
        with self.assertRaises(ValueError):
            self.owner(question, clarification="Б.", change=dict(action="brief", target=note["id"], value=note["quote"]))
        decision = self.owner(question, clarification="Б.", change=dict(action="brief", target=key, value=note["quote"]))
        self.assertEqual(self.cli("project-updates", key)["revision"], original["revision"])
        result = self.apply(decision, "brief", text=note["quote"], target=key, source=note["id"])
        current = self.cli("project-updates", key)
        self.assertEqual(current["revision"], result["outcome"]["revision"])
        self.assertTrue(current["brief"]["acceptedByOwner"])
        self.assertEqual(current["brief"]["author"], "ai")
        self.assertEqual(current["brief"]["sources"][0]["id"], note["id"])
        self.assertEqual(result["sources"][0]["quote"], old["quote"])
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

    def test_clear_forecast_is_an_explicit_owner_choice_and_remains_protected(self) -> None:
        task = self.cli("task-create", "Провести проверку", "--direction", self.home, "--due", "2026-12-26")
        key = task["id"]
        schedule = Schedule(self.root)
        args = (key, "forecast", "2026-12-22")
        schedule.apply(*args, schedule.preview(*args, actor="manual")["revision"], actor="manual")
        pending, = [r for r in self.cli("gantt-feedback")["items"] if r["id"] == key]
        self.cli("gantt-reviewed", key, pending["token"])
        row = self.cli("task-show", key)
        ref = dict(id=key, revision=row["revision"], line=row["forecastLine"], quote=row["forecast"])
        question = self.ask(self.note("Новая оценка", "Срок проверки пока неизвестен."), ref, reason="Снять прогноз?")
        ready = self.owner(question, clarification="Сними.", change=dict(action="forecast", target=key, value=None))
        result = self.apply(ready, "forecast")
        self.assertTrue(self.apply(ready, "forecast")["replayed"])
        self.assertTrue(result["sources"][1]["currentRef"])
        current = self.cli("task-show", key)
        self.assertEqual((current["forecast"], current["completed"], current["due"]), (None, None, "2026-12-26"))
        self.assertIn(question["id"], schedule.history(key)[-1]["reason"])
        note = self.cli("show", self.after["id"])
        self.cli("gantt-edit", data=dict(id=key, revision=current["revision"], field="brief",
                                        text=note["body"], sources=[dict(path=note["path"], line=note["body_start"],
                                                                         quote=note["body"])]))
        self.assertEqual(self.cli("inbox-triage", "--resolved")["items"][0]["outcome"], result["outcome"])
        with self.assertRaisesRegex(ValueError, "ручного прогноза"):
            schedule.preview(*args, actor="ai")
        pending, = [r for r in self.cli("gantt-feedback")["items"] if r["id"] == key]
        self.cli("gantt-reviewed", key, pending["token"])
        self.assertEqual(self.cli("inbox-triage", "--resolved")["items"][0]["outcome"], result["outcome"])
        schedule.apply(*args, schedule.preview(*args, actor="manual")["revision"], actor="manual")
        self.assertTrue(self.cli("inbox-triage", "--resolved")["items"][0]["stale"])
        self.assertTrue(self.apply(ready, "forecast")["replayed"])
        self.assertEqual(self.cli("task-show", key)["forecast"], "2026-12-22")

    def test_mixed_queue_and_corrupt_question_do_not_block_other_items(self) -> None:
        ready = self.owner(self.ask(), clarification="Допиши.", change=self.proposal)
        (self.root / "Inbox/sample.txt").write_text("Ещё один материал.")
        self.assertEqual([x["status"] for x in self.cli("inbox-new")["items"]], ["new", "ready"])
        self.assertEqual(self.cli("inbox-new", "--offset", "1")["items"][0]["id"], ready["id"])
        path = state_store.state_path(self.root, "card_question", ready["id"])
        state = json.loads(path.read_text())
        state["change"]["value"] = "Подмена без решения владельца."
        path.write_text(json.dumps(state))
        self.assertEqual(self.cli("inbox-triage")["items"][0]["status"], "damaged")
        self.assertEqual(self.cli("inbox-new")["items"][0]["status"], "new")
        with self.assertRaises(storage.ConflictError):
            self.apply(ready)

    def test_withdrawn_direction_permission_keeps_the_answer_out_of_the_work_queue(self) -> None:
        before = write_update(self.root, self.home, field="brief", text=self.before["quote"], actor="manual",
                              revision=self.cli("show", self.home)["revision"])
        ref = dict(id=self.home, revision=before["revision"], line=before["brief"]["line"], quote=self.before["quote"])
        question = self.ask(ref, self.after)
        ready = self.owner(question, clarification="Исправь сводку направления.",
                           change=dict(action="brief", target=self.home, value=self.after["quote"]))
        self.cli("inbox-rule", data=dict(direction=self.home, instructions="Не меняйте сводки.",
                                        direction_fields=[], project_fields=[], expected_revision=None))
        self.assertEqual(self.cli("inbox-new")["total"], 0)
        self.assertEqual(self.cli("inbox-triage")["items"][0]["status"], "stale")
        with self.assertRaises(storage.ConflictError):
            self.apply(ready, "brief")
        self.assertEqual(self.cli("project-updates", self.home)["revision"], before["revision"])

    def test_unsupported_or_hidden_evidence_and_noop(self) -> None:
        for bad in (self.after, dict(self.before, revision="old"), dict(self.before, line=True),
                    dict(self.before, quote="Не найдено."), dict(self.before, path="bad"),
                    self.note("Правило", "<!-- скрыто -->")):
            with self.assertRaises(ValueError):
                self.ask(bad, self.after)
        ready = self.owner(self.ask(), clarification="Если ещё нет.", change={**self.proposal, "value": self.before["quote"]})
        result = self.apply(ready)
        self.assertEqual(result["outcome"]["action"], "keep")
        self.assertEqual(result["outcome"]["revision"], self.before["revision"])
        self.assertEqual(self.cli("inbox-new")["total"], 0)
