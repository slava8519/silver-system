"""One plan's explicit choice, dates, evidence, and sealed change history."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.okr.api import KeyResults
from second_brain.planning.api import (
    Cycles, Deadlines, Gantt, Planning, Schedule, outcome_at, set_outcome, set_scope, task_due_at,
)


class GanttOutcomes(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Synthetic")
        self.work = Planning(self.root)
        self.okr = KeyResults(self.root)
        self.chart = Gantt(self.root)
        self.plan = self.work.create_plan("План квартала")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.goal = self.okr.create_objective("Выпуск", plan_id=self.plan, direction=area)["id"]
        self.task = self.work.create_task_in_plan(self.plan, "Сверка", direction=area, due="2025-02-13")
        self.kr = self.okr.create("Испытания", objective_id=self.goal, task_ids=[self.task["id"]],
                                  unit="циклов", target=10)
        self.owner = "result/" + self.kr["id"]
        self.revision = self.chart.view(self.plan)["revision"]

    def save(self, **args: object) -> dict:
        options = {"owner_key": self.owner, "mode": "deadline", "revision": self.revision, **args}
        saved = set_outcome(self.root, self.plan, **options)
        self.revision = saved["revision"]
        return saved

    def evidence(self, body: str) -> dict:
        note = storage.create(self.root, "note", "Сверка " + str(len(body)), body=body)
        return {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}

    def test_planned_start_is_a_plan_decision_independent_of_completion_or_readiness(self) -> None:
        original = self.chart.view(self.plan)
        with patch("second_brain.planning.gantt_outcomes.date", wraps=date) as clock:
            clock.today.return_value = date(2025, 1, 1)
            self.save(start="2025-01-20", due="2025-02-14")
            clock.today.return_value = date(2025, 1, 8)
            self.save(start="2025-01-24", due="2025-02-14")
        view = self.chart.view(self.plan)
        outcome = view["objectives"][0]["results"][0]["outcome"]
        self.assertEqual(outcome_at(outcome, "2025-01-07")["start"], "2025-01-20")
        self.assertEqual(outcome["start"], "2025-01-24")
        self.assertIsNone(outcome["previousDue"])
        self.assertIsNone(outcome["completed"])
        self.assertEqual(view["items"], original["items"])
        self.assertEqual(view["progress"], original["progress"])
        unchanged = self.save(due="2025-02-14")
        self.assertFalse(unchanged["changed"])
        moved = self.save(due="2025-02-28", reason="Перенос")["outcome"]
        self.assertEqual(moved["start"], "2025-01-24")
        self.assertEqual(moved["previousDue"], "2025-02-14")
        cleared = self.save(start=None, due="2025-02-28")["outcome"]
        self.assertIsNone(cleared["start"])
        self.assertEqual(cleared["previousDue"], "2025-02-14")
        self.assertEqual([event["start"] for event in cleared["history"]],
                         ["2025-01-20", "2025-01-24", "2025-01-24", None])

    def test_only_results_accept_start_and_validate_the_actual_deadline_precision(self) -> None:
        initial = self.revision
        for args in ({"owner_key": "objective/" + self.goal, "start": "2027-01-01"},
                     {"start": "2027-02-29"}, {"start": True}, {"start": ""},
                     {"start": "2027-01-30", "due": "2027-01-29"},
                     {"start": "2027-04-01", "due_quarter": "2027-Q1"}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.save(**args)
        self.assertEqual(self.chart.view(self.plan)["revision"], initial)
        self.save(mode="metric", start="2027-01-29", due="2027-01-29")
        with self.assertRaises(storage.ConflictError):
            self.save(start="2027-01-22", due="2027-01-29", revision=initial)
        quarter = self.save(start="2027-03-31", due_quarter="2027-Q1", reason="Уточнение")["outcome"]
        self.assertIsNone(quarter["due"])
        self.assertEqual(quarter["start"], "2027-03-31")
        with self.assertRaises(ValueError):
            self.save(due="2027-03-01", reason="Срок раньше начала")

    def test_legacy_deadline_does_not_invent_a_start_and_closure_seals_the_new_window(self) -> None:
        self.save(due="2027-01-29")
        _, records = state_store.get_domain(self.root, "plan", self.plan, "outcomeHistory")
        old = records[self.owner][0]
        old.pop("start", None)
        state_store.write_domain(self.root, "plan", self.plan, "outcomeHistory", records)
        view = self.chart.view(self.plan)
        self.revision = view["revision"]
        self.assertIsNone(view["objectives"][0]["results"][0]["outcome"].get("start"))
        self.assertFalse(self.save(due="2027-01-29")["changed"])
        current = self.save(due="2027-01-29", start="2027-01-01")["outcome"]
        self.assertNotIn("start", current["history"][0])
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        state_store.write_domain(self.root, "plan", self.plan, "outcomeHistory", {})
        self.assertEqual(self.chart.view(self.plan)["objectives"][0]["results"][0]["outcome"], current)

    def test_cited_start_must_be_explicit_and_cannot_replace_the_deadline(self) -> None:
        for text in ("Возможно, начало 2027-01-01.", "Фактическое начало 2027-01-01.",
                     "Срок 2027-01-01.", "Начало 2027-01-01 отменено.",
                     "2027-01-01 обсуждали начало 2027-01-15.", "Tentative start 2027-01-01."):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.save(actor="ai", start="2027-01-01", sources=[{**self.evidence(text), "quote": "2027-01-01"}])
        ref = self.evidence("Плановое начало — 2027-01-01. Срок — 2027-01-29.")
        values = {"actor": "ai", "start": "2027-01-01", "due": "2027-01-29"}
        with self.assertRaises(ValueError):
            self.save(**values, sources=[{**ref, "quote": "Плановое начало — 2027-01-01"}])
        self.save(**values, sources=[ref])
        with self.assertRaises(ValueError):
            self.save(actor="ai", start=None, due="2027-01-29", sources=[ref])
        clear = self.evidence("Плановое начало снято. Срок 29.01.2027.")
        cleared = self.save(actor="ai", start=None, due="2027-01-29", sources=[clear])
        self.assertIsNone(cleared["outcome"]["start"])
        self.save(**values, sources=[self.evidence("Planned start 2027-01-01, due 2027-01-29.")])
        self.save(start="2027-01-08", due="2027-01-29")
        with self.assertRaises(storage.ConflictError):
            self.save(**values, sources=[ref])

    def test_deadline_and_measurement_are_independent_for_kr_and_objective(self) -> None:
        source = self.evidence("2025-01-17 проверено 9 циклов.")
        self.okr.measure(self.kr["id"], value=9, date="2025-01-17", source=source, revision=self.kr["revision"])
        before = self.chart.view(self.plan)
        self.assertNotIn("outcome", before["objectives"][0])
        self.assertNotIn("outcome", before["objectives"][0]["results"][0])
        first = self.save(confirmed_on_time=True, reason="Владелец подтвердил сдачу")
        self.assertNotEqual(before["revision"], first["revision"])
        again = self.save(confirmed_on_time=True, reason="Владелец подтвердил сдачу", revision=before["revision"])
        self.assertFalse(again["changed"])
        self.assertEqual(len(again["outcome"]["history"]), 1)
        self.save(owner_key="objective/" + self.goal, mode="metric", due_quarter="2025-Q1")
        goal, = self.chart.view(self.plan, include_metrics=False)["objectives"]
        self.assertEqual(goal["outcome"]["dueQuarter"], "2025-Q1")
        self.assertIsNone(goal["outcome"]["due"])
        observed = goal["results"][0]["outcome"]
        self.assertEqual(observed, first["outcome"])
        self.assertTrue(observed["confirmedOnTime"])
        self.assertIsNone(observed["completed"])
        self.assertIsNone(observed["due"])
        current = self.chart.view(self.plan)
        self.assertEqual(current["metrics"], before["metrics"])
        self.assertEqual(current["metrics"][0]["measurement"]["value"], "9")
        self.assertEqual(current["progress"], before["progress"])
        self.assertEqual(current["items"], before["items"])

    def test_day_within_the_agreed_quarter_is_a_clarification_not_another_move(self) -> None:
        self.save(due_quarter="2026-Q4")
        first = self.save(due="2026-12-17", reason="Уточнили день")["outcome"]
        self.assertIsNone(first["previousQuarter"])
        self.save(due_quarter="2027-Q1", reason="Перенос по решению заказчика")
        last = self.save(due="2027-02-11", reason="Уточнили день")["outcome"]
        self.assertEqual(last["previousDue"], "2026-12-17")
        self.assertEqual(last["dueReason"], "Перенос по решению заказчика")
        self.assertEqual(len(last["history"]), 4)

    def test_histories_are_as_known_on_each_day_and_prior_deadline_survives_completion(self) -> None:
        with patch("second_brain.planning.gantt_outcomes.date", wraps=date) as clock:
            clock.today.return_value = date(2025, 1, 4)
            self.save(due_quarter="2025-Q1")
            clock.today.return_value = date(2025, 2, 1)
            self.save(due="2025-04-04", reason="Согласовали перенос")
            clock.today.return_value = date(2025, 4, 8)
            current = self.save(due="2025-04-04", completed="2025-04-02", reason="Принято")["outcome"]
        self.assertEqual((current["previousQuarter"], current["previousDue"]), ("2025-Q1", None))
        self.assertEqual((current["dueChangedOn"], current["dueReason"]), ("2025-02-01", "Согласовали перенос"))
        self.assertIsNone(outcome_at(current, "2025-01-03"))
        prior = outcome_at(current, date(2025, 1, 4))
        self.assertEqual(prior["dueQuarter"], "2025-Q1")
        self.assertIsNone(prior["due"])
        self.assertEqual(len(prior["history"]), 1)
        moved = outcome_at(current, "2025-04-07")
        self.assertEqual(moved["due"], "2025-04-04")
        self.assertIsNone(moved["completed"])
        self.assertEqual(len(moved["history"]), 2)
        self.assertEqual(outcome_at(current, "2025-04-08"), current)
        self.assertIsNone(outcome_at({"completed": "2030-01-01", "changedOn": "2025-01-01"}, "2025-01-02"))

    def test_whole_replacement_validates_changes_ownership_and_stale_revisions(self) -> None:
        earlier = self.revision
        self.save(due="2025-02-13")
        values = (
            {"owner_key": "task/" + self.task["id"]}, {"owner_key": "result/missing"},
            {"mode": "auto"}, {"due_quarter": "2025-Q5"}, {"due": "2025-02-29"},
            {"confirmed_on_time": 1}, {"actor": "system"}, {"reason": "два\nабзаца"},
            {"completed": (date.today() + timedelta(days=1)).isoformat()},
            {"completed": "2025-02-13", "confirmed_on_time": True},
            {"mode": "metric", "confirmed_on_time": True}, {"mode": "metric", "completed": "2025-01-01"},
            {"due": "2025-02-13", "due_quarter": "2025-Q1"}, {"revision": "bad"},
        )
        for params in values:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.save(**{"reason": "Сверка", **params})
        for change in (None, "2025-02-12"):
            with self.assertRaisesRegex(ValueError, "причину"):
                self.save(due=change)
        with self.assertRaises(storage.ConflictError):
            self.save(due="2025-03-19", reason="Изменился план", revision=earlier)
        self.assertEqual(self.chart.view(self.plan)["revision"], self.revision)
        removed = self.save(mode="metric", reason="Срок больше не согласован")["outcome"]
        self.assertIsNone(removed["due"])
        self.assertEqual(removed["previousDue"], "2025-02-13")

    def test_classification_only_and_verified_ai_changes_cannot_override_a_manual_choice(self) -> None:
        with self.assertRaises(ValueError):
            self.save(actor="ai")
        self.save(actor="ai", reason="Встреча посвящена сдаче работ")
        ref = self.evidence("Срок Q4 2026 перенесён на Q1 2027.")
        for args in ({"due_quarter": "2027-Q1"}, {"due_quarter": "2027-Q2", "sources": [ref]},
                     {"due": "2025-02-16", "sources": [ref]}, {"confirmed_on_time": True}):
            with self.assertRaises(ValueError):
                self.save(actor="ai", reason="Перенос", **args)
        self.save(actor="ai", mode="metric", sources=[ref], due_quarter="2026-Q4")
        moved = self.save(actor="ai", mode="metric", sources=[ref], due_quarter="2027-Q1", reason="Перенос")["outcome"]
        self.assertEqual((moved["previousQuarter"], moved["dueQuarter"]), ("2026-Q4", "2027-Q1"))
        self.assertTrue(moved["sources"][0]["href"].startswith("/source/"))
        self.save(due="2027-01-15", reason="Договорились о дате")
        with self.assertRaises(storage.ConflictError):
            self.save(actor="ai", mode="metric", due_quarter="2027-Q1", reason="План", sources=[ref])

    def test_ai_confirmation_uses_the_context_and_retains_source_after_closure(self) -> None:
        for text in ("Не выполнено в срок.", "Ожидается, что будет выполнено в срок.", "Всё выполнено в срок?",
                     "Может быть выполнено в срок.", "Частично выполнено в срок.", "Невыполнено в срок."):
            negative = self.evidence(text)
            with self.assertRaises(ValueError):
                self.save(actor="ai", confirmed_on_time=True, sources=[{**negative, "quote": "выполнено в срок"}])
        ref = self.evidence("Согласованный объём выполнен в срок.")
        outcome = self.save(actor="ai", confirmed_on_time=True, sources=[ref])["outcome"]
        self.assertIsNone(outcome["completed"])
        self.assertTrue(outcome["confirmedOnTime"])
        goal = "objective/" + self.goal
        source = self.evidence("Согласованный срок 2025-02-15. Передача завершена 2025-02-12.")
        with self.assertRaises(ValueError):
            self.save(actor="ai", owner_key=goal, completed="2025-02-15", sources=[source])
        self.save(actor="ai", owner_key=goal, due="2025-02-15", completed="2025-02-12", sources=[source])
        cycle = Cycles(self.root)
        cycle.close(self.plan, cycle.preview(self.plan)["revision"])
        with self.assertRaises(storage.ConflictError):
            self.save(mode="metric")
        state_store.write_domain(self.root, "plan", self.plan, "outcomeHistory", {})
        (self.root / ref["path"]).unlink()
        frozen, = self.chart.view(self.plan)["objectives"]
        self.assertEqual(frozen["results"][0]["outcome"], outcome)
        self.assertEqual(frozen["outcome"]["completed"], "2025-02-12")

    def test_ai_short_quotes_cannot_turn_a_proposal_into_a_deadline_or_erase_one(self) -> None:
        for line, quote, fields in [
            ("Возможно Q1 2027?", "Q1 2027", {"due_quarter": "2027-Q1"}),
            ("Срок Q1 2027 ориентировочный.", "Q1 2027", {"due_quarter": "2027-Q1"}),
            ("Перенос на 03.01.2027 не согласован.", "03.01.2027", {"due": "2027-01-03"}),
            ("Tentative due date 2027-01-03.", "2027-01-03", {"due": "2027-01-03"}),
            ("Срок 2027-01-03 отменён.", "2027-01-03", {"due": "2027-01-03"}),
            ("Перенос срока на 2027-01-03 отклонён.", "2027-01-03", {"due": "2027-01-03"}),
            ("Deadline 2027-01-03 rejected.", "2027-01-03", {"due": "2027-01-03"}),
            ("Срок 2027-01-01, завершено 2027-01-03.", "2027-01-03", {"due": "2027-01-03"}),
            ("2027-01-03 договорились, срок — 2027-01-25.", "2027-01-03", {"due": "2027-01-03"}),
            ("Согласовано 2027-01-03, срок 2027-01-25.", "2027-01-03", {"due": "2027-01-03"}),
            ("2027-01-03 задача выполнена в срок.", "2027-01-03", {"due": "2027-01-03"}),
            ("Deadline 2027-01-01 and completed 2027-01-03.", "2027-01-03", {"due": "2027-01-03"}),
            ("Последний замер проведён 2027-01-03.", "2027-01-03", {"due": "2027-01-03"}),
            ("Deadline for Q1 2027 was withdrawn.", "Q1 2027", {"due_quarter": "2027-Q1"}),
            ("Results for Q1 2027.", "Q1 2027", {"due_quarter": "2027-Q1"}),
            ("Work wasn't completed on time.", "completed on time", {"confirmed_on_time": True}),
            ("No evidence of work completed on time.", "completed on time", {"confirmed_on_time": True}),
            ("Work wasn’t completed 2025-02-01.", "completed 2025-02-01", {"completed": "2025-02-01"}),
            ("Перенос на 2027-01-030 согласован.", "2027-01-03", {"due": "2027-01-03"}),
        ]:
            with self.subTest(line=line), self.assertRaises(ValueError):
                self.save(actor="ai", sources=[{**self.evidence(line), "quote": quote}], **fields)
        ref = self.evidence("Q1 2027 не подходит. Договорились не позднее 03.01.2027.")
        self.save(actor="ai", due="2027-01-03", sources=[ref])
        with self.assertRaises(ValueError):
            self.save(actor="ai", reason="Без срока", sources=[self.evidence("Сверка прошла успешно.")])
        removed = self.save(actor="ai", reason="Без срока", sources=[self.evidence("Срок снят.")])
        self.assertIsNone(removed["outcome"]["due"])

    def test_explicit_delivery_windows_and_transfer_dates(self) -> None:
        for day, line in (
            ("2027-01-03", "2026-12-17 договорились, срок — 2027-01-03."),
            ("2027-01-04", "Срок перенесён с 03.01.2027 на 04.01.2027."),
            ("2027-01-05", "2027-01-05 — deadline."),
            ("2027-01-06", "Delivery agreed for 2027-01-06."),
            ("2027-01-07", "Launch no later than 2027-01-07."),
        ):
            result = self.save(actor="ai", due=day, reason="Обновление", sources=[self.evidence(line)])
            self.assertEqual(result["outcome"]["due"], day)

    def test_calendar_quarter_in_the_source_can_be_written_out(self) -> None:
        for n, line in enumerate(("Запуск согласован на первый квартал 2027.",
                                  "Launch agreed for the second quarter of 2027.",
                                  "Согласовано в 3-м квартале 2027.", "Срок — IV кв. 2027."), 1):
            quarter = f"2027-Q{n}"
            saved = self.save(actor="ai", due_quarter=quarter, reason="Перенос", sources=[self.evidence(line)])
            self.assertEqual(saved["outcome"]["dueQuarter"], quarter)

    def test_future_outcome_cannot_affect_current_readiness_or_snapshot(self) -> None:
        self.save(due="2024-01-01")
        with patch("second_brain.planning.gantt_outcomes.date", wraps=date) as clock:
            clock.today.return_value = date.today() + timedelta(days=1)
            self.save(due="2024-01-01", completed=clock.today().isoformat())
        cycles = Cycles(self.root)
        for frozen in (False, True):
            if frozen:
                cycles.close(self.plan, cycles.preview(self.plan)["revision"])
            kr = self.okr.board(self.plan)["objectives"][0]["results"][0]
            self.assertIsNone(kr["progress"]["value"])
            self.assertIsNone(kr["outcome"]["completed"])
            self.assertEqual(len(kr["outcome"]["history"]), 1)

    def test_matching_labels_in_different_directions_remain_independent_even_when_excluded(self) -> None:
        self.save(mode="metric")
        for area in ("Личное", "Парфюмерия"):
            direction = storage.read_record(storage.create(self.root, "direction", area))["id"]
            plan = self.work.create_plan(area)["id"]
            objective = self.okr.create_objective("Выпуск", plan_id=plan, direction=direction)["id"]
            result = self.okr.create("Испытания", objective_id=objective)["id"]
            revision = self.chart.view(plan)["revision"]
            with self.assertRaises(ValueError):
                set_outcome(self.root, plan, self.owner, revision=revision, mode="deadline")
            revision = set_scope(self.root, plan, "key_result", result, "Перенос", revision)["revision"]
            set_outcome(self.root, plan, "result/" + result, revision=revision, mode="deadline",
                        start="2027-01-10", due_quarter="2027-Q1")
            row = self.chart.view(plan)["objectives"][0]["results"][0]
            self.assertTrue(row["exclusion"])
            self.assertEqual(row["outcome"]["start"], "2027-01-10")
            self.assertEqual(row["outcome"]["dueQuarter"], "2027-Q1")
        self.assertEqual(self.chart.view(self.plan)["objectives"][0]["results"][0]["outcome"]["mode"], "metric")

    def test_malformed_stream_cannot_be_silently_overwritten(self) -> None:
        state_store.write_domain(self.root, "plan", self.plan, "outcomeHistory", {self.owner: [{}]})
        with self.assertRaises(storage.ConflictError):
            self.chart.view(self.plan)
        with self.assertRaises(storage.ConflictError):
            self.save()

    def move(self, due: str, **args: object) -> dict:
        dates = Deadlines(self.root)
        identifier = self.task["id"]
        preview = dates.preview(identifier, due, **args)
        return dates.apply(identifier, due, preview["revision"], **args)

    def test_agreed_changes_freeze_and_exclude_forecasts_corrections_and_undated_history(self) -> None:
        identifier = self.task["id"]
        schedule = Schedule(self.root)
        preview = schedule.preview(identifier, "forecast", "2025-03-02", actor="manual")
        schedule.apply(identifier, "forecast", "2025-03-02", preview["revision"], actor="manual")
        self.assertNotIn("previousDue", self.chart.view(self.plan)["items"][0])
        self.move("2025-02-20", reason="Зависимость")
        item = self.chart.view(self.plan)["items"][0]
        self.assertEqual((item["previousDue"], item["dueReason"]), ("2025-02-13", "Зависимость"))
        self.assertEqual(item["dueChangedOn"], date.today().isoformat())
        prior = task_due_at(item, date.today() - timedelta(days=1))
        self.assertEqual(prior["due"], "2025-02-13")
        self.assertIsNone(prior["dueLine"])
        self.assertNotIn("dueChanges", prior)
        self.assertNotIn("previousDue", prior)
        cycle = Cycles(self.root)
        cycle.close(self.plan, cycle.preview(self.plan)["revision"])
        self.move("2025-02-21", reason="Опечатка", correction=True)
        other = self.work.create_plan("Другой план")["id"]
        self.work.add_task(other, identifier)
        corrected = self.chart.view(other)["items"][0]
        self.assertTrue(corrected["dueCorrection"])
        self.assertNotIn("previousDue", corrected)
        self.assertNotIn("previousDue", task_due_at(corrected, date.today()))
        self.assertEqual(self.chart.view(self.plan)["items"][0]["previousDue"], "2025-02-13")
        legacy = {"before": "2025-02-20", "after": "2025-02-21", "revision": "a" * 64}
        state_store.write_domain(self.root, "task", identifier, "dueHistory", [legacy])
        old = self.chart.view(other)["items"][0]
        self.assertEqual(old["previousDue"], legacy["before"])
        self.assertIsNone(old["dueChangedOn"])
        self.assertIsNone(task_due_at(old, "2020-01-01")["due"])
        self.assertNotIn("previousDue", task_due_at(old, date.today()))

    def test_due_reason_and_correction_are_bound_to_the_date_preview(self) -> None:
        dates = Deadlines(self.root)
        identifier = self.task["id"]
        with self.assertRaises(ValueError):
            dates.preview(identifier, "2025-02-20", correction=1)
        with self.assertRaises(ValueError):
            dates.preview(identifier, "2025-02-20", reason="Разные\nстроки")
        proposal = dates.preview(identifier, "2025-02-20", reason="Ожидание")
        for opts in ({"reason": "Уточнение"}, {"reason": "Ожидание", "correction": True}):
            with self.assertRaises(storage.ConflictError):
                dates.apply(identifier, "2025-02-20", proposal["revision"], **opts)
        dates.apply(identifier, "2025-02-20", proposal["revision"], reason="Ожидание")
        with self.assertRaises(storage.ConflictError):
            dates.apply(identifier, "2025-02-20", proposal["revision"], correction=True)
