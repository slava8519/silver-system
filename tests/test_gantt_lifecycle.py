"""Plan-specific decisions and reports participate in the ordinary card lifecycle."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Cycles, Gantt, GanttReport, Planning, set_metric, set_outcome
from second_brain.vault import api as vault


class GanttLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault", language="en")
        self.work = Planning(self.root)
        self.report = GanttReport(self.root, legacy=True)
        self.plan = self.work.create_plan("Project delivery")["id"]
        direction = storage.read_record(storage.create(self.root, "direction", "Workshop"))["id"]
        okr = KeyResults(self.root)
        self.goal = okr.create_objective("Launch", plan_id=self.plan, direction=direction)["id"]
        self.result = okr.create("Quality", objective_id=self.goal, unit="sets", target=5)["id"]
        self.day = date.today().isoformat()
        self.state_path = state_store.state_path(self.root, "plan", self.plan)
        self.cell = {"resultId": self.result, "month": self.day[:7], "field": "done", "text": "Received"}

    def note(self, title: str) -> tuple[dict, dict]:
        path = storage.create(self.root, "note", title, "Received")
        card = storage.read_record(path)
        return card, {"path": path.relative_to(self.root).as_posix(), "line": card["body_start"]}

    def revision(self) -> str:
        return self.work.view(self.plan)["revision"]

    def reason(self, identifier: str) -> str:
        refs = vault.find_references(self.root, identifier)
        return next(r["reason"] for r in refs if r["id"] == self.plan)

    def test_outcome_sources_alone_block_unintended_archive_or_deletion(self) -> None:
        card, proof = self.note("Acceptance evidence")
        args = self.root, card["id"], card["revision"]
        set_outcome(self.root, self.plan, "objective/" + self.goal, mode="deadline", revision=self.revision(),
                    completed=self.day, sources=[proof])
        self.assertIn("state outcomeHistory", self.reason(self.goal))
        self.assertIn("source citation", self.reason(card["id"]))
        for action in (vault.delete_record, vault.archive_record):
            self.assertTrue(action(*args, dry_run=True)["blocked"])
            with self.assertRaises(storage.ConflictError):
                action(*args)
        self.assertTrue((self.root / proof["path"]).is_file())

    def test_plan_points_and_manual_report_references_are_discoverable_without_markdown(self) -> None:
        point = self.work.create_task_in_plan(self.plan, "Milestone", due=self.day, kind="milestone")
        set_metric(self.root, self.plan, self.result, "primary", owner="result",
                   points=[{"taskId": point["id"], "target": None}], revision=self.revision())
        self.assertIn("state metricBindings", self.reason(point["id"]))
        self.assertIn("state metricBindings", self.reason(self.result))
        card, proof = self.note("Report evidence")
        draft = self.report.view(self.plan, self.day)
        edited = self.report.edit(self.plan, self.day, draft["revision"], [{**self.cell, "sources": [proof]}],
                                  actor="manual")
        self.assertIn("source citation", self.reason(card["id"]))
        self.assertIn("state ganttReports", self.reason(self.result))
        self.report.save(self.plan, self.day, edited["revision"])
        self.assertIn("report evidence", self.reason(card["id"]))
        self.assertTrue(vault.delete_record(self.root, card["id"], card["revision"], dry_run=True)["blocked"])

    def test_atomic_rename_preserves_historical_payloads_and_renames_only_live_references(self) -> None:
        card, proof = self.note("Decision")
        args = self.root, card["id"], card["revision"], "Signed decision"
        set_outcome(self.root, self.plan, "result/" + self.result, mode="deadline", revision=self.revision(),
                    completed=self.day, sources=[proof])
        draft = self.report.view(self.plan, self.day)
        edited = self.report.edit(self.plan, self.day, draft["revision"], [{**self.cell, "sources": [proof]}],
                                  actor="ai")
        saved = self.report.save(self.plan, self.day, edited["revision"])
        report_path = self.root / saved["snapshots"][0]["path"]
        report_bytes = report_path.read_bytes()
        plan_state = self.state_path.read_bytes()
        preview = vault.rename_record(*args, dry_run=True)
        self.assertIn(self.state_path.relative_to(self.root).as_posix(), preview["updatedLinks"])
        original = storage.replace_bytes

        def fail_plan(path, before, after):
            if path == self.state_path:
                raise OSError("no space")
            return original(path, before, after)

        with patch.object(storage, "replace_bytes", side_effect=fail_plan), self.assertRaises(OSError):
            vault.rename_record(*args)
        self.assertTrue((self.root / proof["path"]).is_file())
        self.assertFalse((self.root / preview["to"]).exists())
        self.assertEqual(self.state_path.read_bytes(), plan_state)
        self.assertEqual(report_bytes, report_path.read_bytes())
        self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())
        renamed = vault.rename_record(*args)
        current = self.report.view(self.plan, self.day)
        self.assertEqual(current["planRevision"], self.revision())
        with self.assertRaises(storage.ConflictError):
            self.report.edit(self.plan, self.day, edited["revision"], [self.cell], actor="manual")
        state = state_store.read_state(self.root, "plan", self.plan)
        self.assertEqual(state["outcomeHistory"]["result/" + self.result][0]["sources"][0]["path"], renamed["to"])
        self.assertEqual(state["ganttReports"]["changes"][0]["sources"][0]["path"], renamed["to"])
        frozen = self.report.view(self.plan, snapshot_id=saved["snapshotId"])
        self.assertEqual(frozen["objectives"], saved["objectives"])
        self.assertEqual(report_bytes, report_path.read_bytes())
        self.assertEqual(vault.check_vault(self.root)["issues"]["total"], 0)

        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        chart = Gantt(self.root)
        old = chart.view(self.plan)["objectives"]
        self.assertIn("closed plan snapshot", self.reason(card["id"]))
        vault.rename_record(self.root, card["id"], renamed["revision"], "Final decision")
        self.assertEqual(old, chart.view(self.plan)["objectives"])
        self.assertEqual(frozen["objectives"], self.report.view(self.plan, snapshot_id=saved["snapshotId"])["objectives"])
        self.assertEqual(report_bytes, report_path.read_bytes())
