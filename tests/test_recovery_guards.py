"""Reproduce interruptions and unsupported operations in disposable vaults."""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from xml.etree.ElementTree import ParseError
import zipfile
import zlib

from second_brain.catalog import api as catalog
from second_brain.core import storage
from second_brain.inbox.api import Batch, Capture, Inbox, archive_inbox, extract_inbox_text
from second_brain.interfaces.mcp.mcp_server import SecondBrainMCPServer, serve_stdio
from second_brain.search import api as search
from second_brain.vault import api as vault


class RecoveryGuards(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault", language="en")

    def interrupt_note(self):
        note = storage.create(self.root, "note", "Review", "Original")
        before = note.read_bytes()
        after = before.replace(b"Original", b"Uncommitted")
        journal = [{"path": note.relative_to(self.root).as_posix(), "before": before.decode(),
                    "afterHash": hashlib.sha256(after).hexdigest()}]
        storage.tx_journal(self.root).write_text(json.dumps(journal))
        note.write_bytes(after)
        return note, before

    def test_search_does_not_index_uncommitted_generation(self):
        search.rebuild(self.root)
        note, before = self.interrupt_note()
        for read in (search.search, search.unified_search):
            with self.assertRaises(storage.ConflictError):
                read(self.root, "Uncommitted")
        with self.assertRaises(storage.ConflictError):
            search.rebuild(self.root)
        self.assertTrue(storage.tx_journal(self.root).exists())
        with storage.write_lock(self.root):
            self.assertEqual(note.read_bytes(), before)
        self.assertFalse(search.unified_search(self.root, "Uncommitted"))
        self.assertTrue(search.unified_search(self.root, "Original"))

    def test_many_directions_do_not_overflow_sqlite_variable_limit(self):
        area = storage.read_record(storage.create(self.root, "direction", "IT"))
        storage.create(self.root, "note", "Design Alpha", "Selected search marker", direction=area["id"])
        storage.create(self.root, "note", "Design Beta", "Another search marker")
        search.rebuild(self.root)
        connect = sqlite3.connect

        def limited(*args, **kwargs):
            db = connect(*args, **kwargs)
            if hasattr(db, "setlimit"):
                db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 100)
            return db

        ids = [str(n) for n in range(1500)] + [area["id"]]
        with patch.object(sqlite3, "connect", limited):
            hits = search.unified_search(self.root, "search marker", directions=ids)
        self.assertEqual([hit["path"] for hit in hits], ["Notes/Design Alpha.md"])

    def test_catalogue_and_keynote_reject_linked_directories(self):
        linked = self.root / "Notes/Alias"
        linked.symlink_to(self.root / "Inbox", target_is_directory=True)
        with self.assertRaises(ValueError):
            catalog.record_path(self.root, "Notes/Alias/Note.md")
        for folder in ("Index", "QuickLook"):
            bundle = self.root / "Inbox" / (folder + ".key")
            bundle.mkdir()
            (bundle / folder).symlink_to(self.root / "Notes", target_is_directory=True)
            with self.assertRaises(ValueError):
                extract_inbox_text(self.root, "Inbox/" + bundle.name)

    def test_optional_yaml_fields_use_same_lines_as_parser(self):
        for separator in ("\u2028", "\u2029"):
            raw = ("---\ntype: project\nschema_version: 1\nid: test\ntitle: Title\n"
                   f"# unrelated{separator}comment\nstatus: [draft]\n---\n").encode()
            card, header = storage.parse_record("test.md", raw)
            with self.assertRaisesRegex(ValueError, "сложного поля"):
                storage.editable_scalar(card, header, "status")

    def test_manual_archivers_recover_before_writing(self):
        project = storage.create(self.root, "project", "Alpha", "## Журнал\n- 2021-01-01 — запись\n")
        key = storage.read_record(project)["id"]
        preview = vault.rotate(self.root, key, min_kept=0)
        note, before = self.interrupt_note()
        result = vault.rotate(self.root, key, min_kept=0, apply=preview["revision"])
        self.assertEqual(result["moved"], 1)
        self.assertEqual(note.read_bytes(), before)
        note, before = self.interrupt_note()
        archive_inbox(self.root, apply=False)
        self.assertTrue(storage.tx_journal(self.root).exists())
        archive_inbox(self.root, apply=True)
        self.assertEqual(note.read_bytes(), before)

    def test_capture_and_review_without_hard_links(self):
        direction = storage.read_record(storage.create(self.root, "direction", "IT"))["id"]
        with patch.object(os, "link", side_effect=OSError(errno.EXDEV, "hard links unavailable")):
            service = Capture(self.root)
            with patch("second_brain.inbox.inbox_activity.record_arrival", side_effect=OSError):
                with self.assertRaises(OSError):
                    service.save_file("lost.txt", b"candidate")
                self.assertFalse((self.root / "Inbox/lost.txt").exists())
            captured = service.save_file("work.txt", b"Review")
            add = {k: captured[k] for k in ("path", "revision")}
            Inbox(self.root).process({**add, "person": {"name": "Tester", "new": True},
                "facts": [{"kind": "fact", "visibility": "shared", "direction": direction,
                           "line": 1, "text": "Review"}]})
            self.assertEqual((self.root / "Archive/Inbox/work.txt").read_bytes(), b"Review")
            note = service.save_file("note.txt", b"Overview")
            saved = Batch(self.root).apply({"path": note["path"], "revision": note["revision"],
                                            "actions": [{"kind": "context", "line": 1, "quote": "Overview"}]})
            self.assertEqual((self.root / saved["source"]["path"]).read_bytes(), b"Overview")
            self.assertFalse((self.root / note["path"]).exists())

    def test_receipt_failure_rolls_back_shared_facts_and_new_original(self):
        direction = storage.read_record(storage.create(self.root, "direction", "IT"))["id"]
        inbox = Inbox(self.root)
        item = Capture(self.root).save_file("test.txt", b"Decision")
        data = {"path": item["path"], "revision": item["revision"], "person": {"name": "Tester", "new": True},
                "facts": [{"line": 1, "kind": "fact", "text": "Decision", "direction": direction,
                           "visibility": "shared"}]}
        replace = storage.replace_bytes

        def fail_receipt(target, before, after):
            if target == inbox.receipt(item["revision"]):
                raise OSError("no space")
            replace(target, before, after)

        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        people = server.call_tool("people_read", {"action": "list"})
        self.assertFalse(people["isError"])
        with patch.object(storage, "replace_bytes", fail_receipt), self.assertRaises(OSError):
            inbox.process(data)
        self.assertFalse(storage.tx_journal(self.root).exists())
        self.assertEqual(server.call_tool("people_read", {"action": "list"}), people)
        self.assertFalse(inbox.original_path(item["revision"], ".txt").exists())
        self.assertEqual((self.root / item["path"]).read_bytes(), b"Decision")
        self.assertEqual(inbox.process(data), inbox.process(data))

    def test_immutable_original_cannot_be_replaced_or_deleted_by_a_transaction(self):
        data = b"Original"
        original = Inbox(self.root).original_path(hashlib.sha256(data).hexdigest(), ".md")
        with storage.write_lock(self.root):
            with self.assertRaises(ValueError):
                storage.publish_transaction(self.root, [(original, None, b"unexpected")])
            storage.publish_transaction(self.root, [(original, None, data)])
            for after in (b"other", None):
                with self.assertRaises(ValueError):
                    storage.publish_transaction(self.root, [(original, data, after)])
        self.assertEqual(original.read_bytes(), data)

    def test_case_rename_recovers_original_spelling_and_links_before_commit(self):
        note = storage.create(self.root, "note", "Review", "Summary")
        ref = storage.create(self.root, "note", "Index", "[Review](Review.md)")
        before = note.read_bytes(), ref.read_bytes()
        record = storage.read_record(note)
        unlink = Path.unlink
        interrupted = False

        def fail_commit(path, *args, **kwargs):
            nonlocal interrupted
            if path == storage.tx_journal(self.root) and not interrupted:
                interrupted = True
                self.assertIn("review.md", os.listdir(note.parent))
                raise OSError("interrupted")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", fail_commit), self.assertRaisesRegex(OSError, "interrupted"):
            vault.rename_record(self.root, record["id"], record["revision"], "review")
        self.assertIn("Review.md", os.listdir(note.parent))
        self.assertNotIn("review.md", os.listdir(note.parent))
        self.assertEqual((note.read_bytes(), ref.read_bytes()), before)
        self.assertFalse(storage.tx_journal(self.root).exists())

    def test_file_and_directory_sync_on_publication(self):
        seen = set()
        sync = os.fsync

        def observe(fd):
            seen.add(stat.S_IFMT(os.fstat(fd).st_mode))
            sync(fd)

        with patch.object(os, "fsync", observe):
            note = storage.create(self.root, "note", "Review")
            storage.replace_bytes(note, note.read_bytes(), note.read_bytes() + b"\n")
        self.assertIn(stat.S_IFREG, seen)
        if os.name != "nt":
            self.assertIn(stat.S_IFDIR, seen)

    def test_extraction_errors_leave_no_sidecar(self):
        (self.root / "Inbox/test.docx").write_bytes(b"fixture")
        for error in (ParseError("xml"), zipfile.BadZipFile(), zlib.error(), subprocess.TimeoutExpired("ocr", 1)):
            with self.subTest(error=type(error)), patch("second_brain.inbox.extract_text.run_extractor", side_effect=error):
                with self.assertRaises(ValueError):
                    extract_inbox_text(self.root, "Inbox/test.docx")
        self.assertEqual([p.name for p in (self.root / "Inbox").iterdir()], ["test.docx"])

    def test_stdio_recovers_from_extractor_resource_and_internal_errors(self):
        with zipfile.ZipFile(self.root / "Inbox/test.docx", "w") as archive:
            archive.writestr("word/document.xml", b"<broken>")
        requests = [
            ("tools/call", {"name": "inbox_manage", "arguments": {"action": "extract_text", "path": "Inbox/test.docx"}}),
            ("resources/read", {"uri": "vault://overview"}),
            ("resources/read", {"uri": "vault://attention"}),
            ("ping", {}),
        ]
        lines = [json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
                 for i, (method, params) in enumerate(requests)]
        out = io.StringIO()
        with patch.object(SecondBrainMCPServer, "tool_vault_overview",
                          side_effect=[sqlite3.Error("hidden"), RuntimeError("hidden")]):
            serve_stdio(self.root, stdin=io.StringIO("\n".join(lines)), stdout=out)
        self.assertNotIn("hidden", out.getvalue())
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [0, 1, 2, 3])
        self.assertTrue(replies[0]["result"]["isError"])
        self.assertEqual([r["error"]["code"] for r in replies[1:3]], [-32603, -32603])
        self.assertEqual(replies[-1]["result"], {})
