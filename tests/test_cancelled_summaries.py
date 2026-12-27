"""Cancelled tasks retain their history without becoming open work again."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults
from second_brain.planning.api import OffplanGantt, Planning
from second_brain.projects import api as projects
from second_brain.vault.api import overview_attention


class CancelledSummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.work = Planning(self.root)
        self.dirs = [storage.read_record(storage.create(self.root, "direction", title))["id"]
                     for title in ("ИТ-проекты", "Личное", "Парфюмерия")]

    def cancel(self, tid: str) -> None:
        projects.resolve_item(self.root, kind="task", item_id=tid, resolution="cancelled", reason="Отменено")

    def test_exact_terminal_labels_match_the_chart_but_do_not_create_completion_dates(self) -> None:
        day = (date.today() - timedelta(days=1)).isoformat()
        statuses = ("✅ завершён", "Закрыта", "Отменена", "Canceled", "Готово", "не завершено", "Готово к проверке")
        for i, status in enumerate(statuses):
            task = self.work.create_task(str(i), direction=self.dirs[i % 3], due=day)
            path, _, record, header = self.work.find("task", task["id"])
            path.write_bytes(storage.patch_header(header, record, {"status": status}) + record["body"].encode())
        self.assertEqual(overview_attention(self.root)["overdueCount"], 3)
        chart = OffplanGantt(self.root)
        active = chart.view(include_standalone=True)
        self.assertCountEqual([row["status"] for row in active["items"]],
                              ("✅ завершён", "не завершено", "Готово к проверке"))
        all_rows = chart.view(include_standalone=True, include_completed=True)["items"]
        self.assertEqual(len(all_rows), len(statuses))
        self.assertTrue(all(row["completed"] is None for row in all_rows))

    def test_deadlines_and_direction_briefs_reflect_cancellation(self) -> None:
        for i, direction in enumerate(self.dirs):
            due = (date.today() + timedelta(days=(-2, 1, 3)[i])).isoformat()
            task = self.work.create_task("Альфа", direction=direction, due=due)
            self.cancel(task["id"])
            left = self.work.create_task("Бета", direction=direction, due=due)
            row = projects.direction_overview(self.root, direction=direction)["items"][0]
            self.assertEqual(row["taskCount"], 2)
            self.assertEqual(row["briefs"][0]["record"]["id"], left["id"])
            cancelled = row["briefs"][1]
            self.assertEqual(cancelled["kind"], "resolution")
            self.assertIn("отмен", cancelled["text"].lower())
            lines = (self.root / task["path"]).read_text(encoding="utf-8").splitlines()
            self.assertIn("cancelled", lines[cancelled["source"]["line"] - 1])
        summary = overview_attention(self.root)
        self.assertEqual((summary["overdueCount"], summary["soonCount"]), (1, 2))
        self.assertEqual([row["title"] for row in summary["upcoming"]], ["Бета"] * 3)

    def test_cancelled_work_cannot_seed_a_project_or_be_offered_to_an_okr(self) -> None:
        direction = self.dirs[-1]
        left, right = [self.work.create_task(title, direction=direction) for title in
                       ("Подобрать флаконы для кедровой серии", "Провести мацерацию кедровой серии")]
        plan = self.work.create_plan("План испытаний")
        service = KeyResults(self.root)
        goal = service.create_objective("Запустить коллекцию", plan_id=plan["id"], direction=direction)
        service.create("Мацерация кедровой серии", objective_id=goal["id"], target=10, unit="дней")
        before = projects.work_suggestions(self.root)
        self.assertIn(left["id"], before["projectCandidates"][0]["taskIds"])
        self.assertIn(right["id"], [row.get("taskId") for row in before["okrCandidates"]])
        self.cancel(right["id"])
        after = projects.work_suggestions(self.root)
        self.assertFalse(after["projectCandidates"])
        self.assertNotIn(right["id"], [row.get("taskId") for row in after["okrCandidates"]])

    def test_review_only_lists_completed_or_open_tasks(self) -> None:
        server = SecondBrainMCPServer(self.root)
        person = server.call_tool("people_manage", {
            "action": "create", "kind": "person", "name": "Марина Берёзова",
        })["structuredContent"]
        task = self.work.create_task("Марина Берёзова — смета", direction=self.dirs[1])
        self.assertEqual(projects.person_review_packet(self.root, person["id"])["summary"]["tasksTotal"], 1)
        self.cancel(task["id"])
        review = projects.person_review_packet(self.root, person["id"])
        self.assertEqual(review["summary"]["tasksTotal"], 0)
        self.assertEqual(review["coverage"]["undatedTasks"], 0)
