"""One task card, two planned dates, separate agreement, forecast and evidence."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

from second_brain.core import storage
from second_brain.interfaces.web.planning_web import plan_task_write
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Cycles, Dependencies, Gantt, GanttFeedback, Planning
from second_brain.vault.api import check_vault

if __package__:
    from .cli_test_helpers import run_cli_json
else:
    from cli_test_helpers import run_cli_json


class PlannedDates(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.server = SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)
        self.planning = Planning(self.root)
        self.item = self.planning.create_task("1.2.1 Замены и согласование замен", due="2027-02-03")["id"]
        self.args = dict(action="schedule", id=self.item, field="start", value="2027-01-21", actor="ai",
                         reason="После самовывоза по решению владельца", owner_confirmed=True)

    def call(self, tool: str, **args: Any) -> dict[str, Any]:
        reply = self.server.call_tool(tool, args)
        text = reply["content"][0]["text"]
        self.assertFalse(reply["isError"], text)
        self.assertLessEqual(len(text.encode()), 8800)
        return reply["structuredContent"]

    def error(self, tool: str = "task_manage", **args: Any) -> str:
        reply = self.server.call_tool(tool, args)
        self.assertTrue(reply["isError"], args)
        return reply["content"][0]["text"]

    def web(self, task: str, field: str, value: str | None) -> None:
        args = {"id": task, "field": field, "value": value}
        preview = plan_task_write(self.root, "/api/plan/schedule/preview", args)
        self.assertEqual(preview["actor"], "manual")
        self.assertEqual(preview["taskRevision"], self.planning.task(task)["revision"])
        plan_task_write(self.root, "/api/plan/schedule/apply", {**args, "revision": preview["revision"]})

    def test_move_start_without_shifting_any_other_date_or_snapshot(self) -> None:
        pickup = self.planning.create_task("Самовывоз")["id"]
        self.web(pickup, "forecast", "2027-01-20")
        self.web(self.item, "forecast", "2027-02-03")
        self.web(self.item, "baseline", "2027-01-10")
        Dependencies(self.root).link(self.item, pickup)
        detail = Gantt(self.root).detail(self.item)
        plan_task_write(self.root, "/api/plan/task/edit", {
            "id": self.item, "revision": detail["revision"], "field": "start", "value": "2026-12-28",
        })
        closed, active = [self.planning.create_plan(title)["id"] for title in ("Снимок", "OKR Q1 2027")]
        self.planning.add_task(closed, self.item)
        cycles = Cycles(self.root)
        cycles.close(closed, cycles.preview(closed)["revision"])
        frozen = self.planning.view(closed)
        for task in (pickup, self.item):
            self.planning.add_task(active, task)
        row = self.planning.task(self.item)
        preview = self.call("task_manage", **self.args)
        self.assertEqual(preview["taskRevision"], row["revision"])
        self.assertEqual(self.planning.task(self.item), row)
        self.assertEqual([p["id"] for p in preview["plans"]], [active])
        predecessor, = preview["predecessors"]
        self.assertEqual((predecessor["id"], predecessor["finish"], predecessor["conflict"]),
                         (pickup, "2027-01-20", False))
        self.assertEqual((preview["before"], preview["after"]), ("2026-12-28", "2027-01-21"))
        apply = dict(self.args, revision=preview["revision"])
        self.error(**apply, dry_run=True)
        self.error(**dict(apply, reason="Другая причина"))
        saved = self.call("task_manage", **apply)
        self.assertTrue(saved["changed"])
        self.assertTrue(self.call("task_manage", **apply)["replayed"])
        detail = self.call("plan_read", action="task_show", id=self.item)
        self.assertEqual(detail["revision"], saved["taskRevision"])
        self.assertEqual((detail["start"], detail["baseline"], detail["due"], detail["forecast"], detail["completed"]),
                         ("2027-01-21", "2027-01-10", "2027-02-03", "2027-02-03", None))
        latest, earlier = self.call("plan_read", action="task_history", id=self.item, field="start")["items"]
        self.assertEqual((latest["actor"], latest["ownerConfirmed"], latest["domain"]), ("ai", True, "ganttHistory"))
        self.assertEqual((latest["revision"], earlier["actor"]), (preview["revision"], "manual"))
        self.assertEqual(earlier["after"], latest["before"])
        self.assertEqual([t["id"] for t in Dependencies(self.root).links(self.item)["predecessors"]], [pickup])
        self.assertEqual(self.planning.view(closed), frozen)
        self.assertEqual(frozen["items"][0]["start"], "2026-12-28")
        self.assertEqual(Gantt(self.root).view(active)["items"][-1]["start"], "2027-01-21")
        self.assertEqual(check_vault(self.root)["status"], "ok")

    def test_preview_binds_card_membership_and_other_end_of_links(self) -> None:
        plan = self.planning.create_plan("Новый период")
        draft = self.call("task_manage", **self.args)
        self.planning.add_task(plan["id"], self.item)
        self.error(**self.args, revision=draft["revision"])
        draft = self.call("task_manage", **self.args)
        child = self.planning.create_task("Проверить")["id"]
        Dependencies(self.root).link(child, self.item)
        self.error(**self.args, revision=draft["revision"])
        draft = self.call("task_manage", **self.args)
        self.assertEqual(draft["successors"][0]["id"], child)
        self.web(child, "start", "2027-01-15")
        self.error(**self.args, revision=draft["revision"])
        draft = self.call("task_manage", **self.args)
        self.web(self.item, "start", "2027-01-11")
        self.error(**self.args, revision=draft["revision"])
        self.assertEqual(self.planning.task(self.item)["start"], "2027-01-11")
        draft = self.call("task_manage", **dict(self.args, field="forecast"))
        self.assertTrue(draft["successors"][0]["conflict"])

    def test_checked_sources_and_protection_of_manual_yaml_values_and_clears(self) -> None:
        note = storage.create(self.root, "note", "Согласование", "Начало 2027-01-21")
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        args = dict(action="schedule", id=self.item, field="start", value="2027-01-21", sources=[source])
        self.error(**dict(args, actor="manual"))
        self.error(**dict(args, value="2027-01-20"))
        self.error(**dict(args, sources=[]))
        self.error(**dict(self.args, value="2027-02-04"))
        mark = self.planning.create_task("Веха", kind="milestone")["id"]
        self.error(**dict(self.args, id=mark))
        draft = self.call("task_manage", **args)
        original = note.read_bytes()
        note.write_bytes(original.replace(b"01-21", b"01-22"))
        self.error(**args, revision=draft["revision"])
        note.write_bytes(original)
        self.call("task_manage", **args, revision=draft["revision"])
        change, = self.call("plan_read", action="task_history", id=self.item, field="start")["items"]
        self.assertEqual(change["sources"][0]["quote"], "Начало 2027-01-21")
        event, = Gantt(self.root).detail(self.item)["history"]
        self.assertEqual(event["sources"], change["sources"])
        self.assertIn("href", event["sources"][0])
        self.assertNotIn("requestHash", event)
        path = self.root / self.planning.task(self.item)["path"]
        path.write_bytes(path.read_bytes().replace(b"01-21", b"01-18"))
        self.assertIn("owner_confirmed", self.error(**args))
        self.web(self.item, "start", None)
        self.assertIn("owner_confirmed", self.error(**args))
        self.error(**dict(args, action="gantt_edit", revision=self.planning.task(self.item)["revision"]))
        self.assertIsNone(self.planning.task(self.item)["start"])

    def test_planned_dates_cannot_be_inferred_from_the_forecast_or_dateline(self) -> None:
        note = storage.create(self.root, "note", "Сроки",
                              "2027-01-21. Прогноз сдачи 2027-02-03.\n"
                              "Плановое начало 2027-01-21, плановое окончание 2027-02-02.")
        first = storage.read_record(note)["body_start"]
        ref = {"path": note.relative_to(self.root).as_posix(), "line": first}
        for field in ("start", "baseline"):
            args = dict(action="schedule", id=self.item, field=field)
            self.error(**args, value="2027-01-25", sources=[ref])
            self.error(**args, value="2027-01-21", sources=[ref], date_basis={"expression": "2027-02-03", "source": 0})
            planned = dict(ref, line=first + 1)
            value, missing = ("2027-01-21", "2027-02-03") if field == "start" else ("2027-02-02", "2027-01-20")
            self.error(**args, value=missing, sources=[planned])
            self.error(**args, value=value, source=planned)
            self.assertTrue(self.call("task_manage", **args, value=value, sources=[planned])["changed"])

    def test_invalid_selector_omits_unrelated_changes_hint(self) -> None:
        message = self.error("plan_read", action="task_show", id=self.item, plan_id="plan-id")
        self.assertIn("Invalid argument plan_id", message)
        self.assertIn("work_events=true", message)
        self.assertNotIn("changes", message)
        message = self.error("plan_read", action="task_show", id=self.item, changes=True)
        self.assertIn("Invalid argument changes", message)
        self.assertNotIn("plan_id", message)

    def test_cli_and_mcp_share_a_baseline_and_manual_feedback(self) -> None:
        def cli(*args: str) -> dict[str, Any]:
            return run_cli_json(self.root, *args)

        args = ("task-schedule", self.item, "--baseline", "2027-01-10", "--owner-confirmed", "--reason", "Согласовано")
        preview = cli(*args)
        self.call("task_manage", action="schedule", id=self.item, field="baseline", value="2027-01-10",
                  revision=preview["revision"], reason="Согласовано", owner_confirmed=True)
        self.assertEqual(cli("task-history", self.item, "--field", "baseline")["items"],
                         self.call("plan_read", action="task_history", id=self.item, field="baseline")["items"])
        feedback = GanttFeedback(self.root)
        task, = feedback.pending()
        feedback.acknowledge(self.item, task["token"])
        self.web(self.item, "baseline", None)
        task, = feedback.pending()
        self.assertIsNone(task["baseline"])
