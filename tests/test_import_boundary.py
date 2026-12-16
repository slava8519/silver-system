"""Model-supplied paths must not grant an arbitrary local file read."""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from second_brain.core import storage
from second_brain.core.import_files import read_import
from second_brain.interfaces.cli import runner
from second_brain import mcp_server


class ImportBoundary(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "vault")
        self.drop = self.base / "drop"
        self.drop.mkdir()
        self.ext = self.drop / "approved.txt"
        self.ext.write_text("test")
        self.server = mcp_server.SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)
        scope = patch.dict(os.environ, SECOND_BRAIN_IMPORT_DIR=str(self.drop))
        scope.start()
        self.addCleanup(scope.stop)

    def capture(self, path):
        return self.server.call_tool("inbox_manage", dict(action="capture_file", file_path=str(path)),
                                     meta={"second-brain/approved": True})

    def test_only_the_operator_can_grant_a_direct_import_scope(self):
        with patch.dict(os.environ, SECOND_BRAIN_IMPORT_DIR=""):
            self.assertTrue(self.capture(self.ext)["isError"])
        other = self.base / "drop2"
        other.mkdir()
        payload = other / "units.json"
        payload.write_text('{"units":[]}')
        self.assertTrue(self.capture(payload)["isError"])
        args = dict(action="org_sync", payload_path=str(payload), dry_run=True)
        self.assertTrue(self.server.call_tool("people_manage", args)["isError"])
        with patch.dict(os.environ, SECOND_BRAIN_IMPORT_DIR=str(self.ext)):
            self.assertTrue(self.capture(self.ext)["isError"])
        with self.assertRaises(ValueError):
            self.server.tool_inbox_manage({"action": "capture_file", "file_path": str(payload)})
        with self.assertRaises(ValueError):
            self.server.tool_people_manage(args)
        self.assertFalse(self.capture(self.ext)["isError"])

    def test_protected_locations_blocked_before_opening_any_source(self):
        parser = runner.command_line()
        # Paths alone suffice. No private files are required by this test.
        with patch.dict(os.environ, SECOND_BRAIN_IMPORT_DIR=str(self.base)):
            for name in ("People/Placeholder.md", "Settings/Owner.md", "Settings/Preferences/rule.md",
                         "Archive/Inbox/old.md", "Notes/internal.md", ".second-brain/index.sqlite3"):
                source = self.root / name
                with self.subTest(name=name):
                    self.assertTrue(self.capture(source)["isError"])
                    for command in (["quick-capture", "--file"], ["inbox-file"]):
                        args = parser.parse_args(["--vault", str(self.root), *command, str(source)])
                        with self.assertRaisesRegex(ValueError, "импорта"):
                            runner.run(args)
            self.assertTrue(self.capture(self.drop / "People" / "Other.md")["isError"])
        self.assertEqual(list((self.root / "Inbox").iterdir()), [])

    def test_gateway_cannot_use_the_standalone_import_grant(self):
        with patch.object(self.server, "binding", Mock(restricted=False, current=lambda: True)):
            result = self.server.call_tool("inbox_manage", {"action": "capture_file", "file_path": str(self.ext)})
            self.assertTrue(result["isError"])
            self.assertIn("Gateway approval", result["content"][0]["text"])
        self.assertFalse(list((self.root / "Inbox").iterdir()))

    def test_link_aliases_limit_and_protected_gateway_home(self):
        alias = self.drop / "alias"
        alias.symlink_to(self.drop, target_is_directory=True)
        self.assertTrue(self.capture(alias / self.ext.name)["isError"])
        with self.assertRaisesRegex(ValueError, "лимит"):
            read_import(self.root, self.ext, 3)
        with patch.dict(os.environ, SECOND_BRAIN_GATEWAY_HOME=str(self.drop)):
            self.assertTrue(self.capture(self.ext)["isError"])
        duplicate = self.drop / "duplicate"
        os.link(self.ext, duplicate)
        self.assertTrue(self.capture(duplicate)["isError"])
        args = runner.command_line().parse_args(["--vault", str(self.root), "project-history-archive", "example",
                                                 "--reviewed-links", str(duplicate), "--as-of", "2026-02-01"])
        with self.assertRaisesRegex(ValueError, "импорта"):
            runner.run(args)
        self.assertEqual(list((self.root / "Inbox").iterdir()), [])
