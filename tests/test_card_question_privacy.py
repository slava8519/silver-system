"""Recheck both card references and their original permissions throughout Inbox review."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch

from second_brain.__main__ import command_line, run
from second_brain.core import storage
from second_brain.inbox.api import Batch
from second_brain.interfaces.web.intake_web import intake_or_people_route
from second_brain.interfaces.web.workspace_web import post_inbox_or_person_route
from second_brain.people.api import People
from second_brain.planning.api import Gantt, Planning, Schedule
from second_brain.project_records.api import read_updates, write_update


class CardQuestionPrivacy(unittest.TestCase):
    original = "СкрытыйПротокол. Прогноз 2026-10-12."
    old = "Была выбрана ЗакрытаяПартия."
    new = "Выбрана НоваяПроба."
    reason = "Какую партию сохранить?"
    answer = "По согласованию с Лабораторией."

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize((Path(tmp.name) / "Vault").resolve())
        self.parser = command_line()
        self.digest = sha256(self.original.encode()).hexdigest()
        self.path = f"Sources/Originals/{self.digest}.txt"
        (self.root / self.path).write_bytes(self.original.encode())
        self.source = {"path": self.path, "line": 1, "quote": self.original}
        self.note = self.record("note", "Сверка", self.new)
        project = self.record("project", "Парфюмерия", "Серия для теста")
        # A non-primary original must still protect the derived text.
        public = self.record("note", "План", "Предварительная проба.")
        row = write_update(
            self.root,
            project["id"],
            field="brief",
            text=self.old,
            revision=project["revision"],
            sources=[{"path": public["path"], "line": public["body_start"], "quote": public["body"]}, self.source],
        )
        self.project = {"id": row["id"], "revision": row["revision"], "line": row["brief"]["line"], "quote": self.old}
        self.proposal = {"action": "brief", "target": row["id"], "value": self.new}

    def cli(self, *args: str, data: Any = None) -> dict[str, Any]:
        request = self.parser.parse_args(["--vault", str(self.root), "--json", *args])
        with patch("sys.stdin", io.StringIO(json.dumps(data, ensure_ascii=False))):
            return run(request)

    def record(self, kind: str, title: str, text: str) -> dict[str, Any]:
        return self.cli("show", self.cli("create", kind, title, "--body", text)["id"])

    def withdraw(self) -> None:
        # A new owner privacy decision does not change either of the two card revisions.
        path = "Inbox/review.txt"
        (self.root / path).write_bytes(self.original.encode())
        Batch(self.root).apply(
            {
                "path": path,
                "revision": self.digest,
                "actions": [{"kind": "context", "line": 1, "quote": self.original, "personal": True}],
            }
        )

    def ask(self, first: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
        second = {"id": other["id"], "revision": other["revision"], "line": other["body_start"], "quote": other["body"]}
        return self.cli("inbox-triage", "--ask", data={"reason": self.reason, "sources": [first, second]})

    def approve(self, question: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
        response = post_inbox_or_person_route(
            self.root,
            People(self.root),
            "/api/inbox/resolve",
            {
                "id": question["id"],
                "revision": question["revision"],
                "action": "answer",
                "clarification": self.answer,
                "change": change,
            },
            language="ru",
        )
        self.assertEqual(response[0], 200)
        return response[1]

    def hidden(self, row: dict[str, Any], resolved: bool) -> None:
        self.assertEqual(row["status"], "resolved" if resolved else "stale")
        self.assertTrue(row["stale"])
        self.assertEqual(row["sources"], [])
        for field in ("reason", "change", "clarification", "reviewReason"):
            self.assertNotIn(field, row)
        for fragment in (self.reason, self.answer, self.new, self.old, self.original, self.digest):
            self.assertNotIn(fragment, str(row))
        for entry in row["history"]:
            self.assertEqual(set(entry), {"actor", "action", "at"})
        if resolved:
            self.assertEqual(set(row["outcome"]), {"action"})

    def check_review(self, *, resolved: bool = False) -> None:
        self.assertEqual(self.cli("inbox-new")["total"], 0)
        cli = self.cli("inbox-triage", *(["--resolved"] if resolved else []))
        route = "/api/inbox/triage"
        web = intake_or_people_route(
            self.root,
            People(self.root),
            route,
            {"resolved": "1" if resolved else "0"},
            request_path=route,
            language="ru",
        )
        for page in (cli, web[1]):
            (row,) = page["items"]
            self.hidden(row, resolved)

    def test_withdrawn_secondary_original_blocks_approval_and_publication(self) -> None:
        question = self.ask(self.project, self.note)
        saved = self.approve(question, self.proposal)
        (ready,) = self.cli("inbox-new")["items"]
        self.assertEqual(ready["clarification"], self.answer)
        self.assertNotIn(self.original, str(ready))
        self.assertNotIn(self.digest, str(ready))
        self.withdraw()
        self.check_review()
        with self.assertRaises(ValueError):
            self.ask(self.project, self.note)
        with self.assertRaises(storage.ConflictError):
            self.approve(saved, self.proposal)
        with self.assertRaises(storage.ConflictError):
            self.cli(
                "inbox-apply", data={"card_question": saved["id"], "revision": saved["revision"], "action": "brief"}
            )
        self.assertEqual(read_updates(self.root, self.project["id"])["revision"], self.project["revision"])

    def test_replaced_brief_still_checks_old_original_for_history_and_replay(self) -> None:
        saved = self.approve(self.ask(self.project, self.note), self.proposal)
        request = {"card_question": saved["id"], "revision": saved["revision"], "action": "brief"}
        result = self.cli("inbox-apply", data=request)
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["sources"][0]["quote"], self.old)
        self.assertEqual(result["outcome"]["text"], self.new)
        self.withdraw()
        current = read_updates(self.root, self.project["id"])
        self.assertEqual(current["brief"]["text"], self.new)
        self.check_review(resolved=True)
        replay = self.cli("inbox-apply", data=request)
        self.assertTrue(replay["replayed"])
        self.hidden(replay, resolved=True)
        self.assertEqual(current["revision"], read_updates(self.root, self.project["id"])["revision"])

    def test_deleted_substituted_and_renamed_sources_do_not_authorize_an_edit(self) -> None:
        saved = self.approve(self.ask(self.project, self.note), self.proposal)
        path = self.root / self.note["path"]
        old = path.read_bytes()
        moved = path.with_name("Moved.md")
        path.rename(moved)
        self.check_review()
        moved.unlink()
        self.check_review()
        path.write_bytes(old.replace(self.note["id"].encode(), b"replacement-id"))
        self.check_review()
        with self.assertRaises(storage.ConflictError):
            self.cli(
                "inbox-apply", data={"card_question": saved["id"], "revision": saved["revision"], "action": "brief"}
            )
        path.write_bytes(old)
        self.assertEqual(self.cli("inbox-new")["items"][0]["revision"], saved["revision"])
        (self.root / self.path).write_bytes(b"Another original")
        self.check_review()
        self.assertEqual(read_updates(self.root, self.project["id"])["revision"], self.project["revision"])

    def test_no_secondary_publication_of_original_based_text(self) -> None:
        second = self.record("project", "Выпуск", "Срок не подтверждён.")
        for action, target in (("brief", second), ("append", self.note)):
            with self.subTest(action=action):
                item = self.ask(self.project, target)
                self.assertFalse(item["sources"][1].get("action"))
                with self.assertRaises(ValueError):
                    self.approve(item, {"action": action, "target": target["id"], "value": self.old})
                self.assertEqual(self.cli("show", target["id"])["revision"], target["revision"])

    def test_task_paragraph_can_be_withdrawn_without_a_revision_change(self) -> None:
        task = Planning(self.root).create_task("Определить образец", project=self.project["id"])
        gantt = Gantt(self.root)
        saved = gantt.edit(
            {
                "id": task["id"],
                "field": "brief",
                "revision": gantt.detail(task["id"])["revision"],
                "actor": "ai",
                "text": self.old,
                "sources": [self.source],
            }
        )
        raw = Planning(self.root).find("task", task["id"])[1]
        line = raw.decode().splitlines().index(self.old) + 1
        question = self.ask(
            {"id": task["id"], "revision": saved["revision"], "line": line, "quote": self.old}, self.note
        )
        self.assertFalse(question["sources"][1].get("action"))
        self.withdraw()
        self.check_review()

    def approved_forecast(self) -> tuple[str, dict[str, Any]]:
        task = Planning(self.root).create_task("Получить заказ", project=self.project["id"])
        schedule = Schedule(self.root)
        args = (task["id"], "forecast", "2026-10-12")
        preview = schedule.preview(*args, actor="ai", sources=[self.source])
        schedule.apply(*args, preview["revision"], actor="ai", sources=[self.source])
        row = Planning(self.root).find("task", task["id"])[2]
        question = self.ask(
            {
                "id": task["id"],
                "revision": row["revision"],
                "line": row["field_lines"]["forecast"],
                "quote": "2026-10-12",
            },
            self.note,
        )
        saved = self.approve(question, {"action": "forecast", "target": task["id"], "value": "2026-10-13"})
        return task["id"], {"card_question": saved["id"], "revision": saved["revision"], "action": "forecast"}

    def test_withdrawn_protocol_blocks_the_approved_forecast(self) -> None:
        task, request = self.approved_forecast()
        self.assertEqual(self.cli("inbox-new")["total"], 1)
        self.withdraw()
        self.check_review()
        with self.assertRaises(storage.ConflictError):
            self.cli("inbox-apply", data=request)
        self.assertEqual(Planning(self.root).find("task", task)[2]["forecast"], "2026-10-12")

    def test_forecast_reference_rechecks_the_protocol_after_a_new_forecast(self) -> None:
        task, request = self.approved_forecast()
        result = self.cli("inbox-apply", data=request)
        self.assertEqual(result["outcome"]["text"], "2026-10-13")
        self.assertEqual(Schedule(self.root).history(task)[-1]["sources"], [])
        self.withdraw()
        self.check_review(resolved=True)
        self.assertEqual(Planning(self.root).find("task", task)[2]["forecast"], "2026-10-13")
