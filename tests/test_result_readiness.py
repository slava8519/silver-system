"""Use the same delivery, metric and work scores across OKR, Gantt and the monthly report."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.okr.api import KeyResults, Progress, progress_page
from second_brain.planning.api import Cycles, Gantt, GanttReport, Planning, set_metric, set_outcome, set_scope


class ResultReadiness(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Synthetic")
        self.work = Planning(self.root)
        self.okr = KeyResults(self.root)
        self.progress = Progress(self.root)
        self.chart = Gantt(self.root)
        self.plan = self.work.create_plan("План")["id"]
        self.area = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.goal = self.okr.create_objective("Выпуск", plan_id=self.plan, direction=self.area)["id"]

    def result(self, name, weight, readiness, kind="estimate", *, unit="%", target=100):
        task = self.work.create_task_in_plan(self.plan, name, direction=self.area)
        result = self.okr.create(name, objective_id=self.goal, task_ids=[task["id"]], unit=unit, target=target)
        edge = self.progress.set_weight(result["id"], task_id=task["id"], weight=1, revision=result["revision"])
        self.progress.set_weight(result["id"], weight=weight, revision=edge["revision"])
        self.progress.set_readiness(task["id"], kind=kind, value=readiness, actor="manual", date="2024-01-21",
                                    reason="Сверка", revision=task["revision"])
        return result["id"]

    def criterion(self, key, title, value=None, *, primary=False):
        kr = self.okr.add_criterion(key, title=title, kind="numeric", operator=">=", primary=primary,
                                    unit="%", target=100, request_id=title, revision=self.okr.show(key)["revision"])
        cid = next(c["id"] for c in kr["criteria"] if c["title"] == title)
        if value is not None:
            path = storage.create(self.root, "note", title, f"Измерено {value}%.")
            source = {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"]}
            self.okr.observe_criterion(key, cid, value=value, source=source, date="2024-01-22", revision=kr["revision"])
        return cid

    def choose(self, key, mode="deadline", **values):
        owner = ("objective/" if key == self.goal else "result/") + key
        set_outcome(self.root, self.plan, owner, mode=mode, revision=self.work.view(self.plan)["revision"], **values)

    def test_delivery_metrics_incomplete_and_local_contributions(self):
        first = self.result("Число", "0.45", 94, "fact")
        second = self.result("Покрытие", "0.3", "52.5")
        third = self.result("Передача", "0.25", 90, unit=None, target=None)
        self.choose(first)
        self.choose(second)
        self.assertEqual(self.chart.view(self.plan)["progress"]["value"], "80.55")
        self.criterion(first, "Запас", 100, primary=True)
        self.criterion(first, "Проверки", 90)
        second_primary = self.criterion(second, "Профиль", primary=True)
        self.criterion(second, "Объём", 0)
        self.choose(self.goal)
        self.choose(first, "metric")
        self.choose(second, "metric")
        self.choose(third, confirmed_on_time=True, reason="Принято")
        planned = self.chart.view(self.plan)
        planned_rows = {r["id"]: r for r in planned["tree"] if r["kind"] in ("result", "objective")}
        self.assertIsNone(planned["progress"]["value"])
        self.assertEqual((planned_rows[second]["readiness"], planned_rows[second]["readinessBasis"],
                          planned_rows[second]["hasEstimates"], planned_rows[second]["childValue"]),
                         (None, "metricPlanned", False, "52.5"))
        obs_note = storage.create(self.root, "note", "Профиль-замер", "Измерено 100%.")
        self.okr.observe_criterion(
            second, second_primary, value=100, date="2024-01-22",
            source={"path": obs_note.relative_to(self.root).as_posix(), "line": storage.read_record(obs_note)["body_start"]},
            revision=self.okr.show(second)["revision"],
        )
        table = self.chart.view(self.plan)
        rows = {r["id"]: r for r in table["tree"] if r["kind"] in ("result", "objective")}
        self.assertEqual(table["progress"]["value"], "82.75")
        self.assertFalse(table["progress"]["hasEstimates"])
        self.assertEqual((rows[first]["readiness"], rows[first]["childValue"]), ("95", "94"))
        self.assertEqual((rows[second]["readiness"], rows[second]["readinessBasis"]), ("50", "metric"))
        self.assertEqual((rows[third]["readiness"], rows[third]["childValue"]), ("100", "90"))
        self.assertFalse(rows[third]["hasEstimates"])
        self.assertTrue(rows[third]["childHasEstimates"])
        self.assertFalse(rows[third]["awaitingAcceptance"])
        report, = GanttReport(self.root).view(self.plan)["objectives"]
        for entry in [report, *report["results"]]:
            for key in ("readiness", "hasEstimates", "readinessBasis", "awaitingAcceptance"):
                self.assertEqual(entry[key], rows[entry["id"]][key])
        page = progress_page(self.okr, self.plan, details="calculation", limit=30)
        scores = {r["resultId"]: r["contribution"] for r in page["items"] if r["rowType"] == "result"}
        self.assertEqual(scores, {first: "42.75", second: "15", third: "25"})
        work, = progress_page(self.okr, self.plan, result_id=third, details="work")["items"]
        self.assertEqual((work["workReadiness"], work["resultReadiness"], work["contribution"]), ("90", "100", "90"))
        self.choose(third)
        self.assertEqual(self.chart.view(self.plan)["progress"]["value"], "80.25")

    def test_goal_measurement_replaces_rollup_only_at_its_level_and_freezes(self):
        key = self.result("Платформа", 1, 25, "fact")
        cid = self.criterion(key, "Скорость", 70, primary=True)
        self.criterion(key, "Качество", 30)
        self.choose(key, "metric")
        self.choose(self.goal, "metric")
        before = self.chart.view(self.plan)
        self.assertEqual(before["progress"]["value"], "50")
        self.assertFalse(before["progress"]["hasEstimates"])
        self.assertEqual(before["tree"][1]["childValue"], "25")
        set_metric(self.root, self.plan, key, cid, owner="objective", points=[], revision=before["revision"])

        def verify():
            for history in (False, True):
                chart = self.chart.view(self.plan, include_metrics=history)
                self.assertEqual(chart["progress"]["value"], "50")
                self.assertFalse(chart["progress"]["hasEstimates"])
                self.assertEqual(chart["tree"][1]["childValue"], "25")
            row, = progress_page(self.okr, self.plan, objective_id=self.goal)["items"]
            self.assertEqual((row["value"], row["childValue"], row["effectiveWeight"]), ("50", "25", "1"))
            rep_obj = GanttReport(self.root).view(self.plan)["objectives"][0]
            self.assertEqual(rep_obj["readiness"], "50")
            self.assertEqual(len(rep_obj["metrics"]), 1)
            self.assertEqual((rep_obj["metrics"][0]["id"], rep_obj["metrics"][0]["weight"],
                              rep_obj["metrics"][0]["measurement"]["value"]), (cid, "0", "70"))
        verify()
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        verify()

    def test_late_delivery_acceptance_pending_and_exclusions(self):
        key = self.result("Первая", "0.4", 100, "fact")
        other = self.result("Вторая", "0.6", 20)
        self.choose(key, due="2024-02-01")
        self.choose(other, "metric")
        self.choose(self.goal)
        self.assertTrue(progress_page(self.okr, self.plan, result_id=key)["progress"]["awaitingAcceptance"])
        self.choose(key, due="2024-02-01", completed="2024-02-10")
        self.assertFalse(progress_page(self.okr, self.plan, result_id=key)["progress"]["awaitingAcceptance"])
        pre_excl = self.chart.view(self.plan)
        self.assertIsNone(pre_excl["progress"]["value"])
        other_row = next(r for r in pre_excl["tree"] if r["id"] == other)
        self.assertEqual((other_row["readiness"], other_row["readinessBasis"], other_row["childValue"]),
                         (None, "metricPlanned", "20"))
        set_scope(self.root, self.plan, "key_result", other, "Позже", self.work.view(self.plan)["revision"])
        self.assertTrue(self.chart.view(self.plan)["tree"][0]["awaitingAcceptance"])
        self.choose(self.goal, confirmed_on_time=True, reason="Есть акт")
        self.assertFalse(self.chart.view(self.plan)["tree"][0]["awaitingAcceptance"])
        self.assertEqual(self.chart.view(self.plan)["progress"]["value"], "100")

    def test_goal_confirmation_can_stand_without_an_estimate_or_children(self):
        self.choose(self.goal, completed="2024-02-03")
        goal = self.chart.view(self.plan)["tree"][0]
        self.assertEqual(goal["readiness"], "100")
        self.assertIsNone(goal["childValue"])
        self.choose(self.goal)
        self.assertIsNone(self.chart.view(self.plan)["progress"]["value"])

    def test_scoped_shares_do_not_depend_on_another_rows_unweighted_criteria(self):
        key = self.result("Оценка", 1, 22)
        first = self.criterion(key, "Покрытие", 90, primary=True)
        second = self.criterion(key, "Скорость", 10)
        self.okr.set_criterion_weight(key, first, weight="0.5", revision=self.okr.show(key)["revision"])
        self.choose(key, "metric")
        self.choose(self.goal, "metric")
        pre_move = self.chart.view(self.plan)
        self.assertIsNone(pre_move["progress"]["value"])
        kr_row = next(r for r in pre_move["tree"] if r["id"] == key)
        self.assertEqual((kr_row["readiness"], kr_row["readinessBasis"], kr_row["childValue"]),
                         (None, "metricPlanned", "22"))
        set_metric(self.root, self.plan, key, first, owner="objective", points=[],
                   revision=self.chart.view(self.plan)["revision"])

        def verify():
            goal, = self.okr.board(self.plan)["objectives"]
            kr, = goal["results"]
            self.assertEqual((goal["progress"]["value"], kr["progress"]["value"]), (None, None))
            rep_obj = GanttReport(self.root).view(self.plan)["objectives"][0]
            self.assertEqual((rep_obj["metrics"][0]["id"], rep_obj["metrics"][0]["weight"],
                              rep_obj["metrics"][0]["measurement"]["value"]), (first, "0", "90"))
            for mode in ("criteria", "calculation"):
                page = progress_page(self.okr, self.plan, details=mode, limit=20)
                pairs = {r["criterionId"]: (r["ownerKey"], r["effectiveWeight"], r["contribution"])
                         for r in page["items"] if "criterionId" in r}
                self.assertEqual(pairs, {first: ("result/" + key, None, None),
                                         second: ("result/" + key, None, None)})
        verify()
        self.assertTrue(all(c["effectiveWeight"] is None for c in self.okr.show(key)["criteria"]))
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        verify()

    def test_decisions_baselines_and_observations_are_sealed_without_future_facts(self):
        key = self.result("Доля", 1, 5)
        cid = self.criterion(key, "Покрытие", 90, primary=True)
        self.choose(key, "metric")
        for day, value in (("2024-01-03", 0), ("2024-01-10", 50)):
            path = storage.create(self.root, "note", day, f"Измерено {value}%.")
            source = {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"]}
            self.okr.observe_criterion(key, cid, value=value, source=source, date=day, baseline=True,
                                       revision=self.okr.show(key)["revision"])
        self.okr.set_criterion_target(key, cid, target=130, operator=">=", revision=self.okr.show(key)["revision"])
        for day, decision in (("2024-01-12", "cancelled"), ("2024-01-19", "measured")):
            self.okr.resolve_criterion(key, cid, resolution=decision, date=day, reason="Решение владельца",
                                       revision=self.okr.show(key)["revision"])
        future = date.today() + timedelta(days=1)
        with patch("second_brain.okr.okr_core.calendar_date") as clock:
            clock.today.return_value = future
            self.okr.resolve_criterion(key, cid, resolution="cancelled", date=future.isoformat(),
                                       reason="Будущее решение", revision=self.okr.show(key)["revision"])
            for baseline in (True, False):
                self.okr.observe_criterion(key, cid, value=50, source=source, date=future.isoformat(),
                                           baseline=baseline, revision=self.okr.show(key)["revision"])
        keys = ("history", "baselineHistory", "resolutionHistory", "targetHistory")

        def verify():
            full = self.okr.board(self.plan, metric_history=True)["objectives"][0]["results"][0]
            self.assertEqual(full["progress"]["value"], "50")
            criterion, = full["criteria"]
            self.assertEqual([len(criterion[k]) for k in keys], [1, 2, 2, 1])
            self.assertIsNone(criterion["resolution"])
            compact = self.okr.board(self.plan)["objectives"][0]["results"][0]["criteria"][0]
            self.assertFalse(any(k in compact for k in keys))
            return criterion

        original = verify()
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        path.unlink()
        self.assertEqual(verify(), original)
