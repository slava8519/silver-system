"""Unknown or partial counters must never masquerade as an empty queue."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.inbox.api import Batch, Capture
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import GanttFeedback, Planning
from second_brain.vault.api import overview_attention


class PartialAttentionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.planning = Planning(self.root)
        self.dirs = [storage.read_record(storage.create(self.root, "direction", d))["id"]
                     for d in ("ИТ-проекты", "Личное", "Парфюмерия")]
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        self.due = self.planning.create_task("Не потерять", direction=self.dirs[0], due=yesterday)
        self.done = self.planning.create_task("Уже выполнена", direction=self.dirs[1], due=yesterday)
        path = self.root / self.done["path"]
        _, _, task, header = self.planning.find("task", self.done["id"])
        path.write_bytes(storage.patch_header(header, task, {"completed": yesterday}) + task["body"].encode())
        self.duplicate = path.with_name("copy.md")

    def test_duplicate_completed_task_preserves_overdue_and_other_pending_rows(self):
        self.duplicate.write_bytes((self.root / self.done["path"]).read_bytes())
        packet = SecondBrainMCPServer(self.root).call_tool("vault_overview", {"mode": "attention"})["structuredContent"]
        self.assertFalse(packet["complete"])
        self.assertEqual(packet["conflictingTaskIds"], [self.done["id"]])
        self.assertEqual(packet["overdueCount"], 1)
        self.assertEqual([t["id"] for t in packet["upcoming"]], [self.due["id"]])
        self.assertIn("overdueCount", packet["incompleteFields"])
        self.assertIn("ganttFeedback", packet["incompleteFields"])
        self.assertEqual(packet["ganttFeedback"], 1)
        self.assertNotIn(self.done["title"], str(packet))
        self.duplicate.unlink()
        recovered = overview_attention(self.root)
        self.assertTrue(recovered["complete"])
        self.assertEqual(recovered["incompleteFields"], [])
        self.assertEqual(recovered["overdueCount"], 1)

    def test_bad_state_revision_only_skips_affected_task_for_tolerant_reads(self):
        original = state_store.apply_revision

        def fail_one(root, record, **kwargs):
            if record["id"] == self.done["id"]:
                raise OSError("private detail")
            return original(root, record, **kwargs)

        with patch.object(state_store, "apply_revision", side_effect=fail_one):
            with self.assertRaises(OSError):
                list(self.planning.entries("task"))
            result = overview_attention(self.root)
        self.assertFalse(result["complete"])
        self.assertIn("ganttFeedback", result["incompleteFields"])
        self.assertIn("upcoming", result["incompleteFields"])
        self.assertEqual(result["overdueCount"], 1)
        self.assertEqual(result["ganttFeedback"], 1)
        self.assertNotIn("private detail", str(result))
        self.assertTrue(overview_attention(self.root)["complete"])

    def test_unavailable_fields_are_separate_and_private(self):
        Capture(self.root).save_text("Содержание", "Входящее")
        for field in ("triage", "pending"):
            with patch.object(Batch, field, side_effect=ValueError("private detail")):
                result = overview_attention(self.root)
                missing = "inboxQuestions" if field == "triage" else "inboxNew"
                self.assertEqual(result["incompleteFields"], [missing])
                self.assertIsNone(result[missing])
                self.assertEqual(result["inboxNew" if field == "triage" else "inboxQuestions"], 1 if field == "triage" else 0)
                self.assertNotIn("private detail", str(result))
                self.assertEqual(result["overdueCount"], 1)
        with patch.object(GanttFeedback, "pending", side_effect=OSError("private detail")):
            result = overview_attention(self.root)
            self.assertIn("ganttFeedback", result["incompleteFields"])
            self.assertIsNone(result["ganttFeedback"])
            self.assertEqual(result["overdueCount"], 1)
            self.assertNotIn("private detail", str(result))
        self.assertTrue(overview_attention(self.root)["complete"])
