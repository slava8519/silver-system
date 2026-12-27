"""Cross-check report dates, visibility and cycle snapshots against ordinary linked cards."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.okr.api import KeyResults, Progress
from second_brain.planning.api import (
    Cycles, Deadlines, Gantt, GanttGroups, GanttReport, Planning, Schedule, set_metric, set_outcome, set_parent, set_scope,
)


class ReportProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault", language="en")
        self.work = Planning(self.root)
        self.okr = KeyResults(self.root)
        self.report = GanttReport(self.root, legacy=True)
        self.plan = self.work.create_plan("Release")["id"]
        direction = storage.read_record(storage.create(self.root, "direction", "Workshop"))["id"]
        self.task = self.work.create_task_in_plan(self.plan, "Trial run", due="2024-12-01")
        self.goal = self.okr.create_objective("Launch", plan_id=self.plan, direction=direction)["id"]
        result = self.okr.create("Quality", objective_id=self.goal, task_ids=[self.task["id"]])
        self.result = result["id"]

    def row(self, day: str = "2024-11-18") -> dict:
        return self.report.view(self.plan, day)["objectives"][0]["results"][0]

    def close(self) -> dict:
        cycles = Cycles(self.root)
        return cycles.close(self.plan, cycles.preview(self.plan)["revision"])

    def revision(self) -> str:
        return self.work.view(self.plan)["revision"]

    def source(self, text: str) -> dict:
        path = storage.create(self.root, "note", text, text)
        return {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"]}

    def criterion(self, **args) -> dict:
        return self.okr.add_criterion(self.result, revision=self.okr.show(self.result)["revision"],
                                      request_id="point", title="Threshold", **args)

    def test_backfilled_decision_preserves_later_owner_acceptance_and_same_day_order(self) -> None:
        set_outcome(self.root, self.plan, "result/" + self.result, mode="metric", revision=self.revision())
        initial = self.criterion(kind="boolean")
        key = self.result, initial["criteria"][0]["id"]
        approved = self.okr.resolve_criterion(
            *key, revision=initial["revision"], date="2024-11-23", resolution="accepted_by_stakeholder",
            reason="Approved", source=self.source("2024-11-23 Approved"))
        cancelled = {"resolution": "cancelled", "reason": "Historic decision",
                     "source": self.source("2024-11-03 Decision cancelled")}
        for day in ("2024-11-03", "2024-11-23", "2024-11-25"):
            with self.subTest(day=day), self.assertRaises(storage.ConflictError):
                self.okr.resolve_criterion(*key, revision=approved["revision"], date=day, actor="ai",
                                           owner_confirmed=False, **cancelled)
        edited = self.okr.resolve_criterion(*key, revision=approved["revision"], date="2024-11-03", **cancelled)
        retry = self.okr.resolve_criterion(*key, revision=approved["revision"], date="2024-11-03", **cancelled)
        self.assertEqual(edited["revision"], retry["revision"])
        self.assertEqual(self.row("2024-11-20")["metrics"], [])
        current = self.row("2024-11-30")
        self.assertEqual(current["readiness"], "100")
        self.assertEqual(current["metrics"][0]["acceptedOn"], "2024-11-23")
        self.okr.resolve_criterion(*key, revision=edited["revision"], date="2024-11-23",
                                   resolution="measured", reason="Return to measurement")
        self.assertNotIn("acceptedOn", self.row("2024-11-30")["metrics"][0])

    def test_confirming_an_unchanged_ai_decision_protects_it_from_later_ai_edits(self) -> None:
        initial = self.criterion(kind="boolean")
        key = self.result, initial["criteria"][0]["id"]
        decision = {"resolution": "accepted_by_stakeholder", "date": "2024-11-23",
                    "reason": "Approved", "source": self.source("Approved")}
        ai = self.okr.resolve_criterion(*key, revision=initial["revision"], actor="ai",
                                        owner_confirmed=False, **decision)
        manual = self.okr.resolve_criterion(*key, revision=ai["revision"], **decision)
        self.assertNotEqual(ai["revision"], manual["revision"])
        self.assertEqual(manual["criteria"][0]["resolution"]["actor"], "manual")
        retry = self.okr.resolve_criterion(*key, revision=ai["revision"], **decision)
        self.assertEqual(retry["revision"], manual["revision"])
        with self.assertRaises(storage.ConflictError):
            self.okr.resolve_criterion(*key, revision=manual["revision"], actor="ai", owner_confirmed=False,
                                       resolution="cancelled", date="2024-11-24", source=self.source("Cancelled"))

    def test_explicit_milestones_of_work_and_kr_remain_available_when_cards_are_gone(self) -> None:
        groups = GanttGroups(self.root)
        key = self.plan, "key_result", self.result
        kr = groups.edit(*key, {"actor": "manual", "revision": groups.detail(*key)["revision"], "field": "latest",
                                "entryKind": "outcome", "text": "Result: signed off", "date": "2024-11-02"})
        chart = Gantt(self.root)
        task = self.task["id"]
        for text, entry_kind in (("Completed: calibrated", "outcome"), ("Run checks", "update")):
            chart.edit({"id": task, "actor": "manual", "revision": chart.detail(task)["revision"],
                        "field": "latest", "entryKind": entry_kind, "text": text, "date": "2024-11-03"})
        before = self.row()["cells"][1]["done"]
        self.assertEqual(before["text"], "Result: signed off\nCompleted: calibrated")
        self.assertEqual({ref["id"] for ref in before["sources"]}, {task, self.result})
        self.close()
        (self.root / kr["path"]).unlink()
        (self.root / self.task["path"]).unlink()
        self.assertEqual(self.row()["cells"][1]["done"], before)

    def test_local_day_at_closure_keeps_the_utc_instant_and_sameday_decisions(self) -> None:
        day = "2024-10-01"
        with patch("second_brain.planning.gantt_outcomes.date", wraps=date) as clock:
            clock.today.return_value = date.fromisoformat(day)
            set_outcome(self.root, self.plan, "result/" + self.result, mode="deadline", revision=self.revision(),
                        completed=day)
        instant = datetime(2024, 9, 30, 22, 30, tzinfo=timezone.utc)
        with patch("second_brain.planning.cycles.datetime") as clock:
            clock.now.return_value.isoformat.return_value = instant.isoformat(timespec="microseconds")
            clock.now.return_value.astimezone.return_value = datetime.fromisoformat(day + "T01:30:00+03:00")
            closed = self.close()
        self.assertEqual(datetime.fromisoformat(closed["closedAt"]), instant)
        self.assertEqual(self.report.view(self.plan, day)["readinessAsOf"], day)
        self.assertEqual(self.row(day)["outcome"]["completed"], day)
        with self.assertRaises(ValueError):
            self.row("2024-10-02")

    def test_legacy_nesting_does_not_hide_explicit_initiatives_and_details_stay_out(self) -> None:
        other = self.work.create_task_in_plan(self.plan, "Verify materials", due="2024-12-05")
        detail = self.work.create_task_in_plan(self.plan, "Internal check", due="2024-12-02")
        set_parent(self.work, self.plan, other["id"], self.task["id"], self.revision())
        kr = self.okr.create("Materials", objective_id=self.goal, task_ids=[other["id"]])
        set_parent(self.work, self.plan, detail["id"], other["id"], self.revision())
        rows = self.report.view(self.plan, "2024-11-20")["objectives"][0]["results"]
        self.assertEqual({r["id"]: r["cells"][2]["plan"]["text"] for r in rows},
                         {self.result: "Trial run", kr["id"]: "Verify materials"})

    def test_acceptance_reopening_and_cancellation_follow_the_reporting_day(self) -> None:
        added = self.criterion(kind="boolean")
        cid = added["criteria"][0]["id"]
        added = self.okr.observe_criterion(self.result, cid, revision=added["revision"], date="2024-10-29",
                                           value=False, source=self.source("2024-10-29 Threshold false"))
        proof = self.source("Approved")
        accepted = self.okr.resolve_criterion(self.result, cid, revision=added["revision"], date="2024-11-03",
                                              resolution="accepted_by_stakeholder", reason="Approved", source=proof)
        reopened = self.okr.resolve_criterion(self.result, cid, revision=accepted["revision"], date="2024-11-23",
                                              resolution="measured", reason="Additional run")
        self.okr.resolve_criterion(self.result, cid, revision=reopened["revision"], date="2024-12-01",
                                    resolution="cancelled", reason="Retired")
        self.assertNotIn("acceptedOn", self.row("2024-10-30")["metrics"][0])
        self.assertEqual(self.row()["metrics"][0]["acceptedOn"], "2024-11-03")
        self.assertNotIn("acceptedOn", self.row("2024-11-24")["metrics"][0])
        self.assertEqual(self.row("2024-12-01")["metrics"], [])
        draft = self.report.view(self.plan, "2024-11-18")
        saved = self.report.save(self.plan, draft["asOf"], draft["revision"])
        markdown = (self.root / saved["snapshots"][0]["path"]).read_text()
        self.assertIn("Threshold · Accepted on 2024-11-03", markdown)
        (self.root / proof["path"]).unlink()
        self.assertNotIn("acceptedOn", self.row()["metrics"][0])
        self.assertIsNone(self.row()["metrics"][0]["measurement"])
        self.assertIs(self.row("2024-10-30")["metrics"][0]["measurement"]["value"], False)
        frozen = self.report.view(self.plan, snapshot_id=saved["snapshotId"])
        self.assertEqual(frozen["objectives"], draft["objectives"])

    def test_previous_target_baseline_and_dynamic_checkpoints_survive_later_edits(self) -> None:
        row = self.criterion(kind="numeric", unit="runs", operator=">=", target=10)
        cid = row["criteria"][0]["id"]
        for day, value, baseline in (("2024-09-10", 2, False), ("2024-10-10", 3, True), ("2024-12-10", 4, True)):
            row = self.okr.observe_criterion(self.result, cid, revision=row["revision"], date=day, value=value,
                                             baseline=baseline, source=self.source(f"{day} number {value} runs"))
        point = self.work.create_task_in_plan(self.plan, "Threshold 1", kind="milestone", due="2024-12-16")
        set_metric(self.root, self.plan, self.result, cid, revision=self.revision(), owner="result",
                   points=[{"taskId": point["id"], "target": None}])
        self.okr.set_criterion_target(self.result, cid, operator=">=", target=20, revision=row["revision"])
        self.assertEqual(self.row("2024-09-15")["metrics"][0]["measurement"]["value"], "2")
        before = self.row()
        self.assertEqual(before["metrics"][0]["target"], "10")
        self.assertIsNone(before["metrics"][0]["measurement"])
        self.assertIn("≥ 10 runs", before["cells"][2]["plan"]["text"])
        self.assertEqual(self.row(date.today().isoformat())["metrics"][0]["target"], "20")
        self.close()
        self.assertEqual(self.row()["metrics"], before["metrics"])

    def test_later_move_does_not_remove_an_earlier_quarters_transfer(self) -> None:
        key = "result/" + self.result
        deadlines = Deadlines(self.root)
        for day, due in (("2024-10-02", "2024-12-01"), ("2024-10-09", "2025-01-15"), ("2024-11-05", "2025-04-04")):
            with patch("second_brain.planning.gantt_outcomes.date", wraps=date) as clock:
                clock.today.return_value = date.fromisoformat(day)
                set_outcome(self.root, self.plan, key, revision=self.revision(), mode="deadline", due=due, reason=day)
            with patch("second_brain.planning.plan_dates.datetime") as clock:
                clock.now.return_value.astimezone.return_value = datetime.fromisoformat(day + "T10:00:00+00:00")
                args = self.task["id"], due
                deadlines.apply(*args, deadlines.preview(*args)["revision"])
        move, = self.row()["cells"][2]["moves"]
        self.assertEqual((move["previousDue"], move["due"]), ("2024-12-01", "2025-01-15"))
        set_scope(self.root, self.plan, "key_result", self.result, "Agreed", self.revision())
        first, = self.report.view(self.plan, "2024-11-18")["transfers"]
        self.assertEqual((first["ownerKey"], first["objectiveId"], first["outcome"]["due"]),
                         (key, self.goal, "2025-01-15"))
        second, = self.report.view(self.plan, "2025-01-20")["transfers"]
        self.assertEqual(second["outcome"]["due"], "2025-04-04")

    def test_hidden_and_excluded_work_cannot_select_an_empty_default_quarter(self) -> None:
        today = date.today().isoformat()
        self.work.create_task_in_plan(self.plan, "Hidden detail", due=today, parent_id=self.task["id"],
                                      expected_revision=self.revision())
        task = self.work.create_task_in_plan(self.plan, "Excluded", due=today)
        self.okr.create("Independent", objective_id=self.goal, task_ids=[task["id"]])
        set_scope(self.root, self.plan, "task", task["id"], "Deferred", self.revision())
        report = self.report.view(self.plan)
        self.assertEqual(report["asOf"], "2024-12-01")
        self.assertNotIn("Hidden detail", str(report))
        self.assertNotIn("Excluded", str(report))

    def test_a_future_report_shows_plans_and_never_promotes_a_future_event_to_fact(self) -> None:
        year = date.today().year + 1
        future = f"{year}-01-09"
        task = self.task["id"]
        chart = Gantt(self.root)
        chart.edit({"id": task, "actor": "manual", "revision": chart.detail(task)["revision"],
                    "field": "latest", "text": "Result: future statement", "date": future})
        service = Deadlines(self.root)
        service.apply(task, future, service.preview(task, future)["revision"])
        row = self.row(f"{year}-02-01")
        self.assertTrue(all(c["done"] is None for c in row["cells"]))
        self.assertIn("Trial run", row["cells"][0]["plan"]["text"])
        self.assertNotIn("future statement", str(row))

    def test_legacy_deadline_is_stable_when_reopened_after_the_cycle_closed(self) -> None:
        change = {"before": "2024-11-29", "after": "2024-12-01", "revision": "b" * 64}
        state_store.write_domain(self.root, "task", self.task["id"], "dueHistory", [change])
        with patch("second_brain.planning.cycles.datetime") as clock:
            clock.now.return_value = datetime.fromisoformat("2024-11-18T12:00:00+00:00")
            self.close()
        day = self.report.view(self.plan)["readinessAsOf"]
        self.assertIn("Trial run", self.row(day)["cells"][2]["plan"]["text"])
        self.assertNotIn("moves", self.row(day)["cells"][1])

    def test_in_progress_work_remains_visible_in_the_forecast_quarter_without_becoming_a_move(self) -> None:
        forecast = f"{date.today().year + 1}-01-09"
        task = self.task["id"]
        Progress(self.root).set_readiness(task, value=50, date="2024-11-18", kind="fact", actor="manual",
                                          reason="Checked", revision=self.work.task(task)["revision"])
        service = Schedule(self.root)
        args = task, "forecast", forecast
        service.apply(*args, service.preview(*args, actor="manual")["revision"], actor="manual")
        current = self.row(date.today().isoformat())["cells"][(date.today().month - 1) % 3]
        self.assertEqual(current["ongoing"][0]["forecast"], forecast)
        projected = self.row(forecast)["cells"][0]
        self.assertNotIn("moves", projected)
        self.assertNotIn("ongoing", projected)
        self.assertEqual(projected["plan"]["text"], f"Trial run · Due 2024-12-01 · Forecast {forecast}")
        self.assertEqual(projected["plan"]["sources"][0]["field"], "forecast")

    def test_native_task_change_during_report_write_rejects_stale_edition_and_manual_edit(self) -> None:
        path = self.root / self.task["path"]
        original = path.read_bytes()
        for snapshot in (True, False):
            with self.subTest(snapshot=snapshot):
                path.write_bytes(original)
                draft = self.report.view(self.plan, "2024-11-18")
                before = self.revision()
                prepare = state_store.prepare_domains

                def concurrent_change(*args, **kwargs):
                    prepared = prepare(*args, **kwargs)
                    path.write_bytes(original.replace(b"Trial run", b"Retest"))
                    return prepared

                with patch.object(state_store, "prepare_domains", side_effect=concurrent_change):
                    with self.assertRaises(storage.ConflictError):
                        if snapshot:
                            self.report.save(self.plan, draft["asOf"], draft["revision"])
                        else:
                            cell = {"resultId": self.result, "month": "2024-12", "field": "plan", "text": "Check"}
                            self.report.edit(self.plan, draft["asOf"], draft["revision"], [cell], actor="manual")
                self.assertEqual(before, self.revision())
                self.assertEqual(self.report.view(self.plan, draft["asOf"])["snapshots"], [])
                self.assertEqual(list((self.root / "Reports/Gantt").glob("*.md")), [])
