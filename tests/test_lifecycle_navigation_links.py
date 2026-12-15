"""Lifecycle checks cover vault navigation pages and preserve local wiki destinations."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.vault import api as vault


class LifecycleNavigationTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")

    def test_navigation_pages_protect_targets_and_follow_rename(self) -> None:
        links = {
            "Home.md": "[read](Notes/Target.md#L1)",
            "Start-Here.md": "[[Notes/Target#L1|start]]",
            "Settings/Formats/Custom.md": "[[..%2F../Notes/Target.md|format]]",
            "Settings/Intake/Rules.md": "[check](../../Notes/Target.md)",
        }
        literal = "\r\n`[[Notes/Target]]`\r\n"
        for path, body in links.items():
            source = self.root / path
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes((body + literal).encode("utf-8-sig"))
        target = storage.read_record(storage.create(self.root, "note", "Target"))
        args = self.root, target["id"], target["revision"]
        refs = vault.find_references(self.root, target["id"])
        self.assertEqual([row["path"] for row in refs], sorted(links))
        for operation in (vault.delete_record, vault.archive_record):
            preview = operation(*args, dry_run=True)
            self.assertTrue(preview["blocked"])
            self.assertEqual(preview["references"], refs)
            with self.assertRaises(storage.ConflictError):
                operation(*args)
        preview = vault.rename_record(*args, "Moved", dry_run=True)
        self.assertEqual(set(preview["updatedLinks"]), set(links))
        for path, body in links.items():
            self.assertEqual((self.root / path).read_bytes(), (body + literal).encode("utf-8-sig"))
        result = vault.rename_record(*args, "Moved")
        self.assertEqual(result["updatedLinks"], preview["updatedLinks"])
        self.assertEqual(vault.find_references(self.root, target["id"]), refs)
        for path, body in links.items():
            expected = body.replace("Target", "Moved").replace("%2F", "/") + literal
            self.assertEqual((self.root / path).read_bytes(), expected.encode("utf-8-sig"))
        self.assertEqual(vault.check_vault(self.root, links=True)["status"], "ok")

    def test_template_links_are_detected_but_versioned_files_are_immutable(self) -> None:
        target = storage.read_record(storage.create(self.root, "note", "Target"))
        args = self.root, target["id"], target["revision"]
        path = "Settings/Templates/Reports/Example/v1.md"
        source = self.root / path
        source.parent.mkdir(parents=True)
        body = b"[[Notes/Target|quote]]"
        source.write_bytes(body)
        for operation in (vault.delete_record, vault.archive_record):
            preview = operation(*args, dry_run=True)
            self.assertTrue(preview["blocked"])
            self.assertEqual([row["path"] for row in preview["references"]], [path])
            with self.assertRaises(storage.ConflictError):
                operation(*args)
        preview = vault.rename_record(*args, "Moved", dry_run=True)
        self.assertEqual([row["path"] for row in preview["affectedLinks"]], [path])
        self.assertEqual(vault.rename_record(*args, "Moved")["updatedLinks"], [])
        self.assertEqual(source.read_bytes(), body)

    def test_archive_rebases_relative_wiki_links_but_keeps_self_links_and_literals(self) -> None:
        for index, title in enumerate(("ИТ-проекты", "Личное", "Парфюмерия")):
            with self.subTest(direction=title):
                direction = storage.read_record(storage.create(self.root, "direction", title))
                storage.create(self.root, "note", f"Other {index}", "## Heading", direction=direction["id"])
                local = f"[[./Other {index}#Heading|label]]"
                embedded = rf"![[../Notes/Other%20{index}.md#L1\|alias]]"
                untouched = f"[[Notes/Other {index}]] [[./Source {index}]] `{local}`"
                path = storage.create(self.root, "note", f"Source {index}", f"{local} {embedded} {untouched}",
                                      direction=direction["id"])
                record = storage.read_record(path)
                moved = vault.archive_record(self.root, record["id"], record["revision"])
                body = (self.root / moved["to"]).read_text(encoding="utf-8")
                self.assertIn(f"[[../../Notes/Other {index}#Heading|label]]", body)
                self.assertIn(rf"![[../../Notes/Other {index}.md#L1\|alias]]", body)
                self.assertIn(untouched, body)
        self.assertEqual(vault.check_vault(self.root, links=True)["status"], "ok")
