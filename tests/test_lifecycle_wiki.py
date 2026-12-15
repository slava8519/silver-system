"""Explicit wiki references must protect a card without guessing from a bare title."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.interfaces.mcp.mcp_record_tools import tool_record_lifecycle
from second_brain.interfaces.mcp.mcp_vault_tools import tool_vault_inspect
from second_brain.vault import api as vault


class WikiReferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")

    def test_read_only_previews_require_revision_and_cannot_apply(self) -> None:
        for index, title in enumerate(("ИТ-проекты", "Личное", "Парфюмерия")):
            with self.subTest(direction=title):
                direction = storage.read_record(storage.create(self.root, "direction", title))
                path = storage.create(self.root, "note", f"Target {index}", direction=direction["id"])
                record = storage.read_record(path)
                source = storage.create(self.root, "note", f"Ref {index}", f"[[Notes/{path.stem}]]",
                                        direction=direction["id"])
                before = path.read_bytes(), source.read_bytes()
                for action in ("rename", "delete"):
                    params = dict(action=action, id=record["id"], revision=record["revision"])
                    if action == "rename":
                        params["new_title"] = f"Updated {index}"
                    args = dict(params, action=action + "_preview")
                    expected = tool_record_lifecycle(self.root, dict(params, dry_run=True))
                    preview = tool_vault_inspect(self.root, args, default_lang=None, effective_lang="ru")
                    self.assertEqual(preview, expected)
                    self.assertTrue(expected["dryRun"])
                    self.assertLess(len(json.dumps(preview).encode()), 2048)
                    if action == "delete":
                        self.assertTrue(expected["blocked"])
                    else:
                        self.assertEqual(expected["updatedLinks"], [source.relative_to(self.root).as_posix()])
                        self.assertFalse((self.root / expected["to"]).exists())
                    for invalid in (dict(args, dry_run=False), dict(args, force=True), dict(args, snapshot="new"),
                                    {k: v for k, v in args.items() if k != "revision"}):
                        with self.assertRaises(ValueError):
                            tool_vault_inspect(self.root, invalid, default_lang=None, effective_lang="ru")
                    with self.assertRaises(storage.ConflictError):
                        tool_vault_inspect(self.root, dict(args, revision="a" * 64), default_lang=None,
                                           effective_lang="ru")
                    self.assertEqual((path.read_bytes(), source.read_bytes()), before)

    def test_explicit_links_block_archive_and_delete_in_all_directions_without_writes(self) -> None:
        for index, title in enumerate(("ИТ-проекты", "Личное", "Парфюмерия")):
            with self.subTest(direction=title):
                direction = storage.read_record(storage.create(self.root, "direction", title))
                path = storage.create(self.root, "note", f"Record {index}", direction=direction["id"])
                record = storage.read_record(path)
                link = f"[[Notes/{path.stem}#Heading|label]]"
                source = storage.create(self.root, "note", f"Index {index}", link, direction=direction["id"])
                args = {"action": "find_references", "id": record["id"]}
                baseline = tool_record_lifecycle(self.root, args)
                # Repeated links and longer labels must not increase the agent's read budget.
                long_link = link.replace("label", "detail" * 20)
                source.write_text(source.read_text(encoding="utf-8") + "\n" + long_link * 100, encoding="utf-8")
                before = path.read_bytes(), source.read_bytes()
                with patch.object(storage, "publish_transaction", wraps=storage.publish_transaction) as publish:
                    refs = tool_vault_inspect(self.root, args, default_lang=None, effective_lang="ru")
                    self.assertEqual(len(refs), 1)
                    self.assertEqual((refs[0]["path"], refs[0]["reason"]), (f"Notes/Index {index}.md", "wiki link"))
                    receipt = tool_record_lifecycle(self.root, args)
                    self.assertEqual(receipt, {"id": record["id"], "references": refs, "total": 1})
                    self.assertEqual(receipt, baseline)
                    self.assertLess(len(json.dumps(receipt).encode()), 512)
                    for action in ("archive", "delete"):
                        params = dict(args, action=action, revision=record["revision"])
                        preview = tool_record_lifecycle(self.root, dict(params, dry_run=True))
                        self.assertTrue(preview["blocked"])
                        self.assertEqual(preview["references"], refs)
                        with self.assertRaises(storage.ConflictError):
                            tool_record_lifecycle(self.root, params)
                        self.assertEqual((path.read_bytes(), source.read_bytes()), before)
                    publish.assert_not_called()

    def test_local_and_vault_paths_preserve_extension_anchor_alias_and_table_escape(self) -> None:
        target = storage.read_record(storage.create(self.root, "note", "Sample 1.2"))
        links = {
            "Notes/Local.md": "[[./Sample 1.2#Heading|label]]",
            "Projects/Other.md": "![[../Notes/Sample%201.2.md#^row]]",
            "Notes/Table.md": r"| [[Notes/Sample 1.2\|label]] |",
        }
        for path, body in links.items():
            (self.root / path).write_text(body, encoding="utf-8")
        args = (self.root, target["id"], target["revision"], "Updated")
        refs = vault.find_references(self.root, target["id"])
        self.assertEqual([r["path"] for r in refs], sorted(links))
        preview = vault.rename_record(*args, dry_run=True)
        self.assertEqual(set(preview["updatedLinks"]), set(links))
        for path, body in links.items():
            self.assertEqual((self.root / path).read_text(encoding="utf-8"), body)
        renamed = vault.rename_record(*args)
        self.assertEqual(renamed["revision"], storage.read_record(self.root / renamed["to"])["revision"])
        self.assertEqual(vault.find_references(self.root, target["id"]), refs)
        for path, body in links.items():
            expected = body.replace("Sample 1.2", "Updated").replace("Sample%201.2", "Updated")
            self.assertEqual((self.root / path).read_text(encoding="utf-8"), expected)

    def test_ambiguous_names_literals_and_sealed_history_neither_block_nor_change(self) -> None:
        target = storage.read_record(storage.create(self.root, "note", "Same"))
        (self.root / "Tasks/Same.md").write_text("Other file", encoding="utf-8")
        source = self.root / "Notes/Index.md"
        source.write_text(
            '---\nlink: "[[Notes/Same]]"\n---\n'
            '[[Same]] [[Same.md]] [[Tasks/Same]] [[#Notes/Same]] [[Other|Notes/Same]]\n'
            '[[/Notes/Same]] [[../../Notes/Same]] [[https://example.org/Notes/Same]]\n'
            '\\[[Notes/Same]] `[[Notes/Same]]` ``[[Notes/Same]]``\n'
            '```md\n[[Notes/Same]]\n```\n~~~\n[[Notes/Same]]\n~~~\n'
            '<!-- people-history -->\n[[Notes/Same]]\n<!-- /people-history -->\n'
            '<!-- brain-cycle: sealed -->\n[[Notes/Same]]\n<!-- /brain-cycle -->\n'
            '## Итог цикла\n[[Notes/Same]]\n', encoding="utf-8")
        before = source.read_bytes()
        self.assertEqual(vault.find_references(self.root, target["id"]), [])
        result = vault.rename_record(self.root, target["id"], target["revision"], "New")
        self.assertEqual(result["updatedLinks"], [])
        self.assertEqual(source.read_bytes(), before)

    def test_explicit_wiki_paths_follow_case_variants_only_when_they_name_the_same_file(self) -> None:
        target = storage.read_record(storage.create(self.root, "note", "Sample"))
        variant = self.root / "Notes/sample.md"
        same = variant.is_file()
        if not same:
            storage.create(self.root, "note", "sample")
        text = "[[Notes/sample|Label]] [[./sample.md]]"
        source = self.root / "Notes/Index.md"
        source.write_text(text, encoding="utf-8")
        for action in (vault.delete_record, vault.archive_record):
            preview = action(self.root, target["id"], target["revision"], dry_run=True)
            self.assertEqual(preview["blocked"], same)
        vault.rename_record(self.root, target["id"], target["revision"], "Changed")
        expected = "[[Notes/Changed|Label]] [[./Changed.md]]" if same else text
        self.assertEqual(source.read_text(encoding="utf-8"), expected)
        self.assertEqual(vault.check_vault(self.root, links=True)["status"], "ok")

    def test_exact_attachment_path_takes_precedence_over_implicit_md(self) -> None:
        target = storage.read_record(storage.create(self.root, "note", "Guide.pdf"))
        (self.root / "Notes/Guide.pdf").write_bytes(b"attachment")
        source = self.root / "Notes/Index.md"
        body = "[[Notes/Guide.pdf]]"
        source.write_text(body, encoding="utf-8")
        self.assertEqual(vault.find_references(self.root, target["id"]), [])
        source.write_text(body + " [[Notes/Guide.pdf.md]]", encoding="utf-8")
        self.assertEqual(len(vault.find_references(self.root, target["id"])), 1)
        vault.rename_record(self.root, target["id"], target["revision"], "Changed")
        self.assertEqual(source.read_text(encoding="utf-8"), body + " [[Notes/Changed.md]]")

    def test_rename_keeps_links_resolvable_if_new_stem_conflicts_with_an_attachment(self) -> None:
        target = storage.read_record(storage.create(self.root, "note", "Sample"))
        attachment = self.root / "Notes/Batch #1.pdf"
        attachment.write_bytes(b"attachment")
        source = self.root / "Notes/Index.md"
        source.write_text("[[Notes/Sample#Details|see]] and [same](Sample.md)", encoding="utf-8")
        refs = vault.find_references(self.root, target["id"])
        self.assertEqual([r["reason"] for r in refs], ["wiki link; markdown link"])
        vault.rename_record(self.root, target["id"], target["revision"], "Batch #1.pdf")
        self.assertIn("[[Notes/Batch %231.pdf.md#Details|see]]", source.read_text(encoding="utf-8"))
        self.assertEqual(vault.find_references(self.root, target["id"]), refs)
        self.assertEqual(attachment.read_bytes(), b"attachment")
