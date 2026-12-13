"""Counts for complete active and frozen plans through the MCP read path."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults, Progress
from second_brain.planning.api import Cycles, Planning, Schedule, plan_list, plan_summary, set_scope


class PlanSummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault", language="ru")
        self.planning = Planning(self.root)
        self.server = SecondBrainMCPServer(self.root, lang="ru")
        self.addCleanup(self.server.close)
        self.plan = self.planning.create_plan("Первый цикл")
        self.directions = [
            storage.read_record(storage.create(self.root, "direction", label))["id"]
            for label in ("ИТ-проекты", "Личное", "Парфюмерия")
        ]

    def read(self, action: str, **kwargs: object) -> dict:
        reply = self.server.call_tool("plan_read", {"action": action, **kwargs})
        wire = reply["content"][0]["text"]
        self.assertFalse(reply["isError"], wire[:180])
        if action == "summary":
            self.assertLessEqual(len(wire.encode()), kwargs.get("max_chars", 8800))
            self.assertNotIn("items", reply["structuredContent"])
            self.assertNotIn("objectives", reply["structuredContent"])
        return reply["structuredContent"]

    def complete(self, task_id: str) -> None:
        dates = Schedule(self.root)
        args = {"actor": "manual", "reason": "Проверено"}
        preview = dates.preview(task_id, "completed", "2024-01-15", **args)
        dates.apply(task_id, "completed", "2024-01-15", preview["revision"], **args)

    def test_summary_has_exact_task_coverage_and_filters_before_pagination(self) -> None:
        pid = self.plan["id"]
        it, home, perfume = self.directions
        project = storage.read_record(storage.create(self.root, "project", "Выпуск", direction=it))
        done = self.planning.create_task("Проверить сборку", project=project["id"])
        ready = self.planning.create_task("Заказать доставку", direction=home)
        open_task = self.planning.create_task("Сверить состав", direction=perfume, kind="milestone")
        self.complete(done["id"])
        card = self.root / ready["path"]
        card.write_text(card.read_text().replace("---\n", '---\nstatus: "Ждём"\n', 1), encoding="utf-8")
        Progress(self.root).set_readiness(
            ready["id"], value=100, kind="fact", actor="manual", reason="Готово к приёмке",
            date="2024-01-10", revision=self.planning.task(ready["id"])["revision"],
        )
        self.planning.add_task(pid, done["id"])
        self.planning.add_task(pid, open_task["id"])
        okr = KeyResults(self.root)
        goal = okr.create_objective("Поставка", plan_id=pid, direction=it)
        result = okr.create("Контроль", objective_id=goal["id"], unit="%", task_ids=[done["id"], ready["id"]])
        okr.create("Повторная связь", objective_id=goal["id"], unit="%", task_ids=[done["id"]])
        set_scope(self.root, pid, "task", ready["id"], "Перенос", self.planning.view(pid)["revision"])

        data = self.read("summary", limit=1, offset=1)
        self.assertEqual(data, plan_summary(self.root))
        self.assertEqual(data["id"], pid)
        self.assertEqual((data["completed"], data["withoutCompleted"], data["readyWithoutCompleted"]), (1, 2, 1))
        self.assertEqual((data["excluded"], data["missing"], data["duplicates"]), (1, 0, 0))
        self.assertEqual((data["uniqueTasks"], data["totalMatching"]), (3, 3))
        self.assertEqual(data["byKind"], {"task": {"total": 2, "completed": 1},
                                         "milestone": {"total": 1, "completed": 0}})
        self.assertEqual(data["excludedCompleted"], 0)
        self.assertNotIn("excludedWork", data)
        scope = self.read("summary", include_exclusions=True, result_id=result["id"])
        detail, = scope["excludedWork"]["items"]
        self.assertEqual((detail["id"], detail["exclusion"]["kind"]), (ready["id"], "task"))
        self.assertEqual(scope["uniqueTasks"], 2)
        self.assertEqual((data["taskStatuses"], data["withoutStatus"]), ({"Ждём": 1}, 2))
        self.assertTrue(data["complete"])
        self.assertFalse(data["historical"])
        excerpt = self.server.call_tool("read_lines", {"path": data["path"], "start": data["line"], "end": data["line"]})
        self.assertIn(self.plan["title"], excerpt["structuredContent"]["text"])
        self.assertEqual(plan_list(self.root, include_counts=True)[0]["taskCount"], 3)

        cases = [
            ({"direction": perfume}, 1), ({"project_id": project["id"]}, 1),
            ({"objective_id": goal["id"]}, 2), ({"result_id": result["id"]}, 2),
            ({"objective_id": goal["id"], "result_id": result["id"], "direction": home}, 1),
            ({"result_id": result["id"], "direction": perfume}, 0),
        ]
        for filters, expected in cases:
            with self.subTest(filters=filters):
                summary = self.read("summary", plan_id=pid, **filters)
                view = self.read("view", plan_id=pid, limit=1, **filters)
                self.assertEqual(summary["filters"], filters)
                self.assertEqual(summary["totalMatching"], expected)
                self.assertEqual(view["itemsTotal"], expected)
                self.assertEqual(summary["revision"], view["revision"])
        raw = self.read("view", plan_id=pid, compact=False)
        for key in ("pageSize", "itemsTotal", "totalMatching"):
            self.assertEqual(raw[key], len(raw["items"]))

    def test_plan_counts_unique_work_while_progress_counts_each_selected_link(self) -> None:
        pid = self.plan["id"]
        service = KeyResults(self.root)
        task = self.planning.create_task("Общая работа", direction=self.directions[1])
        goals = [service.create_objective("Цель", plan_id=pid, direction=d) for d in self.directions]
        results = [service.create("Результат", objective_id=g["id"], task_ids=[task["id"]]) for g in goals[:2]]
        set_scope(self.root, pid, "key_result", results[1]["id"], "Перенос", self.planning.view(pid)["revision"])
        self.assertEqual(self.read("summary")["uniqueTasks"], 1)
        for goal, result in zip(goals, results):
            in_branch = self.read("summary", objective_id=goal["id"], result_id=result["id"])
            self.assertEqual(in_branch["uniqueTasks"], 1)
            self.assertEqual(self.read("summary", objective_id=goals[2]["id"], result_id=result["id"])["uniqueTasks"], 0)
        args = {"action": "progress", "details": "work", "plan_id": pid}
        data = self.server.call_tool("okr_read", args)["structuredContent"]
        self.assertEqual((data["summary"]["links"], data["summary"]["uniqueTasks"]), (2, 1))
        self.assertEqual((data["summary"]["excluded"], data["summary"]["emptyObjectives"]), (1, 1))
        by_result = {item["resultId"]: item for item in data["items"]}
        self.assertFalse(by_result[results[0]["id"]]["excluded"])
        self.assertEqual(by_result[results[1]["id"]]["resultExclusion"]["reason"], "Перенос")
        empty = self.server.call_tool("okr_read", dict(args, objective_id=goals[2]["id"]))["structuredContent"]
        self.assertEqual((empty["summary"]["emptyObjectives"], empty["summary"]["links"]), (1, 0))
        self.assertIsNone(empty["progress"]["value"])
        self.assertFalse(empty["truncated"])

    def test_kind_and_exclusion_overlap_uses_filtered_plan_membership(self) -> None:
        pid = self.plan["id"]
        for index, direction in enumerate(self.directions):
            task = self.planning.create_task(f"Проверка {index}", direction=direction, kind="milestone")
            self.planning.add_task(pid, task["id"])
            self.complete(task["id"])
            set_scope(self.root, pid, "task", task["id"], "Перенос", self.planning.view(pid)["revision"])
            scope = self.read("summary", direction=direction)
            self.assertEqual(scope["byKind"], {"milestone": {"total": 1, "completed": 1}})
            self.assertEqual((scope["excludedCompleted"], scope["completed"]), (1, 1))
        cycle = Cycles(self.root)
        cycle.close(pid, cycle.preview(pid)["revision"])
        frozen = self.read("summary", plan_id=pid)
        self.assertEqual(frozen["byKind"], {"milestone": {"total": 3, "completed": 3}})
        self.assertEqual((frozen["excluded"], frozen["excludedCompleted"]), (3, 3))
        found = set()
        offset = 0
        while True:
            result = self.read("summary", plan_id=pid, include_exclusions=True, offset=offset, max_chars=1400)
            page = result["excludedWork"]
            self.assertEqual((page["total"], result["uniqueTasks"]), (3, 3))
            self.assertEqual(page["offset"], offset)
            for entry in page["items"]:
                self.assertNotIn(entry["id"], found)
                self.assertEqual(entry["exclusion"]["reason"], "Перенос")
                found.add(entry["id"])
            if not page["truncated"]:
                break
            self.assertGreater(page["nextOffset"], offset)
            offset = page["nextOffset"]
        self.assertGreater(offset, 0)
        self.assertEqual(len(found), 3)

    def test_explicit_closed_summary_uses_frozen_membership_and_dates(self) -> None:
        pid = self.plan["id"]
        task = self.planning.create_task("Задача", direction=self.directions[1])
        self.planning.add_task(pid, task["id"])
        set_scope(self.root, pid, "task", task["id"], "Перенос", self.planning.view(pid)["revision"])
        cycle = Cycles(self.root)
        cycle.close(pid, cycle.preview(pid)["revision"])
        self.complete(task["id"])
        historical = self.read("summary", id=pid, direction=self.directions[1])
        self.assertEqual((historical["completed"], historical["withoutCompleted"], historical["excluded"]), (0, 1, 1))
        self.assertEqual(historical["status"], "closed")
        self.assertTrue(historical["historical"])
        self.assertTrue(historical["closedAt"])
        self.assertTrue(self.server.call_tool("plan_read", {"action": "summary"})["isError"])
        second = self.planning.create_plan("Второй цикл")
        self.assertEqual(self.read("summary")["id"], second["id"])
        self.assertEqual(self.read("list", status="closed", include_counts=True)["items"][0]["taskCount"], 1)

    def test_list_ranks_distinct_links_and_separates_missing_rows(self) -> None:
        pid = self.plan["id"]
        self.planning.create_plan("Другой цикл")
        self.assertTrue(self.server.call_tool("plan_read", {"action": "summary"})["isError"])
        gone = self.planning.create_task("Нет карточки")
        self.planning.add_task(pid, gone["id"])
        (self.root / gone["path"]).unlink()
        with patch.object(Planning, "memberships", side_effect=AssertionError("counts must be opt-in")):
            self.assertEqual(self.read("list")["items"], self.planning.plans())
        first = self.read("list", status="active", include_counts=True, limit=1)
        self.assertEqual((first["items"][0]["id"], first["items"][0]["taskCount"]), (pid, 1))
        self.assertEqual(self.read("list", status="active", include_counts=True, offset=first["nextOffset"])["items"][0]["taskCount"], 0)
        self.assertEqual(self.read("list", status="closed", include_counts=True)["items"], [])
        self.assertTrue(self.server.call_tool("plan_read", {"action": "list", "status": "invalid"})["isError"])
        data = self.read("summary", plan_id=pid)
        self.assertEqual((data["uniqueTasks"], data["missing"], data["withoutCompleted"], data["withoutStatus"]), (1, 1, 0, 0))
        self.assertFalse(data["complete"])
        self.assertEqual(data["byKind"], {})
        narrowed = self.read("summary", plan_id=pid, direction=self.directions[0])
        self.assertEqual((narrowed["uniqueTasks"], narrowed["unresolvedMembership"]), (0, 1))
        self.assertFalse(narrowed["complete"])
        unrelated = self.read("summary", plan_id=pid, project_id="other", result_id="unrelated")
        self.assertTrue(unrelated["complete"])
        self.assertNotIn("unresolvedMembership", unrelated)

    def test_repeated_rows_invalid_dates_and_long_status_labels_do_not_inflate_totals(self) -> None:
        board = KeyResults(self.root).board(self.plan["id"])
        rows = [{"id": f"t{i}", "status": f"{i} " + "🌿" * 100} for i in range(300)]
        rows[0]["completed"] = "2024-02-31"
        rows[1]["completed"] = "2024-02-29"
        rows[1]["excludedFromCalculation"] = True
        board["items"] = [*rows, rows[1]]
        with patch.object(KeyResults, "board", return_value=board):
            data = self.read("summary", plan_id=self.plan["id"], max_chars=1000)
        self.assertEqual((data["totalMatching"], data["uniqueTasks"], data["duplicates"]), (301, 300, 1))
        self.assertEqual((data["completed"], data["invalidCompleted"], data["withoutCompleted"]), (1, 1, 299))
        self.assertEqual(len(data["taskStatuses"]) + data["taskStatusesOmitted"], 300)
        self.assertEqual(data["byKind"], {"unknown": {"total": 300, "completed": 1}})
        self.assertEqual((data["excluded"], data["excludedCompleted"]), (1, 1))
        self.assertFalse(data["complete"])
