"""Integrity, versioning and dependency checks across report formats."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.reports import api as reports
from second_brain.vault import api as vault

if __package__:
    from .state_test_helpers import delete_state
else:
    from state_test_helpers import delete_state


class ReportIntegrity(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        for title in ("ИТ-проекты", "Личное", "Парфюмерия"):
            storage.create(self.root, "direction", title)
        self.path = storage.create(self.root, "note", "Sample", "First observation.\nSecond observation.\n")
        self.note = storage.read_record(self.path)
        self.args = dict(title="Review", body="A conclusion.", template_id="free-report", template_version=1,
                         request_id="first", draft=True, draft_attempt="a",
                         sources=[{"path": "Notes/Sample.md", "line": self.note["body_start"]}])

    def save(self, **kw):
        return reports.save_issue(self.root, **{**self.args, **kw})

    def test_no_partial_first_write_and_exact_replay(self):
        replace = storage.replace_bytes

        def fail(path, before, after):
            if path.parent.name == "reports":
                raise OSError("no space")
            replace(path, before, after)

        with patch.object(storage, "replace_bytes", fail), self.assertRaises(OSError):
            self.save()
        self.assertEqual(reports.list_issues(self.root)["total"], 0)
        self.assertFalse(storage.tx_journal(self.root).exists())
        first = self.save()
        replay = self.save()
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["sources"], first["sources"])
        self.assertTrue(replay["sources"][0]["available"])
        self.assertEqual(replay["revision"], reports.issue_request(self.root, "first")["revision"])

    def test_external_change_and_lost_json_block_writes_even_with_fresh_revision(self):
        issue = self.save()
        path = state_store.state_path(self.root, "report_issue", issue["id"])
        original = path.read_bytes()
        modified = json.loads(original)
        modified["sources"][0]["claim"] = "Unconfirmed"
        for state in (None, json.dumps(modified).encode()):
            with self.subTest(missing=state is None):
                if state is None:
                    path.unlink()
                else:
                    path.write_bytes(state)
                shown = reports.get_issue(self.root, issue["id"])
                self.assertNotEqual(shown["revision"], issue["revision"])
                self.assertIn("evidenceWarning", shown)
                self.assertFalse(reports.issue_request(self.root, "first")["canRevise"])
                with self.assertRaises(storage.ConflictError):
                    self.save()
                for rev in (shown["revision"], issue["revision"]):
                    with self.assertRaises(storage.ConflictError):
                        reports.finalize_issue(self.root, issue["id"], revision=rev)
                    with self.assertRaises(storage.ConflictError):
                        reports.edit_issue(self.root, issue["id"], revision=rev, body="Changed")
                self.assertGreater(vault.check_vault(self.root)["issues"]["total"], 0)
                self.assertEqual(path.read_bytes() if path.exists() else None, state)
        path.write_bytes(original)
        self.assertEqual(vault.check_vault(self.root)["status"], "ok")

    def test_delete_and_archive_detect_report_evidence_after_rename(self):
        issue = self.save()
        note = self.note
        for renamed in (False, True):
            if renamed:
                self.path.rename(self.root / "Notes/Renamed.md")
            for operation in (vault.delete_record, vault.archive_record):
                args = self.root, note["id"], note["revision"]
                preview = operation(*args, dry_run=True)
                self.assertTrue(preview["blocked"])
                self.assertIn(issue["path"], [ref["path"] for ref in preview["references"]])
                with self.assertRaises(storage.ConflictError):
                    operation(*args)
        self.assertTrue(reports.read_issue_source(self.root, issue["id"], 0)["available"])

    def test_diagnostics_cover_missing_nested_original_and_empty_reports(self):
        original = self.root / "Sources/Originals/Samples/snapshot.md"
        original.parent.mkdir(parents=True)
        original.write_text("Secret sample.\nSecond observation.")
        sources = [{"path": original.relative_to(self.root).as_posix(), "line": line} for line in (1, 2)]
        self.save(sources=sources)
        empty = self.save(request_id="empty", sources=[])
        self.assertFalse(state_store.state_path(self.root, "report_issue", empty["id"]).exists())
        stats = vault.check_vault(self.root)
        self.assertEqual(stats["status"], "ok")
        self.assertEqual(stats["checked"]["reportSources"], 2)
        self.assertEqual(stats["checked"]["reportEmpty"], 1)
        original.unlink()
        stats = vault.check_vault(self.root)
        self.assertEqual(stats["checked"]["unavailableReportSources"], 2)
        self.assertEqual(stats["issues"]["total"], 2)
        self.assertNotIn("Secret sample.", str(stats))

    def test_markdown_links_alone_block_deletion(self):
        self.save(sources=[], body="See [proof](../Notes/Sample.md).")
        result = vault.delete_record(self.root, self.note["id"], self.note["revision"], dry_run=True)
        self.assertTrue(result["blocked"])

    def test_legacy_ambiguous_evidence_is_never_assumed_empty(self):
        issue = self.save()
        path = self.root / issue["path"]
        data = path.read_bytes()
        legacy = b"".join(line for line in data.splitlines(True) if not line.startswith(b"evidence_hash:"))
        path.write_bytes(legacy)
        delete_state(self.root, "report_issue", issue["id"])
        shown = reports.get_issue(self.root, issue["id"])
        self.assertIn("evidenceWarning", shown)
        with self.assertRaises(storage.ConflictError):
            reports.finalize_issue(self.root, issue["id"], revision=shown["revision"])
        self.assertEqual(legacy, path.read_bytes())
