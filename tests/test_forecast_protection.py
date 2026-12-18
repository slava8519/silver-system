"""Owner forecasts survive regular agent updates, scenarios and old previews."""

from __future__ import annotations

from pathlib import Path
import tempfile
from typing import Any
import unittest

from examples.gantt_vault import generate
from second_brain.__main__ import command_line, run
from second_brain.core import storage
from second_brain.interfaces.web.planning_web import plan_task_write
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Dependencies, Planning, Schedule


class ForecastProtection(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = generate(Path(temp.name) / "Vault").resolve()
        self.parser = command_line()
        self.planning = Planning(self.root)
        self.schedule = Schedule(self.root)
        tasks = {r["title"]: r["id"] for r in self.planning.tasks()}
        self.tasks = [tasks[name] for name in (
            "Проверить восстановление базы", "Забрать дорожный набор", "Сравнить кедровые пробы",
        )]

    def cli(self, *args: str) -> dict[str, Any]:
        return run(self.parser.parse_args(["--vault", str(self.root), "--json", *args]))

    def web(self, task: str, value: str | None, *, field: str = "forecast") -> None:
        path = "/api/plan/schedule/"
        args = {"id": task, "field": field, "value": value, "reason": "Решение владельца"}
        preview = plan_task_write(self.root, path + "preview", args)
        result = plan_task_write(self.root, path + "apply", {**args, "revision": preview["revision"]})
        self.assertEqual((result["changed"], result["change"]["actor"]), (True, "manual"))

    def test_owner_clear_overrides_old_previews_and_survives_completion_and_replay(self) -> None:
        for task in self.tasks:
            with self.subTest(task=task):
                command = ("task-schedule", task)
                due = self.cli(*command)["due"]
                update = (*command, "--forecast", "2026-12-01")
                old = self.cli(*update)
                self.web(task, "2026-12-02")
                self.assertFalse(self.cli(*command, "--forecast", "2026-12-02")["changed"])
                with self.assertRaisesRegex(ValueError, "ручного прогноза"):
                    self.cli(*command, "--clear-forecast")
                with self.assertRaises(storage.ConflictError):
                    self.cli(*update, "--apply", old["revision"])
                confirmed = (*update, "--owner-confirmed", "--reason", "Владелец выбрал первое декабря.")
                stale = self.cli(*confirmed)
                self.web(task, None)
                with self.assertRaises(storage.ConflictError):
                    self.cli(*confirmed, "--apply", stale["revision"])
                self.web(task, "2020-04-25", field="completed")
                before = self.schedule.history(task)
                for extra in ((), ("--owner-confirmed",), ("--owner-confirmed", "--reason", " "),
                              ("--reason", "Прогноз пересчитан.")):
                    with self.assertRaisesRegex(ValueError, "ручного прогноза"):
                        self.cli(*update, *extra)
                self.assertEqual(self.schedule.history(task), before)
                apply = (*confirmed, "--apply", self.cli(*confirmed)["revision"])
                saved = self.cli(*apply)
                self.assertEqual((saved["forecast"], saved["due"], saved["completed"]),
                                 ("2026-12-01", due, "2020-04-25"))
                self.assertEqual((saved["change"]["actor"], saved["change"]["ownerConfirmed"]), ("ai", True))
                clear = (*command, "--clear-forecast")
                with self.assertRaisesRegex(ValueError, "ручного прогноза"):
                    self.cli(*clear)
                decision = (*clear, "--owner-confirmed", "--reason", "Владелец отозвал прогноз.")
                self.cli(*decision, "--apply", self.cli(*decision)["revision"])
                replay = self.cli(*apply)
                self.assertEqual((replay["replayed"], replay["changed"], replay["forecast"]), (True, False, None))
                with self.assertRaisesRegex(ValueError, "ручного прогноза"):
                    self.cli(*update)
                self.assertEqual(len(self.schedule.history(task)), len(before) + 2)

    def test_untracked_markdown_date_and_removal_of_an_agent_estimate_are_protected(self) -> None:
        new = self.planning.create_task("Запланировать следующую серию")
        path = self.root / new["path"]
        path.write_text(path.read_text().replace("---\n", '---\nforecast: "2026-12-10"\n', 1))
        old = self.planning.task(self.tasks[0])
        changed = self.root / old["path"]
        changed.write_text(changed.read_text().replace(f'forecast: "{old["forecast"]}"', "forecast: null"))
        self.assertIsNone(self.planning.task(old["id"])["forecast"])
        for task in (new["id"], old["id"]):
            with self.assertRaisesRegex(ValueError, "ручного прогноза"):
                self.schedule.preview(task, "forecast", "2026-12-11", actor="ai")
            preview = Dependencies(self.root).preview(task, "2026-12-11")
            self.assertTrue(preview["rows"][0]["protected"])
            with self.assertRaisesRegex(ValueError, "ручной прогноз"):
                Dependencies(self.root).apply(task, "2026-12-11", preview["revision"])

    def test_mcp_compatibility_cannot_impersonate_owner_or_override_a_confirmed_forecast(self) -> None:
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        task = self.tasks[-1]
        self.web(task, None)
        date = "2026-12-09"
        edit = dict(action="schedule", id=task, field="forecast", value=date)
        scenario = dict(action="scenario", id=task, forecast=date)
        for args in (edit, scenario):
            for request in (args, {**args, "revision": "a" * 64}):
                reply = server.call_tool("task_manage", {**request, "actor": "manual"})
                self.assertTrue(reply["isError"])
                self.assertIn("actor='ai'", reply["content"][0]["text"])
        self.assertTrue(server.call_tool("task_manage", edit)["isError"])
        preview = server.call_tool("task_manage", scenario)["structuredContent"]
        self.assertTrue(preview["rows"][0]["protected"])
        self.assertEqual(preview["protectedTotal"], 1)
        self.assertTrue(server.call_tool("task_manage", {**scenario, "revision": preview["revision"]})["isError"])
        self.assertIsNone(self.planning.task(task)["forecast"])
        owner = {**edit, "owner_confirmed": True, "reason": "Владелец подтвердил 9 декабря."}
        revision = server.call_tool("task_manage", owner)["structuredContent"]["revision"]
        saved = server.call_tool("task_manage", {**owner, "revision": revision})["structuredContent"]
        self.assertEqual((saved["change"]["actor"], saved["forecast"]), ("ai", date))
        self.assertTrue(server.call_tool("task_manage", {**edit, "value": None})["isError"])
        self.assertEqual(self.cli("task-scenario", task, "--forecast", "2026-12-10")["protectedTotal"], 1)
