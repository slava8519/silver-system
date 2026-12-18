"""Owner review in Chromium and a later «Разбери всё новое» in a separate CLI process."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from examples.planning_vault import create_examples
from second_brain.__main__ import command_line, run
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.interfaces.web.work_control import owner_url

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


class CardQuestionsBrowser(unittest.TestCase):
    def cli(self, *args: str, data: Any = None) -> dict[str, Any]:
        request = self.parser.parse_args(["--vault", str(self.root), "--json", *args])
        with patch("sys.stdin", io.StringIO(json.dumps(data, ensure_ascii=False))):
            return run(request)

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "vault"
        create_examples(self.root)
        self.parser = command_line()

    def review(self, scenario: str, reason: str, sources: list[dict[str, Any]]) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Для проверки в браузере нужен Node.js.")
        plans = []
        question = {"id": None}
        if scenario == "forecast":
            for title in ("Запуск Маяка", "План недели"):
                plan = self.cli("plan-create", title)
                self.cli("plan-add", plan["id"], sources[0]["id"])
                plans.append(plan["id"])
        else:
            self.cli("inbox-triage", "--ask", data={"reason": reason, "sources": sources})
            question, = self.cli("inbox-triage")["items"]
        self.assertEqual(self.cli("inbox-new")["total"], 0)

        server, thread = start_background(self.root)
        self.addCleanup(stop_background, server, thread)
        url = f"http://127.0.0.1:{server.server_port}/#inbox"
        fixture = {"scenario": scenario, "plans": plans, "id": question["id"], "reason": reason, "sources": sources,
                   "ownerUrl": owner_url(server.server_port, server.owner.key),
                   "cli": [sys.executable, "-m", "second_brain", "--vault", str(self.root), "--json"]}
        driver = Path(__file__).resolve().parent / "browser" / "card-questions.mjs"
        with chromium() as profile, profile.cdp() as port:
            result = subprocess.run([node, str(driver), str(port), url, json.dumps(fixture)],
                                    check=False, cwd=driver.parents[2], capture_output=True, text=True, timeout=70)
        if result.returncode == 77:
            self.skipTest("Нужен Node.js со встроенным WebSocket.")
        self.assertEqual(result.returncode, 0, result.stderr)
        for directory in ("Inbox", "Sources/Originals"):
            self.assertFalse(any(path.is_file() for path in (self.root / directory).rglob("*")))

    def test_owner_revises_answer_then_agent_applies_it_without_an_incoming_document(self) -> None:
        direction, = self.cli("list", "--type", "direction", "--match", "Парфюмерия")["items"]

        def create(kind: str, title: str, body: str) -> dict[str, Any]:
            row = self.cli("create", kind, title, "--body", body, "--direction", direction["id"])
            return self.cli("show", row["id"])

        project = create("project", "Кедровый выпуск", "Подготовить пробную партию.")
        old = create("note", "Первый отбор", "Для партии выбрана только проба А.")
        current = self.cli("project-update", project["id"], "--revision", project["revision"],
                           "--field", "brief", "--text", old["body"], "--source", old["path"],
                           "--line", str(old["body_start"]), "--quote", old["body"])
        note = create("note", "Итоговый протокол", "Для партии выбрана только проба Б.")
        sources = [
            {"id": project["id"], "revision": current["revision"], "line": current["brief"]["line"],
             "quote": current["brief"]["text"]},
            {"id": note["id"], "revision": note["revision"], "line": note["body_start"], "quote": note["body"]},
        ]
        reason = "В сводке выбрана проба А, в итоговом протоколе Б. Какую оставить?"
        self.review("brief", reason, sources)
        brief = self.cli("project-updates", project["id"])["brief"]
        self.assertEqual(brief["text"], note["body"])
        self.assertTrue(brief["manual"] and brief["acceptedByOwner"])
        self.assertEqual(brief["author"], "ai")
        with self.assertRaises(ValueError):
            self.cli("project-update", project["id"], "--revision", self.cli("show", project["id"])["revision"],
                     "--field", "brief", "--text", old["body"], "--source", old["path"],
                     "--line", str(old["body_start"]), "--quote", old["body"])
        source, = brief["sources"]
        self.assertEqual((source["id"], source["line"], source["quote"]),
                         (note["id"], note["body_start"], note["body"]))
        self.assertEqual(self.cli("show", note["id"])["revision"], note["revision"])
        self.assertEqual(self.cli("inbox-new")["total"], 0)

    def test_changed_evidence_hides_the_answer_and_stops_automatic_review(self) -> None:
        row, = self.cli("list", "--type", "note", "--match", "Памятка для поездок")["items"]
        checklist = self.cli("show", row["id"])
        note = self.cli("create", "note", "Сборы", "--body", "Ключ положили в красный чехол.",
                        "--direction", checklist["direction"])
        sources = [
            {"id": card["id"], "revision": card["revision"], "line": card["body_start"], "quote": card["body"]}
            for card in (checklist, self.cli("show", note["id"]))
        ]
        self.review("stale", "Цвета чехла расходятся. Где ключ?", sources)
        self.assertEqual(self.cli("show", checklist["id"])["revision"], checklist["revision"])
        self.assertEqual(self.cli("inbox-new")["total"], 0)

    def test_owner_explicitly_corrects_a_manual_forecast_without_moving_the_due_date(self) -> None:
        project, = self.cli("list", "--type", "project", "--match", "Переезд базы заказов")["items"]
        row = self.cli("task-create", "Настроить перенос", "--project", project["id"], "--due", "2026-12-21")
        message = self.cli("create", "note", "Оценка команды", "--direction", project["direction"],
                           "--body", "По оценке команды перенос ожидается 2026-12-23.")
        note = self.cli("show", message["id"])
        sources = [
            {"id": row["id"]},
            {"id": note["id"], "revision": note["revision"], "line": note["body_start"], "quote": note["body"]},
        ]
        self.review("forecast", "Прогноз команды расходится с вашим. Какую дату оставить?", sources)
        saved = self.cli("task-show", row["id"])
        self.assertEqual((saved["forecast"], saved["due"], saved["completed"]), ("2026-12-23", "2026-12-21", None))
        history = self.cli("task-schedule", row["id"], "--history")["items"]
        self.assertEqual(len(history), 2)
        original, = [change for change in history if change["actor"] == "manual"]
        self.assertEqual(original["reason"], "Окно стенда подтверждено.")
        update, = [change for change in history if change["actor"] == "ai"]
        self.assertTrue(update["ownerConfirmed"])
        source, = update["sources"]
        self.assertEqual((source["id"], source["line"], source["quote"]),
                         (note["id"], note["body_start"], note["body"]))
        self.assertEqual((update["before"], update["after"]), ("2026-12-19", "2026-12-23"))
