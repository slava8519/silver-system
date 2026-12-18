"""A clean check covers the same plan state as the report and Gantt readers."""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import state_store, storage
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Cycles, Gantt, Planning, GanttReport, set_outcome
from second_brain.vault.api import check_vault


class GanttIntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.plan = Planning(self.root).create_plan("Garden")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "Home"))["id"]
        keys = KeyResults(self.root)
        obj = keys.create_objective("Planting", plan_id=self.plan, direction=area)["id"]
        self.kr = keys.create("Prepare soil", objective_id=obj)["id"]
        self.reports = GanttReport(self.root, legacy=True)
        self.day = "2024-06-02"

    def codes(self):
        return [r["code"] for r in check_vault(self.root)["issues"]["items"]]

    def test_check_detects_missing_or_modified_frozen_markdown(self):
        view = self.reports.view(self.plan, self.day)
        saved = self.reports.save(self.plan, self.day, view["revision"])
        path = self.root / saved["snapshots"][0]["path"]
        self.assertEqual(self.codes(), [])
        path.write_text("changed")
        self.assertIn("gantt.snapshot", self.codes())
        path.unlink()
        self.assertIn("gantt.snapshot", self.codes())

    def test_only_live_edited_cells_and_outcomes_resolve_current_notes(self):
        self.day = date.today().isoformat()
        text = "Planned start 2024-01-15. Planting completed on time."
        note = storage.create(self.root, "note", "Review", text)
        refs = [{"path": note.relative_to(self.root).as_posix(), "quote": text,
                 "line": storage.read_record(note)["body_start"]}]
        view = self.reports.view(self.plan, self.day)
        set_outcome(self.root, self.plan, "result/" + self.kr, mode="deadline",
                    revision=view["planRevision"], start="2024-01-15", confirmed_on_time=True, actor="ai", sources=refs)
        view = self.reports.view(self.plan, self.day)
        cell = {"resultId": self.kr, "month": self.day[:7], "field": "done", "text": text, "sources": refs}
        edited = self.reports.edit(self.plan, self.day, view["revision"], [cell], actor="ai")
        saved = self.reports.save(self.plan, self.day, edited["revision"])
        revision = self.reports.view(self.plan, self.day)["revision"]
        self.assertEqual(self.codes(), [])

        def readiness():
            return next(row["readiness"] for row in Gantt(self.root).view(self.plan)["tree"]
                        if row["key"] == "result/" + self.kr)

        self.assertEqual(readiness(), "100")
        note.write_text(note.read_text().replace(text, "Revised statement."))
        self.assertIn("gantt.source_unavailable", self.codes())
        kr = Gantt(self.root).view(self.plan)["objectives"][0]["results"][0]
        self.assertIsNone(kr["outcome"]["start"])
        self.assertEqual(kr["outcome"]["history"][-1]["start"], "2024-01-15")
        self.assertFalse(kr["outcome"]["confirmedOnTime"])
        self.assertTrue(kr["outcome"]["history"][-1]["confirmedOnTime"])
        self.assertNotEqual(readiness(), "100")
        draft = self.reports.view(self.plan, self.day)["objectives"][0]["results"][0]
        self.assertFalse(draft["outcome"]["confirmedOnTime"])
        self.assertFalse(any(c["done"]["text"] for c in draft["cells"] if c["done"]))
        with self.assertRaises(storage.ConflictError):
            self.reports.save(self.plan, self.day, revision)
        frozen = self.reports.view(self.plan, snapshot_id=saved["snapshotId"])["objectives"][0]["results"][0]
        self.assertEqual(frozen["outcome"]["start"], "2024-01-15")
        self.assertTrue(frozen["outcome"]["confirmedOnTime"])
        self.assertIn(text, [c["done"]["text"] for c in frozen["cells"] if c["done"]])
        note.write_text(note.read_text().replace("Revised statement.", text))
        self.assertEqual(self.reports.view(self.plan, self.day)["revision"], revision)

    def test_closure_seals_the_availability_of_each_draft_source(self):
        day = date.today().isoformat()
        text = "Planting completed on time."
        note = storage.create(self.root, "note", "Review", text)
        refs = [{"path": note.relative_to(self.root).as_posix(), "quote": text,
                 "line": storage.read_record(note)["body_start"]}]
        before = self.reports.view(self.plan, day)
        cell = {"resultId": self.kr, "month": day[:7], "field": "done", "text": text, "sources": refs}
        self.reports.edit(self.plan, day, before["revision"], [cell], actor="ai")
        cycle = Cycles(self.root)
        preview = cycle.preview(self.plan)
        note.write_text(note.read_text().replace(text, "Revised statement."))
        with self.assertRaises(storage.ConflictError):
            cycle.close(self.plan, preview["revision"])
        cycle.close(self.plan, cycle.preview(self.plan)["revision"])
        note.write_text(note.read_text().replace("Revised statement.", text))
        closed = self.reports.view(self.plan, day)["objectives"][0]["results"][0]
        edited, = [c["done"] for c in closed["cells"] if c.get("done") and c["done"]["edited"]]
        self.assertEqual(edited["text"], "")
        self.assertTrue(edited["sources"][0]["unavailable"])

    def test_bad_state_in_each_new_domain_is_reported(self):
        for key in ("metricBindings", "outcomeHistory", "ganttReports"):
            with self.subTest(key=key):
                before = state_store.read_state(self.root, "plan", self.plan) or {}
                state_store.write_domain(self.root, "plan", self.plan, key, "invalid")
                self.assertIn("record.structure", self.codes())
                state_store.write_domain(self.root, "plan", self.plan, key, before.get(
                    key, {"metricBindings": [], "outcomeHistory": {}, "ganttReports": {"changes": [], "snapshots": []}}[key]))
                self.assertEqual(self.codes(), [])
