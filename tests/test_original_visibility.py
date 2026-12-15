"""Public search and agent excerpts must apply the same source-line visibility."""

from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from second_brain.core import evidence, storage
from second_brain.planning.api import Planning, Gantt
from second_brain.inbox.api import Batch, Inbox
from second_brain.interfaces.mcp.mcp_inbox_tools import tool_inbox_manage
from second_brain.interfaces.mcp.mcp_vault_tools import tool_read_lines, verify_path_citation
from second_brain.search import api as search


class OriginalVisibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize((Path(tmp.name) / "Vault").resolve())
        self.path = "Inbox/review.md"
        self.secret = "HiddenOrchid"
        self.raw = f"## {self.secret}\r\nPublic release\r\n".encode("utf-8-sig")
        self.sid = hashlib.sha256(self.raw).hexdigest()
        self.original = f"Sources/Originals/{self.sid}.md"
        self.twin = "Sources/Originals/import/copy.md"
        (self.root / self.twin).parent.mkdir()
        for path in (self.path, self.twin):
            (self.root / path).write_bytes(self.raw)

    def process_person(self):
        direction = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        Inbox(self.root).process({
            "path": self.path, "revision": self.sid, "person": {"name": "Tester", "new": True},
            "facts": [
                {"kind": "observation", "visibility": "personal", "direction": direction, "line": 1, "text": self.secret},
                {"kind": "fact", "visibility": "shared", "direction": direction, "line": 2, "text": "Public release"},
            ],
        })

    def test_task_cannot_publish_private_manual_evidence_by_direct_link(self):
        self.process_person()
        gantt = Gantt(self.root)
        task = Planning(self.root).create_task("Сверить")
        item = {"id": task["id"], "field": "brief", "revision": gantt.detail(task["id"])["revision"],
                "actor": "ai", "text": "Результат сверки"}
        for path in (self.original, self.twin):
            for quote in ({}, {"quote": "Orchid"}):
                with self.subTest(path=path, quote=quote), self.assertRaisesRegex(storage.ConflictError, "Личн"):
                    gantt.edit({**item, "sources": [{"path": path, "line": 1, **quote}]})
        result = gantt.edit({**item, "sources": [{"path": self.original, "line": 2}]})
        self.assertNotIn(self.secret, str(result))
        self.assertEqual(result["brief"]["sources"][0]["quote"], "Public release")

    def test_direct_evidence_on_mixed_line_requires_disjoint_quote(self):
        raw = f"Public release. {self.secret}".encode()
        digest = hashlib.sha256(raw).hexdigest()
        (self.root / self.path).write_bytes(raw)
        Batch(self.root).apply({
            "path": self.path, "revision": digest,
            "actions": [{"kind": "context", "line": 1, "quote": self.secret, "personal": True}],
        })
        ref = {"path": f"Sources/Originals/{digest}.md", "line": 1}
        cache = {}
        for quote in ({}, {"quote": "Orchid"}):
            with self.assertRaisesRegex(storage.ConflictError, "Личн"):
                evidence.verify_source_line(self.root, {**ref, **quote}, records=cache, allow_originals=True)
        verified, _ = evidence.verify_source_line(
            self.root, {**ref, "quote": "Public release"}, records=cache, allow_originals=True)
        self.assertEqual(verified["quote"], "Public release")

    def test_person_fact_still_protects_direct_writes_without_its_receipt(self):
        self.process_person()
        (self.root / f"Sources/Processed/{self.sid}.md").unlink()
        for indexed in (False, True):
            if indexed:
                search.rebuild(self.root)
            task = Planning(self.root).create_task(f"Card {indexed}")
            gantt = Gantt(self.root)
            with self.assertRaisesRegex(storage.ConflictError, "Личн"):
                gantt.edit({"id": task["id"], "field": "brief", "revision": gantt.detail(task["id"])["revision"],
                            "actor": "ai", "text": "Result", "sources": [{"path": self.twin, "line": 1}]})

    def test_mask_source_and_copies_in_cold_and_warm_reads(self):
        self.process_person()
        for indexed in (False, True):
            if indexed:
                search.rebuild(self.root)
            for path in (self.original, self.twin):
                with self.subTest(path=path, indexed=indexed):
                    self.assertEqual(search.read_lines(self.root, path, 2, 2)["text"], "Public release")
                    result = tool_read_lines(self.root, {"path": path, "start": 1, "end": 2}, lang="en")
                    self.assertNotIn(self.secret, str(result))
                    self.assertIn("2: Public release", result["text"])
                    self.assertFalse(verify_path_citation(self.root, 0, {"path": path, "line": 1}, lang="en")["available"])
            data = tool_inbox_manage(self.root, {"action": "original", "source_id": self.sid}, lang="en")
            self.assertNotIn(self.secret, str(data))
            self.assertIn("Public release", str(data))

    def test_private_heading_cannot_survive_as_context_of_public_line(self):
        self.assertTrue(search.unified_search(self.root, self.secret))
        self.process_person()
        self.assertEqual(search.unified_search(self.root, self.secret), [])
        self.assertTrue(search.unified_search(self.root, "release", scopes=["original"]))
        self.assertNotIn(self.secret.encode(), (self.root / ".second-brain/search.sqlite3").read_bytes())

    def test_review_visibility_changes_invalidate_unchanged_copies_without_person_card(self):
        self.assertTrue(search.unified_search(self.root, self.secret, path=self.twin))
        Batch(self.root).apply({
            "path": self.path, "revision": self.sid,
            "actions": [
                {"kind": "context", "line": 1, "quote": self.secret, "personal": True},
                {"kind": "context", "line": 2, "quote": "Public release"},
            ],
        })
        for indexed in (False, True):
            if indexed:
                search.rebuild(self.root)
            self.assertEqual(search.unified_search(self.root, self.secret, include_snapshots=True), [])
            self.assertTrue(search.unified_search(self.root, "release"))
            with self.assertRaises(ValueError):
                search.read_lines(self.root, self.twin, 1, 1)

    def test_changed_original_must_not_appear_as_an_unreviewed_different_document(self):
        self.process_person()
        self.assertEqual(search.unified_search(self.root, self.secret), [])
        path = self.root / self.original
        path.write_bytes(b"Changed\n" + self.raw)
        with self.assertRaises(storage.ConflictError):
            search.read_lines(self.root, self.original, 2, 2)
        self.assertEqual(search.unified_search(self.root, self.secret), [])
        path.write_bytes(self.raw)
        self.assertEqual(search.read_lines(self.root, self.original, 2, 2)["text"], "Public release")
