"""Plan-specific metric links, observations and sealed history across interfaces."""

from __future__ import annotations

import argparse
from pathlib import Path
import tempfile
import unittest

from second_brain.core import state_store, storage
from second_brain.interfaces.cli import plan_tree
from second_brain.interfaces.web.planning_web import planning_request
from second_brain.okr.api import KeyResults, metric_task_ids
from second_brain.planning.api import Cycles, Gantt, Planning, set_metric, set_scope


class GanttMetrics(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Synthetic")
        self.work = Planning(self.root)
        self.okr = KeyResults(self.root)
        self.chart = Gantt(self.root)
        self.plan = self.work.create_plan("План квартала")["id"]
        self.area = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.goal = self.okr.create_objective("Выпуск", plan_id=self.plan, direction=self.area)["id"]
        self.task = self.work.create_task_in_plan(self.plan, "Испытания", direction=self.area)
        self.kr = self.okr.create("Испытания", objective_id=self.goal, task_ids=[self.task["id"]],
                                  unit="циклов", target=10)
        self.kr = self.okr.add_criterion(self.kr["id"], title="Успешные циклы", kind="numeric",
                                         primary=True, operator=">=", revision=self.kr["revision"], request_id="cycles")
        self.kr = self.okr.add_criterion(self.kr["id"], title="Подписан акт", kind="boolean",
                                         revision=self.kr["revision"], request_id="sign")
        self.cid = self.kr["criteria"][0]["id"]
        self.events = [self.work.create_task_in_plan(self.plan, title, direction=self.area, kind="milestone",
                                                     due=f"2025-{n:02}-20")
                       for n, title in enumerate(("Три", "Семь", "Десять", "Встреча"), 1)]
        self.points = [{"taskId": task["id"], "target": value}
                       for task, value in zip(self.events, ("3", "7", None))]
        self.revision = self.chart.view(self.plan)["revision"]

    def assign(self, **kw: object) -> dict:
        data = {"owner": "result", "revision": self.revision, "points": self.points, **kw}
        return set_metric(self.root, self.plan, self.kr["id"], self.cid, **data)

    def cli(self, *args: str) -> dict:
        parser = argparse.ArgumentParser()
        plan_tree.add_commands(parser.add_subparsers(dest="command"))
        return plan_tree.run(self.root, parser.parse_args(args))

    def test_move_milestone_removes_just_its_point_and_preserves_metric_settings(self) -> None:
        original = self.assign(owner="objective", short_label="Циклы")
        target = self.work.create_plan("Следующий квартал")
        key = self.events[1]["id"]
        before = self.work.task(key)
        args = {"id": self.plan, "taskId": key, "revision": original["revision"], "present": False,
                "targetPlanId": target["id"], "targetRevision": target["revision"]}
        route = "/api/plan/membership"
        preview = planning_request(self.root, route, args, post=True)
        self.assertEqual(preview["metricPoints"], [{"resultId": self.kr["id"], "criterionId": "primary", "target": "7"}])
        self.assertIn(key, metric_task_ids(self.root, self.plan))
        planning_request(self.root, route, {**args, "token": preview["token"]}, post=True)
        self.assertEqual(metric_task_ids(self.root, self.plan), {self.events[i]["id"] for i in (0, 2)})
        self.assertEqual(metric_task_ids(self.root, target["id"]), set())
        binding, = self.okr.board(self.plan, metric_history=True)["metricBindings"]
        self.assertEqual((binding["shortLabel"], binding["owner"]), ("Циклы", "objective"))
        self.assertEqual(self.work.task(key), before)
        self.assertEqual([r["id"] for r in self.chart.view(target["id"])["items"]], [key])
        self.assertNotIn(key, [r["id"] for r in self.chart.view(self.plan)["items"]])

    def test_calendar_links_use_one_criterion_without_altering_work_or_weights(self) -> None:
        initial = self.chart.view(self.plan)
        self.assertEqual(len(initial["metrics"]), 2)
        self.assertEqual(initial["metrics"][0]["points"], [])
        self.assertIsNone(initial["metrics"][0]["measurement"])
        before = {p["id"]: (self.root / p["path"]).read_bytes() for p in self.events}
        data = self.cli("gantt-metric", self.plan, self.kr["id"], self.cid, "--owner", "objective",
                        "--point", self.events[2]["id"] + "=target", "--point", self.events[0]["id"] + "=3",
                        "--point", self.events[1]["id"] + "=7", "--revision", self.revision)
        self.assertNotEqual(data["revision"], self.revision)
        web = planning_request(self.root, "/api/plan", {"id": self.plan}, post=False)
        self.assertEqual(web["revision"], data["revision"])
        self.assertEqual(web["progress"], initial["progress"])
        metric, second = web["metrics"]
        self.assertEqual([p["target"] for p in metric["points"]], ["3", "7", "10"])
        self.assertEqual(metric["ownerKey"], "objective/" + self.goal)
        self.assertEqual(second["ownerKey"], "result/" + self.kr["id"])
        self.assertEqual(second["kind"], "boolean")
        self.assertEqual(metric_task_ids(self.root, self.plan), {p["id"] for p in self.events[:3]})
        self.assertEqual(before, {p["id"]: (self.root / p["path"]).read_bytes() for p in self.events})
        self.assertEqual(len(web["items"]), 5)
        page = self.cli("gantt-metrics", self.plan, "--result", self.kr["id"], "--limit", "1")
        self.assertEqual(page["items"][0]["id"], self.cid)
        self.assertNotIn("history", page["items"][0])
        payload = {"id": self.plan, "resultId": self.kr["id"], "criterionId": self.cid, "owner": "result",
                   "revision": page["revision"], "points": []}
        cleared = planning_request(self.root, "/api/plan/metric", payload, post=True)
        self.assertTrue(cleared["changed"])
        self.assertEqual(metric_task_ids(self.root, self.plan), set())
        self.assertFalse(planning_request(self.root, "/api/plan/metric", payload, post=True)["changed"])
        with self.assertRaises(ValueError):
            planning_request(self.root, "/api/plan/metric", {**payload, "name": "invalid"}, post=True)

    def test_validation_duplicate_ownership_missing_stale_no_partial_writes(self) -> None:
        invalid = [[self.points[0], self.points[0]], [{"taskId": self.task["id"], "target": "1"}],
                   [{"taskId": "missing", "target": "1"}], [{"taskId": self.events[0]["id"], "target": "1e9"}]]
        for points in invalid:
            with self.assertRaises(ValueError):
                self.assign(points=points)
        self.assertEqual(self.chart.view(self.plan)["revision"], self.revision)
        saved = self.assign()
        self.assertFalse(self.assign()["changed"])
        with self.assertRaises(storage.ConflictError):
            self.assign(owner="objective")
        with self.assertRaisesRegex(ValueError, "уже связана"):
            set_metric(self.root, self.plan, self.kr["id"], self.kr["criteria"][1]["id"],
                       owner="result", revision=saved["revision"], points=[self.points[-1]])
        with self.assertRaisesRegex(ValueError, "да/нет"):
            set_metric(self.root, self.plan, self.kr["id"], self.kr["criteria"][1]["id"], owner="result",
                       revision=saved["revision"], points=[{"taskId": self.events[-1]["id"], "target": "1"}])
        self.assertEqual(self.chart.view(self.plan)["revision"], saved["revision"])
        state_store.write_domain(self.root, "plan", self.plan, "metricBindings", [{"wrong": "broken"}])
        with self.assertRaises(storage.ConflictError):
            self.chart.view(self.plan)

    def test_short_label_is_plan_local_optional_and_does_not_change_the_criterion(self) -> None:
        before = self.okr.show(self.kr["id"])
        payload = {"id": self.plan, "resultId": self.kr["id"], "criterionId": self.cid, "owner": "result",
                   "revision": self.revision, "points": [], "shortLabel": "Полные циклы"}
        for invalid in ("Перенос\nстроки", "x" * 81, 3):
            with self.assertRaises(ValueError):
                planning_request(self.root, "/api/plan/metric", {**payload, "shortLabel": invalid}, post=True)
        saved = planning_request(self.root, "/api/plan/metric", payload, post=True)
        self.assertEqual(saved["shortLabel"], "Полные циклы")
        metric, other = self.cli("gantt-metrics", self.plan)["items"]
        self.assertNotIn("shortLabel", other)
        self.assertEqual((metric["title"], metric["shortLabel"]), ("Успешные циклы", "Полные циклы"))
        placed = self.assign(revision=saved["revision"], owner="objective")
        self.assertEqual(placed["shortLabel"], "Полные циклы")
        updated = self.cli("gantt-metric", self.plan, self.kr["id"], self.cid, "--owner", "result",
                           "--short-label", "Проверки", "--clear", "--revision", placed["revision"])
        self.assertEqual(updated["shortLabel"], "Проверки")
        self.assign(points=[], short_label="", revision=updated["revision"])
        self.assertNotIn("shortLabel", self.chart.view(self.plan)["metrics"][0])
        self.assertEqual(before, self.okr.show(self.kr["id"]))

    def test_measurements_share_history_and_a_frozen_plan_reads_its_snapshot(self) -> None:
        saved = self.assign(owner="objective")
        for value, date in ((6, "2025-02-15"), (0, "2025-01-19")):
            note = storage.create(self.root, "note", "Сверка " + date, f"{date} проверено {value} циклов.")
            self.kr = self.okr.observe_criterion(
                self.kr["id"], self.cid, value=value, date=date, revision=self.kr["revision"],
                source={"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]},
            )
        set_scope(self.root, self.plan, "task", self.events[0]["id"], "Не участвует", saved["revision"])
        before, _ = self.chart.view(self.plan)["metrics"]
        self.assertTrue(before["points"][0]["excluded"])
        self.assertEqual([r["value"] for r in before["history"]], ["0", "6"])
        self.assertEqual(before["measurement"]["value"], "6")
        self.assertTrue(before["measurement"]["source"]["href"].startswith("/source/"))
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        with state_store.read_snapshot():
            compact = self.okr.board(self.plan)
            self.assertNotIn("history", compact["objectives"][0]["results"][0]["criteria"][0])
            self.assertNotIn("metrics", self.chart.view(self.plan, include_metrics=False))
            self.assertEqual(self.chart.view(self.plan)["metrics"][0], before)
        with self.assertRaises(storage.ConflictError):
            self.assign()
        # Live state and evidence can change after the snapshot is signed.
        state_store.write_domain(self.root, "plan", self.plan, "metricBindings", [])
        note.unlink()
        self.assertEqual(self.chart.view(self.plan)["metrics"][0], before)

    def test_legacy_measurement_becomes_a_single_primary_metric(self) -> None:
        legacy = self.okr.create("Отдельный результат", objective_id=self.goal, unit="шт.", target=12)
        set_metric(self.root, self.plan, legacy["id"], "primary", owner="objective", points=[self.points[-1]],
                   revision=self.chart.view(self.plan)["revision"])
        self.okr.add_criterion(legacy["id"], title="Размер партии", kind="numeric", operator=">=", primary=True,
                               revision=legacy["revision"], request_id="size")
        row, = [m for m in self.chart.view(self.plan)["metrics"] if m["resultId"] == legacy["id"]]
        self.assertEqual(row["title"], "Размер партии")
        self.assertEqual(row["points"][0]["target"], "12")
        self.assertEqual(row["ownerKey"], "objective/" + self.goal)

    def test_equal_display_names_in_three_directions_remain_independent(self) -> None:
        self.assign()
        expected = {self.kr["id"]: self.events[0]["id"]}
        for area, name in (("Личное", "Семейные поездки"), ("Парфюмерия", "Сравнение проб")):
            direction = storage.read_record(storage.create(self.root, "direction", area))["id"]
            goal = self.okr.create_objective(name, plan_id=self.plan, direction=direction)
            kr = self.okr.create(name, objective_id=goal["id"], unit="раз", target=3)
            kr = self.okr.add_criterion(kr["id"], title="Успешные циклы", kind="numeric", primary=True,
                                         operator=">=", revision=kr["revision"], request_id="cycles")
            point = self.work.create_task_in_plan(self.plan, name, direction=direction, kind="milestone")
            set_metric(self.root, self.plan, kr["id"], kr["criteria"][0]["id"], owner="result",
                       points=[{"taskId": point["id"], "target": None}],
                       revision=self.chart.view(self.plan)["revision"])
            expected[kr["id"]] = point["id"]
        rows = [r for r in self.chart.view(self.plan)["metrics"] if r["title"] == "Успешные циклы"]
        self.assertEqual({r["resultId"]: r["points"][0]["taskId"] for r in rows}, expected)
