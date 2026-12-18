"""Rehearse local planning in separate CLI processes on disposable example vaults."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import unittest

from examples import gantt_vault, okr_vault


class DirectPlanningCLI(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "Учебный план"

    def cli(self, *args: str, stdin: str | None = None) -> dict[str, Any]:
        result = subprocess.run(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), "--json", *args],
            input=stdin, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, (args[0], result.stderr))
        return json.loads(result.stdout)

    def test_forecast_in_two_plans_for_each_direction(self) -> None:
        gantt_vault.generate(self.root)
        cases = (
            ("Проверить восстановление базы", "Окно проверки на стенде",
             "Новый прогноз проверки — 27 ноября 2026 года.", "2026-11-27"),
            ("Забрать дорожный набор", "Сообщение о выдаче набора",
             "Теперь рассчитываю забрать набор 28 ноября 2026 года.", "2026-11-28"),
            ("Сравнить кедровые пробы", "Окно сравнения кедровых проб",
             "Новый прогноз — 26 ноября 2026 года.", "2026-11-26"),
        )
        for title, note, quote, forecast in cases:
            with self.subTest(task=title):
                task, = self.cli("task-list", "--match", title)["items"]
                hit, = self.cli("search", quote, "--brief", "--limit", "1")["items"]
                self.assertEqual(hit["title"], note)
                line = str(hit["start"])
                self.assertIn(quote, self.cli("read", hit["path"], line, line)["text"])
                change = ("task-schedule", task["id"], "--forecast", forecast,
                          "--source", hit["path"], "--line", line, "--quote", quote)
                preview = self.cli(*change)
                self.assertEqual((preview["before"], preview["after"]), (task["forecast"], forecast))
                self.assertEqual(self.cli("task-schedule", task["id"])["forecast"], task["forecast"])
                saved = self.cli(*change, "--apply", preview["revision"])
                self.assertEqual(len({p["id"] for p in saved["plans"]}), 2)
                for plan in saved["plans"]:
                    row, = self.cli("plan-show", plan["id"], "--task", task["id"])["items"]
                    self.assertEqual((row["id"], row["forecast"], row["due"], row["completed"]),
                                     (task["id"], forecast, task["due"], task["completed"]))
                history = self.cli("task-history", task["id"], "--field", "forecast")
                self.assertEqual(history["total"], 2)
                latest = history["items"][0]
                self.assertEqual((latest["revision"], latest["after"]), (preview["revision"], forecast))
                self.assertEqual(latest["sources"][0]["quote"], quote)
        self.assertEqual(self.cli("check")["status"], "ok")

    def test_review_meeting_and_record_one_estimate_across_plans(self) -> None:
        okr_vault.generate(self.root)
        task, = self.cli("task-list", "--match", "Проверить восстановление базы")["items"]
        project = self.cli("show", task["project"], "--brief")
        card = self.cli("gantt-row", task["id"])
        rule, = self.cli("inbox-rules", "--direction", task["direction"])["items"]
        quote = "2026-11-23. По Маяку сверили число заказов после восстановления базы. Осталось сверить сумму оплат."
        captured = self.cli("inbox-text", "--title", "Встреча Маяка", "--request-id", "mayak-review", stdin=quote)
        page = self.cli("inbox-read", captured["path"])
        line, = [item["n"] for item in page["lines"] if item["text"] == quote]
        action = {
            "kind": "project_event", "direction": task["direction"], "project": project["id"],
            "rule_revision": rule["revision"], "expected_revision": project["revision"],
            "date": "2026-11-23", "line": line, "quote": quote, "summary": quote,
            "targets": [{"kind": "task", "id": task["id"], "revision": card["revision"], "summary": quote}],
        }
        request = {"path": captured["path"], "revision": page["revision"], "actions": [action]}
        receipt = self.cli("inbox-apply", stdin=json.dumps(request, ensure_ascii=False))
        self.assertFalse(receipt["triage"])
        self.assertEqual(receipt["check"]["status"], "ok")
        event, = self.cli("project-updates", project["id"], "--limit", "1")["events"]
        updated = self.cli("gantt-row", task["id"])
        work, = updated["latest"]
        source = work["sources"][0]
        self.assertEqual(source["id"], event["sources"][0]["id"])
        self.assertEqual(source["id"], receipt["source"]["id"])
        original = self.cli("original", source["id"], "--start", str(source["line"]), "--limit", "1")
        self.assertEqual(original["lines"][0]["text"], quote)
        saved = self.cli("task-readiness", task["id"], "--revision", updated["revision"],
                         "--actor", "ai", "--kind", "estimate", "--value", "50", "--date", work["date"],
                         "--source", source["path"], "--line", str(source["line"]), "--quote", quote,
                         "--reason", "Сверили число заказов. Осталась проверка суммы оплат.")
        after = self.cli("gantt-row", task["id"])
        self.assertEqual(after["revision"], saved["revision"])
        reading = after["readiness"]
        self.assertEqual((reading["kind"], reading["actor"], reading["date"]), ("estimate", "ai", "2026-11-23"))
        self.assertEqual(reading["workEventId"], work["id"])
        self.assertEqual(reading["source"]["quote"], quote)
        self.assertIsNone(after["completed"])
        quarter = self.cli("okr-progress", "--match", "OKR на IV квартал", "--details", "calculation")
        self.assertEqual(quarter["summary"]["uniqueTasks"], 3)
        for name in ("Запуск Маяка", "План недели", "OKR на IV квартал"):
            plan, = self.cli("plan-list", "--match", name)["items"]
            if name == "OKR на IV квартал":
                self.assertEqual(plan["id"], quarter["planId"])
            page = self.cli("plan-readiness", plan["id"], "--limit", "20")
            row, = [row for row in page["items"] if row["id"] == task["id"]]
            self.assertEqual(row["value"], "50")
        self.assertEqual(self.cli("task-readiness", task["id"])["total"], 1)
        self.assertEqual(self.cli("check")["status"], "ok")
