"""Calendar reports use the same dated work and review rules in the UI and CLI."""

from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from second_brain.core import state_store, storage
from second_brain.interfaces.web.planning_web import planning_request
from second_brain.okr.api import KeyResults, Progress
from second_brain.planning.api import (
    Cycles, Deadlines, Gantt, GanttGroups, GanttReport, Planning, Schedule, set_metric, set_outcome, set_scope,
)
from second_brain.work.api import snapshot_digest

if __package__:
    from .cli_test_helpers import run_cli_json
else:
    from cli_test_helpers import run_cli_json

AS_OF = "2024-11-18"


class GanttReportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Vault")
        self.work = Planning(self.root)
        self.okr = KeyResults(self.root)
        self.report = GanttReport(self.root, legacy=True)
        self.plan = self.work.create_plan("Последний квартал")["id"]
        self.area, self.goal = self.direction("ИТ", "Повысить доступность")
        self.task = self.add_task("1.2.3 · Запуск сервиса", "2024-11-26")
        self.result = self.okr.create("Успешные запуски", objective_id=self.goal, unit="раз", target=10,
                                      task_ids=[self.task["id"]])["id"]
        self.cell = {"month": "2024-11", "field": "done", "resultId": self.result, "text": "Испытания прошли"}

    def direction(self, name, goal):
        area = storage.read_record(storage.create(self.root, "direction", name))["id"]
        return area, self.okr.create_objective(goal, plan_id=self.plan, direction=area)["id"]

    def add_task(self, title, due=None, kind="task"):
        row = self.work.create_task(title, due=due, kind=kind)
        self.work.add_task(self.plan, row["id"])
        return row

    def change_date(self, task, field, day):
        op = Schedule(self.root)
        args = (task["id"], field, day)
        options = {"actor": "manual", "reason": "Проверено владельцем"}
        op.apply(*args, op.preview(*args, **options)["revision"], **options)

    def source(self, text):
        path = storage.create(self.root, "note", text, text, direction=self.area)
        return {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"], "quote": text}

    def view(self, day=AS_OF):
        return self.report.view(self.plan, day)

    def cells(self, data):
        return next(r for g in data["objectives"] for r in g["results"] if r["id"] == self.result)["cells"]

    def edit(self, before, *cells, actor="manual"):
        return self.report.edit(self.plan, before["asOf"], before["revision"], list(cells), actor=actor)

    def cli(self, *arguments, stdin=None):
        return run_cli_json(self.root, "gantt-report", self.plan, "--legacy", *arguments, stdin=stdin)

    def readiness(self, result, task, value, kind):
        progress = Progress(self.root)
        edge = progress.set_weight(result, weight=1, task_id=task["id"], revision=self.okr.show(result)["revision"])
        progress.set_weight(result, weight=1, revision=edge["revision"])
        progress.set_readiness(task["id"], value=value, date="2024-12-01", kind=kind, actor="manual",
                               reason="Проверено", revision=self.work.task(task["id"])["revision"])

    def outcome(self, owner, day, mode="deadline", **kwargs):
        revision = self.work.view(self.plan)["revision"]
        with patch("second_brain.planning.gantt_outcomes.date", wraps=date) as clock:
            clock.today.return_value = date.fromisoformat(day)
            return set_outcome(self.root, self.plan, owner, revision=revision, mode=mode, **kwargs)

    def exclude(self, kind, identifier):
        set_scope(self.root, self.plan, kind, identifier, "Решение владельца", self.work.view(self.plan)["revision"])

    def reschedule(self, day, due, **options):
        service = Deadlines(self.root)
        task = self.task["id"]
        preview = service.preview(task, due, **options)
        with patch("second_brain.planning.plan_dates.datetime") as clock:
            clock.now.return_value.astimezone.return_value = datetime.fromisoformat(day + "T12:00:00+00:00")
            service.apply(task, due, preview["revision"], **options)

    def test_move_out_of_quarter_shown_once_in_old_month_without_replacing_manual_words(self):
        manual = {**self.cell, "field": "plan", "text": "Подготовить инструкции"}
        self.edit(self.view("2024-11-12"), manual)
        self.reschedule("2024-11-15", "2025-01-11", reason="Согласовали с командой | январь")
        previous = self.cells(self.view("2024-11-10"))[1]
        self.assertNotIn("moves", previous)
        self.assertEqual(previous["plan"]["text"], "1.2.3 · Запуск сервиса")
        self.assertEqual(previous["plan"]["sources"][0]["field"], "title")
        draft = self.view()
        original = self.cells(draft)[1]
        self.assertEqual(original["plan"]["text"], manual["text"])
        self.assertFalse(original["done"]["text"])
        transfer, = original["moves"]
        self.assertEqual(transfer, {"taskId": self.task["id"], "title": "1.2.3 · Запуск сервиса",
                                    "previousDue": "2024-11-26", "due": "2025-01-11",
                                    "changedOn": "2024-11-15", "reason": "Согласовали с командой | январь"})
        self.assertEqual(self.cells(self.view("2024-12-01"))[1]["moves"], [transfer])
        january = self.cells(self.view("2025-01-03"))[0]
        self.assertNotIn("moves", january)
        self.assertEqual(january["plan"]["text"], "1.2.3 · Запуск сервиса · Срок 11.01.2025")
        saved = self.report.save(self.plan, AS_OF, draft["revision"])
        text = (self.root / saved["snapshots"][0]["path"]).read_text()
        self.assertEqual(text.count("26.11.2024 → 11.01.2025"), 1)
        self.assertIn("командой &#124; январь", text)
        self.assertIn(manual["text"], text)
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        self.assertEqual(self.cells(self.view())[1]["moves"], [transfer])

    def test_correction_forecast_and_planned_start_are_not_agreed_moves_or_actual_progress(self):
        chart = Gantt(self.root)
        chart.edit({"id": self.task["id"], "actor": "manual", "revision": chart.detail(self.task["id"])["revision"],
                    "field": "start", "value": "2024-10-25"})
        self.change_date(self.task, "forecast", "2025-01-11")
        self.reschedule("2024-11-05", "2024-11-28", correction=True)
        before = self.cells(self.view("2024-11-10"))[1]
        self.assertNotIn("moves", before)
        self.assertEqual(before["plan"]["text"], "1.2.3 · Запуск сервиса")
        progress = Progress(self.root)
        progress.set_readiness(self.task["id"], value=30, kind="fact", actor="manual", date="2024-11-12",
                               reason="Проверено", revision=self.work.task(self.task["id"])["revision"])
        self.assertEqual(self.cells(self.view("2024-11-12"))[1]["plan"]["text"],
                         "1.2.3 · Запуск сервиса · В работе · Срок 28.11.2024")
        self.reschedule("2024-11-13", "2024-11-30", reason="Уточнили окно")
        self.reschedule("2024-11-16", "2024-12-20", reason="Новая дата")
        same_month = self.cells(self.view("2024-11-14"))[1]
        self.assertEqual(same_month["moves"][0]["previousDue"], "2024-11-28")
        self.assertEqual(same_month["moves"][0]["due"], "2024-11-30")
        self.assertTrue(same_month["moves"][0]["inProgress"])
        self.assertEqual(same_month["plan"]["text"], "")
        _, november, december = self.cells(self.view())
        self.assertEqual(november["moves"][0]["previousDue"], "2024-11-30")
        self.assertEqual(november["moves"][0]["due"], "2024-12-20")
        self.assertIn("В работе · Срок 20.12.2024", december["plan"]["text"])

    def test_past_due_work_stays_visible_beside_manual_plan_without_implying_a_new_deadline(self):
        day = "2024-12-17"
        self.readiness(self.result, self.task, 70, "fact")
        current = self.cells(self.view(day))[2]
        self.assertNotIn("moves", current)
        item, = current["ongoing"]
        self.assertEqual(item["due"], self.task["due"])
        self.assertIsNone(item["forecast"])
        self.assertFalse(current["done"]["text"])
        self.change_date(self.task, "forecast", "2024-12-21")
        draft = self.view(day)
        self.assertFalse(self.cells(draft)[2]["plan"]["text"])
        saved = self.edit(draft, {**self.cell, "month": "2024-12", "field": "plan", "text": "Подготовить отчёт"})
        snap = self.report.save(self.plan, day, saved["revision"])
        current = self.cells(snap)[2]
        self.assertEqual(current["ongoing"], [{**item, "forecast": "2024-12-21"}])
        self.assertTrue(current["plan"]["manual"])
        text = (self.root / snap["snapshots"][0]["path"]).read_text()
        self.assertIn("Подготовить отчёт", text)
        self.assertEqual(text.count("Запуск сервиса"), 1)
        self.assertIn("Срок 26.11.2024 · Прогноз 21.12.2024", text)
        self.assertNotIn("→", text)
        self.change_date(self.task, "completed", day)
        self.assertNotIn("ongoing", self.cells(self.view(day))[2])

    def test_metric_with_rescheduled_due_keeps_its_measurement_and_original_quarter(self):
        key = "result/" + self.result
        self.outcome(key, "2024-10-10", mode="metric", due_quarter="2024-Q4")
        self.outcome(key, "2024-11-10", mode="metric", due="2025-02-14", reason="Согласовали окно")
        row = self.okr.add_criterion(self.result, kind="numeric", title="Запуски", primary=True, operator=">=",
                                     request_id="runs", revision=self.okr.show(self.result)["revision"])
        proof = self.source("2024-11-12. Запуски — 6 раз.")
        self.okr.measure(self.result, value=6, date="2024-11-12", revision=row["revision"], source=proof)
        draft = self.view()
        result = draft["objectives"][0]["results"][0]
        self.assertEqual((result["readinessBasis"], result["readiness"], result["hasEstimates"]), ("metric", "60", False))
        self.assertEqual(result["metrics"][0]["measurement"]["value"], "6")
        snap = self.report.save(self.plan, AS_OF, draft["revision"])
        text = (self.root / snap["snapshots"][0]["path"]).read_text()
        self.assertIn("4 квартал 2024 → 14.02.2025", text)
        self.assertIn("6 раз", text)
        (self.root / proof["path"]).unlink()
        self.assertIsNone(self.view()["objectives"][0]["results"][0]["readiness"])
        self.assertEqual(self.report.view(self.plan, snapshot_id=snap["snapshotId"])["objectives"], draft["objectives"])
        self.exclude("key_result", self.result)
        self.assertEqual(self.view()["transfers"][0]["ownerKey"], key)
        self.assertFalse(self.view("2025-01-03")["transfers"])

    def test_deadlines_follow_the_metric_owner_and_cutoff_without_repeating_linked_thresholds(self):
        marker = self.add_task("Порог 10", "2024-12-15", "milestone")
        key = "objective/" + self.goal
        set_metric(self.root, self.plan, self.result, "primary", owner="objective",
                   points=[{"taskId": marker["id"], "target": None}], revision=self.work.view(self.plan)["revision"])
        self.outcome(key, "2024-11-02", mode="metric")
        self.outcome("result/" + self.result, "2024-11-03", due="2024-12-27")
        before = self.view("2024-11-01")
        self.assertNotIn("outcome", before["objectives"][0])
        self.assertIn("10 раз", self.cells(before)[2]["plan"]["text"])
        self.assertEqual(self.cells(self.view("2024-11-02"))[2]["plan"]["text"], "")
        intermediate = self.view("2024-11-03")["objectives"][0]
        self.assertEqual(len(intermediate["metrics"]), 1)
        self.assertEqual(intermediate["results"][0]["outcome"]["due"], "2024-12-27")
        self.outcome(key, "2024-11-10", confirmed_on_time=True, sources=[self.source("Акт согласован")])
        draft = self.view()
        goal = draft["objectives"][0]
        self.assertEqual(goal["metrics"], [])
        self.assertTrue(goal["outcome"]["confirmedOnTime"])
        self.assertIsNone(goal["outcome"]["completed"])
        self.assertFalse({"history", "sources", "actor"} & goal["outcome"].keys())
        self.assertFalse(self.cells(draft)[2]["plan"]["text"])
        saved = self.report.save(self.plan, AS_OF, draft["revision"])
        text = (self.root / saved["snapshots"][0]["path"]).read_text()
        self.assertIn("Выполнено в срок", text)
        self.assertIn("Срок 27.12.2024", text)
        self.assertNotIn("10 раз", text)
        self.assertNotIn("Акт согласован", text)
        self.outcome(key, "2024-11-19", mode="metric")
        self.assertEqual(len(self.view("2024-11-19")["objectives"][0]["metrics"]), 1)
        self.assertEqual(self.report.view(self.plan, snapshot_id=saved["snapshotId"])["objectives"], saved["objectives"])
        self.assertEqual(len(Gantt(self.root).view(self.plan)["metrics"]), 1)

    def test_in_progress_needs_dated_progress_and_stops_when_completion_is_recorded(self):
        self.readiness(self.result, self.task, 55, "fact")
        key = "result/" + self.result
        self.outcome("objective/" + self.goal, "2024-12-02")
        self.outcome(key, "2024-12-02", due="2024-12-25")
        today = date.today().isoformat()
        self.assertFalse(self.view("2024-12-02")["objectives"][0]["outcome"]["inProgress"])
        draft = self.view(today)
        self.assertTrue(draft["objectives"][0]["outcome"]["inProgress"])
        self.assertTrue(draft["objectives"][0]["results"][0]["outcome"]["inProgress"])
        saved = self.report.save(self.plan, today, draft["revision"])
        text = (self.root / saved["snapshots"][0]["path"]).read_text()
        self.assertIn("В работе · Срок 25.12.2024", text)
        self.outcome(key, "2024-12-07", due="2024-12-25", completed="2024-12-04")
        self.assertIsNone(self.view("2024-12-05")["objectives"][0]["results"][0]["outcome"]["completed"])
        done = self.view(today)["objectives"][0]["results"][0]["outcome"]
        self.assertFalse(done["inProgress"])
        self.assertEqual(done["completed"], "2024-12-04")
        snap = self.report.save(self.plan, today, self.view(today)["revision"])
        text = (self.root / next(row["path"] for row in snap["snapshots"] if row["id"] == snap["snapshotId"])).read_text()
        self.assertIn("Выполнено в срок · 04.12.2024", text)

    def test_only_approved_excluded_transfers_in_original_quarter_without_nested_duplicates(self):
        _, second = self.direction("Парфюмерия", "Новый аромат")
        kr = self.okr.create("Оценка проб", objective_id=second, unit="раз")
        _, other = self.direction("Личное", "Отдых")
        first_key, second_key = "result/" + self.result, "objective/" + second
        for owner in (first_key, second_key, "result/" + kr["id"]):
            self.outcome(owner, "2024-11-02", due="2024-12-20")
            self.outcome(owner, "2024-11-09", due_quarter="2025-Q1", reason="Согласовали с партнёром")
        self.outcome("objective/" + other, "2024-11-09", due="2025-01-11")
        self.assertEqual(self.view()["transfers"], [])
        self.exclude("key_result", self.result)
        self.exclude("objective", second)
        self.exclude("objective", other)
        draft = self.view()
        self.assertEqual({row["ownerKey"] for row in draft["transfers"]}, {first_key, second_key})
        self.assertFalse(draft["objectives"])
        self.assertFalse(self.view("2024-11-04")["transfers"])
        self.assertFalse(self.view("2025-01-10")["transfers"])
        saved = self.report.save(self.plan, AS_OF, draft["revision"])
        text = (self.root / saved["snapshots"][0]["path"]).read_text()
        self.assertEqual(text.count("20.12.2024 → 1 квартал 2025"), 2)
        self.assertIn("Согласовали с партнёром", text)
        self.assertNotIn("Оценка проб", text)
        self.assertNotIn("Отдых", text)
        self.assertEqual(saved["transfers"], draft["transfers"])
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        self.assertEqual(self.view()["transfers"], saved["transfers"])

    def test_compact_cli_keeps_ongoing_work_and_forecast(self):
        self.readiness(self.result, self.task, 55, "fact")
        self.change_date(self.task, "forecast", "2024-12-21")
        page = self.cli("--as-of", "2024-12-17", "--result", self.result)
        work, = self.cells(page)[2]["ongoing"]
        self.assertEqual((work["taskId"], work["title"]), (self.task["id"], "1.2.3 · Запуск сервиса"))
        self.assertEqual((work["due"], work["forecast"]), ("2024-11-26", "2024-12-21"))

    def test_compact_cli_keeps_transfers_outcomes_and_moves(self):
        _, second = self.direction("Парфюмерия", "Новый аромат")
        _, third = self.direction("Личное", "Отдых")
        kr = self.okr.create("Оформить билеты", objective_id=third, unit="раз")["id"]
        for owner in ("objective/" + second, "result/" + kr):
            self.outcome(owner, "2024-11-02", due="2024-12-20")
            self.outcome(owner, "2024-11-09", due_quarter="2025-Q1", reason="Согласовали с партнёром")
        self.exclude("objective", second)
        self.exclude("key_result", kr)
        self.outcome("objective/" + self.goal, "2024-11-04", due="2024-12-30")
        self.outcome("result/" + self.result, "2024-11-06", due="2024-12-24")
        self.reschedule("2024-11-15", "2025-01-11", reason="Согласовали с командой")
        full = self.view()
        first = self.cli("--as-of", AS_OF, "--limit", "1")
        self.assertEqual((first["resultsTotal"], first["transfersTotal"], first["nextOffset"]), (1, 2, 1))
        goal = next(g for g in first["objectives"] if g["id"] == self.goal)
        self.assertEqual(goal["outcome"]["due"], "2024-12-30")
        self.assertEqual(goal["results"][0]["outcome"]["due"], "2024-12-24")
        self.assertEqual(self.cells(first)[1]["moves"], self.cells(full)[1]["moves"])
        last = self.cli("--as-of", AS_OF, "--offset", "1")
        self.assertEqual(first["transfers"] + last["transfers"], full["transfers"])
        self.assertIsNone(last["nextOffset"])
        moved = self.cli("--as-of", AS_OF, "--result", kr)
        self.assertEqual([r["ownerKey"] for r in moved["transfers"]], ["result/" + kr])
        self.assertEqual(moved["transfers"][0]["outcome"]["dueQuarter"], "2025-Q1")
        self.assertFalse(self.cli("--as-of", AS_OF, "--result", self.result)["transfers"])

    def test_goal_progress_uses_gantt_with_its_own_date_and_freezes_in_report(self):
        today = date.today()
        self.outcome("result/" + self.result, "2024-11-02")
        self.assertEqual([(g["readiness"], g["hasEstimates"]) for g in self.view()["objectives"]], [(None, False)])
        self.readiness(self.result, self.task, "80.555", "estimate")
        _, second = self.direction("Парфюмерия", "Новый аромат")
        other = self.add_task("Пробная партия")
        kr = self.okr.create("Первые пробы", objective_id=second, task_ids=[other["id"]])
        self.readiness(kr["id"], other, 0, "fact")
        expected = {r["id"]: (r["readiness"], r["hasEstimates"])
                    for r in Gantt(self.root).view(self.plan)["tree"] if r["kind"] == "objective"}
        draft = self.view()
        self.assertEqual((draft["asOf"], draft["readinessAsOf"]), (AS_OF, today.isoformat()))
        self.assertEqual(expected, {self.goal: ("80.555", True), second: ("0", False)})
        self.assertEqual({g["id"]: (g["readiness"], g["hasEstimates"]) for g in draft["objectives"]}, expected)
        saved = self.report.save(self.plan, AS_OF, draft["revision"])
        text = (self.root / saved["snapshots"][0]["path"]).read_text()
        for fragment in ("Готовность на " + today.strftime("%d.%m.%Y"), "## Повысить доступность · ≈80,56%",
                         "## Новый аромат · 0%", "### Успешные запуски · ≈80,56%", "### Первые пробы · 0%"):
            self.assertIn(fragment, text)
        result = self.cli("--snapshot", saved["snapshotId"], "--result", self.result)["objectives"][0]["results"][0]
        self.assertEqual((result["readiness"], result["hasEstimates"]), ("80.555", True))
        self.readiness(self.result, self.task, 100, "fact")
        self.assertNotEqual(self.view()["revision"], draft["revision"])
        self.assertEqual(self.report.view(self.plan, snapshot_id=saved["snapshotId"]), saved)
        self.assertEqual((self.root / saved["snapshots"][0]["path"]).read_text(), text)
        cycles = Cycles(self.root)
        closed = cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        after = self.view()
        self.assertEqual(after["readinessAsOf"], datetime.fromisoformat(closed["closedAt"]).astimezone().date().isoformat())
        self.assertEqual(next(g["readiness"] for g in after["objectives"] if g["id"] == self.goal), "100")

    def test_result_only_progress_invalidates_stale_writes_but_preserves_the_edit_and_its_source(self):
        self.outcome("result/" + self.result, "2024-11-04", due="2024-12-10")
        self.readiness(self.result, self.task, 40, "fact")
        service = Progress(self.root)
        service.set_weight(self.result, weight=None, revision=self.okr.show(self.result)["revision"])
        proof = self.source("Принята первая часть протокола")
        manual = self.edit(self.view(), {**self.cell, "sources": [proof]})
        self.assertIsNone(manual["objectives"][0]["readiness"])
        self.assertEqual(manual["objectives"][0]["results"][0]["readiness"], "40")
        service.set_readiness(self.task["id"], value=63, date="2024-12-02", kind="fact", actor="manual",
                              reason="Сверили протокол", revision=self.work.task(self.task["id"])["revision"])
        updated = self.view()
        self.assertEqual(updated["planRevision"], manual["planRevision"])
        self.assertNotEqual(updated["revision"], manual["revision"])
        with self.assertRaises(storage.ConflictError):
            self.edit(manual, {**self.cell, "text": "Старая версия"})
        self.assertEqual(self.cells(updated)[1]["done"], self.cells(manual)[1]["done"])
        self.assertEqual(self.cells(updated)[1]["done"]["sources"][0]["quote"], proof["quote"])
        saved = self.report.save(self.plan, AS_OF, updated["revision"])
        text = (self.root / saved["snapshots"][0]["path"]).read_text()
        self.assertIn("Готовность на " + date.today().strftime("%d.%m.%Y"), text)
        self.assertIn("### Успешные запуски · 63%", text)
        self.assertNotIn(proof["quote"], text)

    def test_completed_work_awaits_acceptance_until_the_owner_confirms_delivery(self):
        self.readiness(self.result, self.task, 100, "fact")
        for owner in ("objective/" + self.goal, "result/" + self.result):
            self.outcome(owner, "2024-11-02", due="2024-12-05")
        draft = self.view()
        for data in (draft, self.cli("--as-of", AS_OF, "--result", self.result)):
            goal = data["objectives"][0]
            for row, basis in ((goal, "results"), (goal["results"][0], "work")):
                self.assertEqual((row["readiness"], row["readinessBasis"], row["awaitingAcceptance"]),
                                 ("100", basis, True))
        saved = self.report.save(self.plan, AS_OF, draft["revision"])
        text = (self.root / saved["snapshots"][0]["path"]).read_text()
        self.assertEqual(text.count("100% · Ожидает приёмки"), 2)
        with patch.object(storage, "vault_language", return_value="en"):
            today = date.today().isoformat()
            english = self.report.save(self.plan, today, self.view(today)["revision"])
            self.assertEqual((self.root / english["snapshots"][0]["path"]).read_text().count("100% · Awaiting acceptance"), 2)
        self.outcome("result/" + self.result, "2024-12-10", due="2024-12-05", completed="2024-12-09")
        self.outcome("objective/" + self.goal, "2024-12-10", due="2024-12-05", confirmed_on_time=True)
        accepted = self.view(today)["objectives"][0]
        for row in (accepted, accepted["results"][0]):
            self.assertEqual((row["readiness"], row["readinessBasis"], row["hasEstimates"], row["awaitingAcceptance"]),
                             ("100", "delivery", False, False))
        self.assertEqual(self.report.view(self.plan, snapshot_id=saved["snapshotId"])["objectives"], draft["objectives"])
        for owner in ("objective/" + self.goal, "result/" + self.result):
            self.outcome(owner, "2024-12-11", due="2024-12-05", reason="Повторная приёмка")
        self.assertTrue(self.view(today)["objectives"][0]["results"][0]["awaitingAcceptance"])
        day = "2024-12-10"
        past = self.report.save(self.plan, day, self.view(day)["revision"])
        goal = past["objectives"][0]
        self.assertFalse(any(row["awaitingAcceptance"] for row in (goal, *goal["results"])))
        self.assertNotIn("Ожидает приёмки", (self.root / past["snapshots"][0]["path"]).read_text())

    def test_missing_metric_scores_do_not_fall_back_to_task_progress(self):
        self.readiness(self.result, self.task, 70, "fact")
        for owner in ("objective/" + self.goal, "result/" + self.result):
            self.outcome(owner, "2024-11-02", mode="metric")
        goal = self.cli("--as-of", AS_OF, "--result", self.result)["objectives"][0]
        res = goal["results"][0]
        self.assertEqual((goal["readiness"], goal["readinessBasis"], goal["hasEstimates"],
                          res["readiness"], res["readinessBasis"], res["hasEstimates"]),
                         (None, None, False, None, "metricPlanned", False))
        row = next(r for r in Gantt(self.root).view(self.plan)["tree"] if r["id"] == self.result)
        self.assertEqual((row["readiness"], row["childValue"]), (None, "70"))

    def test_legacy_snapshot_without_readiness_does_not_inherit_current_progress(self):
        # A v1 report kept only these fields. Its identity covers these exact bytes.
        draft = self.view()
        old = {k: draft[k] for k in ("id", "title", "asOf", "months", "objectives")}
        for goal in old["objectives"]:
            for row in (goal, *goal["results"]):
                del row["readiness"], row["hasEstimates"], row["readinessBasis"], row["awaitingAcceptance"]
        digest = snapshot_digest(["gantt-report-v1", old])
        identifier = str(uuid5(NAMESPACE_URL, "second-brain/gantt-report/" + digest))
        relative = f"Reports/Gantt/{AS_OF} - {identifier}.md"
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Старый отчёт")
        metadata = {"id": identifier, "path": relative, "asOf": AS_OF, "createdAt": AS_OF + "T12:00:00Z",
                    "data": old, "sha256": sha256(path.read_bytes()).hexdigest(), "revision": "a" * 64}
        state_store.write_domain(self.root, "plan", self.plan, "ganttReports", {"changes": [], "snapshots": [metadata]})
        self.readiness(self.result, self.task, 75, "fact")
        previous = self.report.view(self.plan, snapshot_id=identifier)
        self.assertNotIn("readinessAsOf", previous)
        self.assertEqual(previous["objectives"], old["objectives"])
        compact = self.cli("--snapshot", identifier)["objectives"][0]
        self.assertNotIn("readinessBasis", compact)
        self.assertNotIn("awaitingAcceptance", compact["results"][0])
        self.assertEqual(path.read_text(), "# Старый отчёт")

    def test_calendar_keeps_confirmed_work_and_explicit_outcomes_separate_from_plans(self):
        self.assertEqual(self.view(None)["asOf"], "2024-11-26")
        self.change_date(self.task, "completed", "2024-11-20")
        groups = GanttGroups(self.root)
        key = self.plan, "key_result", self.result
        group = groups.detail(*key)
        entries = (("Принят протокол", "2024-10-27", "outcome"), ("1.2.д1 · План следующего этапа", "2024-10-28", "update"),
                   ("Сделано: Тест отменили", "2024-10-29", "update"), ("Поручил собрать данные", "2024-10-30", "update"),
                   ("Получен акт?", "2024-11-21", "outcome"))
        for text, day, entry_kind in entries:
            group = groups.edit(*key, {"actor": "manual", "revision": group["revision"], "field": "latest",
                                       "text": text, "date": day, "entryKind": entry_kind})
        task = Gantt(self.root)
        task.edit({"id": self.task["id"], "actor": "manual", "revision": task.detail(self.task["id"])["revision"],
                   "field": "latest", "text": "Принят протокол", "date": "2024-10-27", "entryKind": "outcome"})
        data = self.view()
        self.assertEqual(data["months"], ["2024-10", "2024-11", "2024-12"])
        first, current, last = self.cells(data)
        self.assertEqual(first["done"]["text"], "Принят протокол")
        self.assertEqual(first["done"]["sources"][0]["id"], self.result)
        self.assertIsNone(first["plan"])
        self.assertEqual(current["done"]["text"], "")
        self.assertEqual(current["plan"]["text"], "1.2.3 · Запуск сервиса")
        self.assertIn("kind=task", current["plan"]["sources"][0]["href"])
        self.assertIsNone(last["done"])
        later = self.cells(self.view("2024-11-21"))[1]
        self.assertEqual(later["done"]["text"], "1.2.3 · Запуск сервиса\nПолучен акт?")
        self.assertEqual(later["done"]["sources"][0]["field"], "completed")
        self.assertFalse(later["plan"]["text"])
        with self.assertRaises(ValueError):
            self.view("2024-11-31")

    def test_metric_once_at_selected_level_with_measured_and_planned_values(self):
        current = self.okr.show(self.result)
        for day, value in (("2024-10-02", 2), ("2024-11-12", 6), ("2024-11-26", 9)):
            current = self.okr.measure(self.result, value=value, date=day, revision=current["revision"],
                                       source=self.source(f"{day}. Запуски — {value} раз."))
        points = []
        for day, value in (("2024-10-01", "3"), ("2024-12-10", "7"), ("2024-12-24", None)):
            marker = self.add_task("Веха " + day, day, "milestone")
            points.append({"taskId": marker["id"], "target": value})
        set_metric(self.root, self.plan, self.result, "primary", owner="objective", points=points,
                   revision=self.work.view(self.plan)["revision"])
        data = self.view()
        goal, = data["objectives"]
        self.assertEqual(goal["results"][0]["metrics"], [])
        metric, = goal["metrics"]
        self.assertEqual((metric["measurement"]["date"], metric["measurement"]["value"]), ("2024-11-12", "6"))
        self.assertNotIn("2024-11-26. Запуски", str(data))
        self.assertIsNone(self.view("2024-10-01")["objectives"][0]["metrics"][0]["measurement"])
        first, _, last = self.cells(data)
        self.assertEqual(first["done"]["text"], "")
        self.assertEqual(last["plan"]["text"], "Успешные запуски · 10 раз")
        self.assertEqual(last["plan"]["sources"][0]["id"], marker["id"])

    def test_outcome_with_missing_proof_is_not_selected_and_edited_task_links_survive(self):
        source = self.source("2024-11-09. Акт приёмки подписан")
        groups = GanttGroups(self.root)
        key = self.plan, "key_result", self.result
        groups.edit(*key, {"actor": "ai", "revision": groups.detail(*key)["revision"], "field": "latest",
                           "entryKind": "outcome", "text": "Результат · Подписан акт", "date": "2024-11-09", "sources": [source]})
        before = self.view()
        self.assertEqual(self.cells(before)[1]["done"]["text"], "Результат · Подписан акт")
        edited = self.edit(before, {**self.cell, "field": "plan", "text": "Запуск"})
        self.assertEqual(self.cells(edited)[1]["plan"]["sources"], self.cells(before)[1]["plan"]["sources"])
        (self.root / source["path"]).unlink()
        self.assertEqual(self.cells(self.view())[1]["done"]["text"], "")
        with self.assertRaises(storage.ConflictError):
            self.report.save(self.plan, AS_OF, edited["revision"])

    def test_one_field_reset_protected_manual_text_stale_revision_and_earlier_cutoff(self):
        before = self.view()
        manual = self.edit(before, self.cell)
        with self.assertRaises(storage.ConflictError):
            self.edit(before, self.cell)
        source = self.source("Протокол приёмки доступен")
        plan = {**self.cell, "field": "plan", "text": "Проверить сервис", "sources": [source]}
        with self.assertRaises(storage.ConflictError):
            self.edit(manual, plan, {**self.cell, "sources": [source]}, actor="ai")
        self.assertEqual(self.view(), manual)
        ai = self.edit(manual, plan, actor="ai")
        second = self.cells(ai)[1]
        self.assertTrue(second["done"]["manual"])
        self.assertFalse(second["plan"]["manual"])
        self.assertTrue(second["plan"]["edited"])
        self.assertEqual(second["plan"]["sources"][0]["quote"], source["quote"])
        self.assertFalse(self.cells(self.view("2024-11-17"))[1]["done"]["text"])
        self.assertTrue(self.cells(self.view("2024-12-03"))[1]["done"]["manual"])
        empty = self.edit(ai, {**self.cell, "text": ""})
        self.assertTrue(self.cells(empty)[1]["done"]["manual"])
        with self.assertRaises(storage.ConflictError):
            self.edit(empty, {**self.cell, "text": None}, actor="ai")
        restored = self.edit(empty, {**self.cell, "text": None})
        self.assertFalse(self.cells(restored)[1]["done"]["manual"])
        self.assertEqual(self.cells(restored)[1]["plan"], second["plan"])
        self.change_date(self.task, "completed", AS_OF)
        with self.assertRaises(storage.ConflictError):
            self.edit(restored, self.cell)

    def test_bad_inputs_and_unverified_or_private_references_fail_atomically(self):
        before = self.view()
        proof = self.source("Проверили запуск")
        for update in ({"month": "2024-12"}, {"field": "plan", "month": "2024-10"}, {"resultId": "missing"},
                       {"actor": "manual"}, {"text": "x" * 1201}, {"sources": []},
                       {"sources": [{**proof, "quote": "Иная фраза"}]}, {"sources": [{"path": "People/Test.md", "line": 1}]},
                       {"sources": [{"path": "Settings/Owner.md", "line": 1}]}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.edit(before, {**self.cell, "sources": [proof], **update}, actor="ai")
        with self.assertRaises(ValueError):
            self.edit(before, self.cell, self.cell)
        self.assertEqual(self.view(), before)

    def test_snapshot_is_separate_from_draft_and_tamper_evident(self):
        draft = self.edit(self.view(), {**self.cell, "text": "Запуск | тест\n<script>"})
        saved = self.report.save(self.plan, AS_OF, draft["revision"])
        self.assertTrue(saved["readOnly"])
        self.assertEqual(saved, self.report.save(self.plan, AS_OF, draft["revision"]))
        path = self.root / saved["snapshots"][0]["path"]
        text = path.read_text()
        self.assertIn("Запуск &#124; тест<br>&lt;script&gt;", text)
        self.assertNotIn("Tasks/", text)
        self.assertNotIn("Источник", text)
        next_draft = self.edit(self.view(), self.cell)
        later = self.report.save(self.plan, AS_OF, next_draft["revision"])
        self.assertNotEqual(saved["snapshotId"], later["snapshotId"])
        old = self.report.view(self.plan, snapshot_id=saved["snapshotId"])
        self.assertEqual(self.cells(old), self.cells(draft))
        self.assertEqual(len(old["snapshots"]), 2)
        self.assertEqual((self.root / saved["snapshots"][0]["path"]).read_text(), text)
        path.write_text(text + "\n")
        with self.assertRaises(storage.ConflictError):
            self.report.view(self.plan, snapshot_id=saved["snapshotId"])

    def test_closed_plan_and_snapshot_do_not_follow_live_work(self):
        draft = self.edit(self.view(), self.cell)
        frozen = self.report.save(self.plan, AS_OF, draft["revision"])
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        closed = self.view()
        self.assertTrue(closed["readOnly"])
        self.assertTrue(self.cells(closed)[1]["done"]["manual"])
        self.assertIn("kind=snapshot", self.cells(closed)[1]["plan"]["sources"][0]["href"])
        (self.root / self.task["path"]).unlink()
        self.assertEqual(self.view(), closed)
        self.assertEqual(self.cells(self.report.view(self.plan, snapshot_id=frozen["snapshotId"])), self.cells(frozen))
        with self.assertRaises(storage.ConflictError):
            self.edit(closed, self.cell)
        with self.assertRaises(storage.ConflictError):
            self.report.save(self.plan, AS_OF, closed["revision"])

    def test_single_operation_for_http_and_cli_across_three_directions(self):
        for area, goal, name in (("Личное", "Здоровье", "Прогулки"), ("Парфюмерия", "Новый аромат", "Пробы")):
            _, objective = self.direction(area, goal)
            self.okr.create(name, objective_id=objective, unit="раз")
        base = {"id": self.plan, "asOf": AS_OF, "legacy": 1}
        path = "/api/plan/report"
        data = planning_request(self.root, path, base, post=False)
        self.assertEqual(data, self.view())
        page = self.cli("--as-of", AS_OF, "--limit", "2")
        self.assertEqual((page["resultsTotal"], page["nextOffset"]), (3, 2))
        self.assertFalse("sources" in str(page))
        self.assertLess(len(json.dumps(page, ensure_ascii=False).encode()), 6000)
        proof = self.source("Испытания прошли")
        edited = self.cli("--as-of", AS_OF, "--revision", page["revision"], "--cells", "-",
                          stdin=json.dumps([{**self.cell, "sources": [proof]}]))
        checked = self.cli("--as-of", AS_OF, "--full", "--result", self.result)
        self.assertEqual(self.cells(checked)[1]["done"]["sources"][0]["path"], proof["path"])
        change = {**base, "revision": edited["revision"], "cells": [{**self.cell, "text": "Успешно"}]}
        with self.assertRaises(ValueError):
            planning_request(self.root, path + "/edit", {**change, "actor": "ai"}, post=True)
        changed = planning_request(self.root, path + "/edit", change, post=True)
        self.assertTrue(self.cells(changed)[1]["done"]["manual"])
        self.assertEqual(self.cells(changed)[1]["done"]["sources"][0]["quote"], proof["quote"])
        saved = planning_request(self.root, path + "/save", {**base, "revision": changed["revision"]}, post=True)
        self.assertEqual(self.cells(self.cli("--snapshot", saved["snapshotId"], "--full")), self.cells(saved))

    def test_plan_without_okr_uses_forecast_only_for_plan(self):
        self.plan = self.work.create_plan("Без OKR")["id"]
        task = self.add_task("Разослать приглашения")
        self.change_date(task, "forecast", "2024-12-10")
        self.result = "outside"
        self.assertEqual(self.cells(self.view())[2]["plan"]["text"], task["title"])
        self.assertFalse(self.cells(self.view("2024-12-11"))[2]["done"]["text"])
        state_store.write_domain(self.root, "plan", self.plan, "ganttReports", {"changes": ["broken"], "snapshots": []})
        with self.assertRaises(storage.ConflictError):
            self.view()

    def test_english_snapshot_and_forecast_after_a_missed_due_date(self):
        root = storage.initialize(self.root.parent / "English", language="en")
        work = Planning(root)
        plan = work.create_plan("Delivery")["id"]
        row = work.create_task_in_plan(plan, "Ship release", due="2024-10-12")
        schedule, args = Schedule(root), (row["id"], "forecast", "2024-12-10")
        schedule.apply(*args, schedule.preview(*args, actor="manual")["revision"], actor="manual")
        service = GanttReport(root)
        draft = service.view(plan, AS_OF)
        self.result = "outside"
        self.assertEqual(self.cells(draft)[2]["plan"]["sources"][0]["field"], "forecast")
        saved = service.save(plan, AS_OF, draft["revision"])
        text = (root / saved["snapshots"][0]["path"]).read_text()
        self.assertIn("**Plan**<br>Ship release", text)
        self.assertNotIn("**Done**", text)
