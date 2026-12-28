from __future__ import annotations

import argparse
from contextlib import redirect_stderr
from io import StringIO
from datetime import date, timedelta
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from second_brain.core import storage
from second_brain.interfaces.cli import okr_progress_cli
from second_brain.projects.api import ProjectGantt
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import Progress, enrich_card, progress_page
from second_brain.planning.api import Cycles, Gantt, set_scope
from second_brain.vault.api import check_vault


class WeightedProgress(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Synthetic")
        self.service = Progress(self.root)
        self.results = self.service.results
        self.planning = self.service.planning
        self.area = storage.read_record(storage.create(self.root, "direction", "Лаборатория"))["id"]
        self.plan = self.planning.create_plan("Квартал")["id"]
        self.goal = self.results.create_objective("Подготовить серию", plan_id=self.plan, direction=self.area)["id"]
        self.parser = argparse.ArgumentParser()
        okr_progress_cli.add_commands(self.parser.add_subparsers(dest="command"))

    def cli(self, *words):
        return okr_progress_cli.run(self.root, self.parser.parse_args(words))

    def create_result(self, tasks, title="Погрешность", goal=None, *, unit=None, target=None):
        return self.results.create(title, objective_id=goal or self.goal, unit=unit, target=target,
                                   task_ids=[t["id"] for t in tasks])

    def task(self, title):
        return self.planning.create_task(title, direction=self.area)

    def weight(self, kr, value, task=None):
        return self.service.set_weight(kr["id"], weight=value, task_id=task["id"] if task else None,
                                       revision=self.results.show(kr["id"])["revision"])

    def reading(self, task, value, *, kind="fact", date="2026-11-23"):
        return self.service.set_readiness(task["id"], value=value, date=date, kind=kind, actor="manual",
                                          reason="Сверка владельца в лаборатории",
                                          revision=self.planning.task(task["id"])["revision"])

    def test_future_readings_stay_in_history_without_overriding_today_or_a_closed_snapshot(self):
        today = date.today()
        past, future = ((today + timedelta(days=n)).isoformat() for n in (-1, 30))
        task = self.task("Испытания")
        kr = self.create_result([task])
        metric_kr = self.create_result([], "Метрика точности", unit="%", target="5")
        self.weight(kr, 1, task)
        self.weight(kr, 1)
        self.weight(metric_kr, 0)
        path = self.root / task["path"]
        note = storage.create(self.root, "note", "Протокол", "Проверено 100%.")
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        self.reading(task, 20, date=past)
        previous = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "будущ"):
            self.reading(task, 100, date=future)
        self.assertEqual(path.read_bytes(), previous)
        with self.assertRaisesRegex(ValueError, "будущ"):
            self.results.measure(metric_kr["id"], value=100, date=future, source=source, revision=metric_kr["revision"])

        # Simulate rows that older installations allowed, including in the primary metric journal.
        with patch("second_brain.okr.okr_core.calendar_date") as clock:
            clock.today.return_value = date.fromisoformat(future)
            self.reading(task, 100, date=future)
            self.results.measure(metric_kr["id"], value=100, date=future, source=source,
                                 revision=self.results.show(metric_kr["id"])["revision"])
        self.assertIsNone(self.results.show(metric_kr["id"])["measurement"])
        self.assertEqual([r["value"] for r in self.results.show(metric_kr["id"])["history"]], ["100"])
        self.assertEqual(self.service.readiness(task["id"])["readiness"]["value"], "20")
        current = self.reading(task, 25, date=today.isoformat())
        self.assertEqual(current["readiness"]["value"], "25")
        self.assertEqual([r["value"] for r in self.service.readiness(task["id"])["items"]], ["100", "25", "20"])
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        board = self.results.board(self.plan)
        self.assertEqual(board["progress"]["value"], "25")
        metric_row = next(r for r in board["objectives"][0]["results"] if r["id"] == metric_kr["id"])
        self.assertIsNone(metric_row["measurement"])
        self.assertIsNone(metric_row["progress"]["value"])
        self.assertEqual(metric_row["progress"]["readinessBasis"], "metricPlanned")

    def test_missing_readiness_source_reaches_check_and_live_board_without_changing_frozen_plan(self):
        task = self.task("Проверить выпуск")
        kr = self.create_result([task])
        self.weight(kr, 1, task)
        self.weight(kr, 1)
        quote = "2026-11-23 готовность 90%."
        note = storage.create(self.root, "note", "Итог", quote, direction=self.area)
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        saved = self.service.set_readiness(task["id"], value=90, date="2026-11-23", kind="fact", actor="ai",
                                           revision=task["revision"], source=source)["readiness"]
        other = self.planning.create_plan("Снимок")
        self.planning.add_task(other["id"], task["id"])
        cycles = Cycles(self.root)
        cycles.close(other["id"], cycles.preview(other["id"])["revision"])
        frozen = self.results.board(other["id"])
        history = (self.root / task["path"]).read_bytes()
        original = note.read_bytes()
        for missing in ("changed", "removed"):
            if missing == "changed":
                note.write_bytes(original.replace(b"90%", b"40%"))
            else:
                note.unlink()
            check = check_vault(self.root)
            issue, = check["issues"]["items"]
            self.assertEqual((issue["code"], issue["path"], issue["line"]),
                             ("readiness.source_unavailable", task["path"], saved["line"]))
            self.assertIn(source["path"], issue["message"])
            board = self.results.board(self.plan)
            self.assertEqual(board["gaps"]["unavailableReadinessTaskIds"], [task["id"]])
            self.assertEqual(board["progress"]["value"], "90")
            self.assertEqual(board["objectives"][0]["results"][0]["progress"]["contributions"][task["id"]], "90")
            self.assertEqual(self.results.board(other["id"]), frozen)
            self.assertEqual((self.root / task["path"]).read_bytes(), history)
            note.write_bytes(original)
            self.assertEqual(check_vault(self.root)["issues"]["total"], 0)
            self.assertNotIn("unavailableReadinessTaskIds", self.results.board(self.plan)["gaps"])

        note.unlink()
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        note.write_bytes(original)
        self.assertEqual(self.results.board(self.plan)["gaps"]["unavailableReadinessTaskIds"], [task["id"]])
        self.assertNotIn("unavailableReadinessTaskIds", self.results.board(other["id"])["gaps"])

    def test_gantt_reads_shared_evidence_once_and_preserves_unknown_zero_and_frozen_estimates(self):
        project = storage.read_record(storage.create(self.root, "project", "Сборка образца", direction=self.area))
        works = [self.planning.create_task(title, project=project["id"]) for title in ("Сбор", "Розлив", "Приёмка")]
        first, second, unknown = works
        kr = self.create_result([first, second])
        self.weight(kr, 1)
        for task in (first, second):
            self.weight(kr, ".5", task)
        for task in works:
            self.planning.add_task(self.plan, task["id"])
        note = storage.create(self.root, "note", "Без замеров", body="2026-11-23. Розлив и сбор готовы на 0%.")
        source = {"path": str(note.relative_to(self.root)), "line": storage.read_record(note)["body_start"]}
        with self.assertRaises(storage.ConflictError):
            self.service.set_readiness(first["id"], value=0, date="2026-11-23", kind="estimate", actor="ai", source=source, revision=first["revision"])
        self.service.set_readiness(first["id"], value=0, date="2026-11-23", kind="estimate", actor="ai", owner_confirmed=True, reason="Ноль", source=source, revision=first["revision"])
        self.service.set_readiness(second["id"], value=0, date="2026-11-23", kind="fact", actor="ai", source=source, revision=second["revision"])
        gantt = Gantt(self.root)
        for read in (lambda: gantt.view(self.plan), lambda: ProjectGantt(self.root).view(project["id"])):
            with patch.object(storage, "read_record", wraps=storage.read_record) as reader:
                rows = {row["id"]: row["readiness"] for row in read()["items"]}
                evidence_reads = [call for call in reader.call_args_list
                                  if call.args == (note,) and call.kwargs.get("include_raw")]
                self.assertEqual(len(evidence_reads), 1)
            self.assertEqual(len(rows), 3)
            self.assertIsNone(rows[unknown["id"]])
            self.assertEqual(rows[first["id"]], gantt.detail(first["id"])["readiness"])
            self.assertEqual((rows[first["id"]]["value"], rows[first["id"]]["kind"]), ("0", "estimate"))
            self.assertEqual(rows[second["id"]]["kind"], "fact")
        cycle = Cycles(self.root)
        cycle.close(self.plan, cycle.preview(self.plan)["revision"])
        self.reading(first, 75, date="2026-11-24")
        self.assertEqual(gantt.detail(first["id"])["readiness"]["kind"], "fact")
        board = gantt.view(self.plan)
        self.assertEqual(next(t for t in board["items"] if t["id"] == first["id"])["readiness"]["value"], "0")
        self.assertTrue(all(t["hasEstimates"] for t in board["tree"] if t["kind"] in ("objective", "result")))

    def test_five_contributions_and_a_shared_task_with_distinct_edge_weights(self):
        tasks = [self.task(f"Серия {i}") for i in range(5)]
        kr = self.create_result(tasks)
        self.weight(kr, 1)
        for task, weight, percent in zip(tasks, (".25", ".15", ".10", ".25", ".25"), (0, 0, 80, 100, 70)):
            self.weight(kr, weight, task)
            self.reading(task, percent, kind="estimate" if percent == 70 else "fact")
        g2 = self.results.create_objective("Согласовать образец", plan_id=self.plan, direction=self.area)
        other = self.create_result(tasks[2:3], "Точность", goal=g2["id"])
        self.weight(other, 1, tasks[2])
        self.weight(other, 1)
        board = self.results.board(self.plan)
        goals = {g["id"]: g for g in board["objectives"]}
        first, = goals[self.goal]["results"]
        self.assertEqual(first["progress"]["value"], "50.5")
        self.assertEqual([first["progress"]["contributions"][t["id"]] for t in tasks], ["0", "0", "8", "25", "17.5"])
        self.assertTrue(first["progress"]["hasEstimates"])
        self.assertEqual(first["progress"]["weightSum"], "1")
        self.assertIsNone(first["measurement"])
        self.assertIsNone(first["target"])
        self.assertEqual(goals[self.goal]["progress"]["value"], "50.5")
        self.assertEqual(goals[g2["id"]]["progress"]["value"], "80")
        self.assertEqual(goals[g2["id"]]["progress"]["contributions"], {other["id"]: "80"})
        self.assertEqual(board["progress"]["value"], "65.25")
        self.assertEqual(len(board["items"]), 5)
        self.assertTrue(all(t["completed"] is None for t in board["items"]))
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        self.reading(tasks[2], 100, date="2026-11-24")
        closed = self.results.board(self.plan)
        self.assertTrue(closed["historical"])
        self.assertEqual(closed["progress"]["value"], "65.25")
        frozen = next(t for t in closed["items"] if t["id"] == tasks[2]["id"])
        self.assertEqual(frozen["readiness"]["value"], "80")
        self.assertEqual(self.service.readiness(tasks[2]["id"])["readiness"]["value"], "100")

    def test_partial_contributions_keep_precision_and_distinguish_zero_from_unknown(self):
        a, b, c, d = [self.task(title) for title in ("Вода", "Спирт", "Смесь", "Эталон")]
        kr = self.create_result([a, b, c, d])
        for task, weight in ((a, ".1"), (b, 0), (c, ".9")):
            self.weight(kr, weight, task)
        self.reading(a, "37.1234567890123456789012")
        self.reading(d, "10")
        expected = {a["id"]: "3.71234567890123456789012", b["id"]: "0", c["id"]: None, d["id"]: None}
        row = self.results.board(self.plan)["objectives"][0]["results"][0]
        self.assertIsNone(row["progress"]["value"])
        self.assertEqual(row["progress"]["contributions"], expected)
        page = self.cli("okr-progress", self.plan, "--result", kr["id"], "--limit", "2")
        self.assertNotIn("contributions", page["progress"])
        self.assertEqual({t["id"]: t["contribution"] for t in page["items"]}, {k: expected[k] for k in (a["id"], b["id"])})
        standalone = self.results.create("Вне квартала", direction=self.area, objective="Тест серии", unit="г",
                                         task_ids=[a["id"], b["id"]])
        self.weight(standalone, ".1", a)
        self.weight(standalone, 0, b)
        card = self.results.show(standalone["id"])
        enrich_card(self.root, card)
        self.assertEqual(card["progress"]["contributions"], {t["id"]: expected[t["id"]] for t in (a, b)})

    def test_selectors_are_exclusive_for_progress_only_even_without_plan_id(self) -> None:
        result = self.create_result([self.task("Прогон")])["id"]
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            self.cli("okr-progress", self.plan, "--objective", self.goal, "--result", result)
        self.assertEqual(self.cli("okr-progress"), self.cli("okr-progress", "--plan-id", self.plan))
        for args in (("",), ("  ",), ("--plan-id", " "), ("--plan", ""), (self.plan, "--plan", "other")):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "ID плана"):
                self.cli("okr-progress", *args)
        with patch.object(self.results, "board", side_effect=AssertionError("unexpected read")):
            for bad in ({"objective_id": self.goal, "result_id": result}, {"result_id": ""},
                        {"details": "bogus"}, {"limit": False}, {"offset": True}, {"limit": 1.5},
                        {"limit": -2}, {"limit": 101}, {"offset": -1}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    progress_page(self.results, self.plan, **bad)
        for language in ("ru", "en"):
            server = SecondBrainMCPServer(self.root, lang=language)
            self.addCleanup(server.close)
            for tool in ("okr_read", "okr_manage"):
                for selector, key in (("objective", self.goal), ("result", result)):
                    args = {"action": "progress", selector + "_id": key}
                    answer = server.call_tool(tool, args)
                    self.assertEqual(answer["structuredContent"], self.cli("okr-progress", self.plan, "--" + selector, key))
                for bad in ({"objective_id": self.goal, "result_id": result},
                            {"objective_id": self.goal, "result_id": "other", "details": "work"},
                            {"id": self.plan, "plan_id": "other"}, {"plan_id": " "}):
                    reply = server.call_tool(tool, {"action": "progress", **bad})
                    self.assertTrue(reply["isError"])
                    if "result_id" in bad:
                        self.assertRegex(reply["content"][0]["text"], "objective_id.*result_id")
                for key in ("criterion_id", "direction", "project_id", "task_id", "task_ids"):
                    bad = {"action": "progress", "plan_id": self.plan, "details": "criteria",
                           key: ["absent"] if key == "task_ids" else "absent"}
                    reply = server.call_tool(tool, bad)
                    self.assertTrue(reply["isError"], bad)
                    self.assertIn(key, reply["content"][0]["text"])
            tasks = server.call_tool("okr_read", {"action": "board", "view": "tasks",
                                                 "objective_id": self.goal, "result_id": result})
            self.assertEqual(tasks["structuredContent"]["total"], 1)

    def test_paged_work_preserves_pairs_totals_and_exact_weights_on_one_board(self) -> None:
        common, excluded, zero, unknown, free = [self.task(label) for label in ("Срез", "Отложить", "Ноль", "Сбор", "Выезд")]
        first = self.create_result([common, excluded, zero])
        second = self.create_result([common, unknown], "Полнота")
        for kr in (first, second):
            self.weight(kr, "0.5")
        self.weight(first, "0.6", common)
        self.weight(first, "0.4", excluded)
        self.weight(first, 0, zero)
        self.weight(second, "0.2", common)
        self.reading(common, 75)
        self.reading(excluded, 100)
        self.planning.add_task(self.plan, free["id"])
        set_scope(self.root, self.plan, "task", excluded["id"], "Перенос", self.planning.view(self.plan)["revision"])
        with patch.object(self.results, "board", wraps=self.results.board) as read:
            page = progress_page(self.results, self.plan, details="work", limit=20)
            read.assert_called_once_with(self.plan)
        self.assertEqual(page, self.cli("okr-progress", self.plan, "--details", "work"))
        counts = page["summary"]
        self.assertEqual((counts["planTasks"], counts["uniqueTasks"], counts["links"], counts["unlinkedTasks"]),
                         (5, 4, 5, 1))
        self.assertEqual((counts["missingWeights"], counts["zeroWeights"], counts["excluded"], counts["missingValues"]),
                         (1, 1, 1, 2))
        pairs = {(r["resultId"], r["taskId"]): r for r in page["items"]}
        a = pairs[first["id"], common["id"]]
        b = pairs[second["id"], common["id"]]
        self.assertEqual((a["weight"], a["effectiveWeight"], a["contribution"], a["resultReadiness"]),
                         ("0.6", "1", "75", "75"))
        self.assertEqual((a["resultEffectiveWeight"], a["resultContribution"]), ("0.5", "37.5"))
        self.assertEqual((b["weight"], b["contribution"], b["resultReadiness"]), ("0.2", "15", None))
        self.assertEqual(pairs[first["id"], zero["id"]]["contribution"], "0")
        self.assertEqual(pairs[first["id"], excluded["id"]]["exclusion"]["reason"], "Перенос")
        self.assertIsNone(pairs[second["id"], unknown["id"]]["weight"])
        self.assertIsNone(page["progress"]["value"])
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        args = {"action": "progress", "details": "work", "plan_id": self.plan}
        for compact in (True, False):
            self.assertEqual(server.call_tool("okr_read", dict(args, compact=compact))["structuredContent"], page)
            collected = []
            while True:
                reply = server.call_tool("okr_read", dict(args, compact=compact, max_chars=1940, offset=len(collected)))
                self.assertFalse(reply["isError"], reply)
                self.assertLessEqual(len(reply["content"][0]["text"].encode()), 1940)
                data = reply["structuredContent"]
                self.assertEqual((data["summary"], data["total"]), (counts, 5))
                self.assertGreater(data["pageSize"], 0)
                collected.extend(data["items"])
                if not data["truncated"]:
                    break
                self.assertTrue(data["budgetTruncated"])
                self.assertEqual(data["nextOffset"], len(collected))
            self.assertEqual(collected, page["items"])
        empty = server.call_tool("okr_read", dict(args, offset=50))["structuredContent"]
        self.assertEqual((empty["items"], empty["total"], empty["summary"]), ([], 5, counts))
        self.assertNotIn("nextOffset", empty)
        (self.root / common["path"]).unlink()
        missing = progress_page(self.results, self.plan, details="work")
        self.assertEqual(missing["summary"]["unresolved"], 2)
        self.assertEqual({row["taskId"] for row in missing["items"] if row.get("unresolved")}, {common["id"]})

    def test_calculation_pages_retain_rollups_shared_links_exclusions_and_gaps(self) -> None:
        shared, zero, later, free = [self.task(t) for t in ("Общая", "Резерв", "Выезд", "Проба")]
        first = self.create_result([shared, zero, later])
        second = self.create_result([shared])
        self.planning.add_task(self.plan, free["id"])
        self.reading(shared, 80)
        for result, weight in ((first, "0.75"), (second, "0.25")):
            self.weight(result, weight)
        self.weight(first, "0.8", shared)
        self.weight(first, 0, zero)
        self.weight(first, "0.2", later)
        self.weight(second, 1, shared)
        set_scope(self.root, self.plan, "task", later["id"], "Перенос", self.planning.view(self.plan)["revision"])
        with patch.object(self.results, "board", wraps=self.results.board) as read:
            page = progress_page(self.results, match="квартал", details="calculation", limit=20)
            read.assert_called_once_with(self.plan)
        self.assertEqual(self.cli("okr-progress", "--match", "Квартал", "--details", "calculation"), page)
        self.assertEqual((page["planTitle"], page["progress"]["value"], page["total"]), ("Квартал", "80", 8))
        counts = page["summary"]
        self.assertEqual((counts["planTasks"], counts["uniqueTasks"], counts["links"], counts["criteria"]), (4, 3, 4, 0))
        goal, = [r for r in page["items"] if r["rowType"] == "objective"]
        self.assertEqual((goal["objectiveId"], goal["effectiveWeight"], goal["contribution"]), (self.goal, "1", "80"))
        results = {r["resultId"]: r for r in page["items"] if r["rowType"] == "result"}
        self.assertEqual((results[first["id"]]["progress"]["weightSum"], results[first["id"]]["contribution"]),
                         ("0.8", "60"))
        self.assertEqual(results[second["id"]]["contribution"], "20")
        pairs = {(r["resultId"], r["taskId"]): r for r in page["items"] if r["rowType"] == "work"}
        self.assertEqual((pairs[first["id"], shared["id"]]["effectiveWeight"],
                          pairs[second["id"], shared["id"]]["contribution"]), ("1", "80"))
        self.assertEqual(pairs[first["id"], zero["id"]]["contribution"], "0")
        self.assertEqual(pairs[first["id"], later["id"]]["exclusion"]["reason"], "Перенос")
        self.assertEqual([r["taskId"] for r in page["items"] if r["rowType"] == "unlinked"], [free["id"]])
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        args = {"action": "progress", "details": "calculation", "match": "Квартал", "max_chars": 1800}
        collected = []
        while True:
            reply = server.call_tool("okr_read", args)
            self.assertFalse(reply["isError"], reply)
            self.assertLessEqual(len(reply["content"][0]["text"].encode()), 1800)
            data = reply["structuredContent"]
            self.assertEqual((data["summary"], data["total"]), (counts, 8))
            collected.extend(data["items"])
            if not data["truncated"]:
                break
            self.assertTrue(data["budgetTruncated"])
            self.assertEqual(data["nextOffset"], len(collected))
            args.pop("match", None)
            args.update(plan_id=data["planId"], offset=data["nextOffset"])
        self.assertEqual(collected, page["items"])
        filtered = progress_page(self.results, self.plan, details="calculation", result_id=second["id"])
        self.assertEqual([r["rowType"] for r in filtered["items"]], ["result", "work"])
        self.assertEqual(filtered["summary"]["links"], 1)

    def test_calculation_title_must_be_unique_across_active_and_closed_plans(self) -> None:
        self.planning.create_plan("Квартал 2")
        active_plans = self.results.planning.plans()
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        with patch.object(self.results.planning, "plans", return_value=active_plans):
            with self.assertRaises(storage.ConflictError):
                progress_page(self.results, match="Квартал", details="calculation")
        for flag in ((self.plan,), ("--plan-id", self.plan)):
            with self.assertRaisesRegex(ValueError, "plan_id"):
                self.cli("okr-progress", *flag, "--match", "Квартал", "--details", "calculation")
        args = {"action": "progress", "details": "calculation", "match": "Квартал"}
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        for tool in ("okr_read", "okr_manage"):
            result = server.call_tool(tool, args)["structuredContent"]
            self.assertTrue(result["historical"])
            self.assertEqual((result["planId"], result["summary"]["emptyObjectives"]), (self.plan, 1))
            self.assertTrue(server.call_tool(tool, {"action": "board", "match": "Квартал"})["isError"])
            self.assertFalse(server.call_tool(tool, {"action": "list", "match": "Квартал"})["isError"])
            for bad in ({"plan_id": self.plan}, {"id": self.plan}, {"match": " "}, {"match": "Квар"},
                        {"details": "work"}, {"objective_id": self.goal, "result_id": "absent"}):
                self.assertTrue(server.call_tool(tool, {**args, **bad})["isError"], bad)
        self.planning.create_plan("Квартал")
        self.assertTrue(server.call_tool("okr_read", args)["isError"])
        with self.assertRaisesRegex(ValueError, "plan_id"):
            self.cli("okr-progress", "--match", "Квартал", "--details", "calculation")


if __name__ == "__main__":
    unittest.main()
