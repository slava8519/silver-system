"""The navigation pass is separate from signed evidence and never repairs files."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.interfaces.mcp.mcp_vault_tools import tool_vault_check, tool_vault_inspect
from second_brain.planning.api import Planning, Cycles
from second_brain.vault import api as vault


class NavigationCheck(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.paths = [storage.create(self.root, "direction", label, "## Результат недели\n")
                      for label in ("ИТ-проекты", "Личное", "Парфюмерия")]

    def test_examples_anchors_yaml_missing_and_ambiguity(self):
        for folder in ("Notes", "Tasks"):
            (self.root / folder / "Same.md").write_text("## Valid heading\n\nBody ^valid\n")
        (self.root / "Settings/Templates/Form.md").write_text(
            '---\nsee: "[[Notes/Missing]]"\npath: "Tasks/missing.md"\n---\n'
            '[[Same|label]] [[Notes/Same#Valid heading|label]] [[Tasks/Same#^valid]]\n'
            '[link](../../Tasks/Same.md#no-anchor) [ok](../../Tasks/Same.md#valid-heading)\n'
            '[gone](../../Archive/Tasks/No.md) [[{{task}}]] [example](task-{{id}}.md)\n'
            '`[[unknown]]` [external](https://example.org)\n```\n[[not a link]]\n```\n'
            '<!-- [hidden](not-real.md) -->\n')
        check = vault.check_vault(self.root, links=True)
        self.assertEqual((check["scope"], check["status"]), ("links", "issues"))
        self.assertEqual([(i["code"], i["line"]) for i in check["issues"]["items"]], [
            ("link.missing", 2), ("link.missing", 3), ("link.ambiguous", 5),
            ("link.anchor", 6), ("link.missing", 7)])
        self.assertGreaterEqual(check["checked"]["examples"], 2)

    def test_numbered_citations_check_bounds_and_pinned_version_without_excerpts(self) -> None:
        path = storage.create(self.root, "note", "Source", "Evidence stays private.\n")
        card = storage.read_record(path)
        line = card["body_start"]
        target = self.root / "Notes" / "Analysis.md"
        target.write_text(f"[pinned](Source.md#L{line}@{card['revision']})\n"
                          f"[[Source#L{line}]]\n[valid](Source.md#L1)\n", encoding="utf-8")
        self.assertEqual(vault.check_vault(self.root, links=True)["status"], "ok")
        path.write_text(path.read_text(encoding="utf-8").replace("private", "changed"), encoding="utf-8")
        with target.open("a", encoding="utf-8") as stream:
            stream.write(f"[missing](Source.md#L{line + 1})\n[invalid](Source.md#L0)\n"
                         f"[malformed](Source.md#L{line}@bad)\n")
        check = vault.check_vault(self.root, links=True)
        self.assertEqual([(i["code"], i["line"]) for i in check["issues"]["items"]], [
            ("link.revision", 1), ("link.anchor", 4), ("link.anchor", 5), ("link.anchor", 6)])
        self.assertNotIn("Evidence stays", json.dumps(check))
        self.assertNotIn(card["revision"], json.dumps(check))

    def test_preserves_snapshot_and_reports_archive_successor_by_id_even_with_reused_path(self):
        service = Planning(self.root)
        task = service.create_task("Release", direction=storage.read_record(self.paths[0])["id"])
        plan = service.create_plan("Cycle")
        service.add_task(plan["id"], task["id"])
        cycles = Cycles(self.root)
        cycles.close(plan["id"], cycles.preview(plan["id"])["revision"])
        plan_path = self.root / plan["path"]
        before = plan_path.read_bytes()
        preview = vault.archive_record(self.root, task["id"], task["revision"], dry_run=True)
        self.assertIn(plan["path"], [item["path"] for item in preview["affectedLinks"]])
        self.assertTrue(preview["blocked"])
        self.assertTrue((self.root / task["path"]).is_file())
        moved = vault.archive_record(self.root, task["id"], task["revision"], force=True)
        for _ in range(2):
            check = vault.check_vault(self.root, links=True)
            successors = [issue for issue in check["issues"]["items"] if issue["code"] == "link.moved"]
            self.assertTrue(successors, check)
            self.assertEqual(successors[0]["redirect"], moved["to"])
            self.assertEqual(successors[0]["id"], task["id"])
            self.assertEqual(plan_path.read_bytes(), before)
            if not (self.root / task["path"]).is_file():
                service.create_task("Release", direction=storage.read_record(self.paths[1])["id"])

    def test_rename_preview_preserves_label_anchor_and_examples(self):
        record = storage.read_record(self.paths[1])
        nav = self.root / "Home.md"
        text = '[label](Directions/Личное.md#Результат%20недели)\n[[Directions/Личное#Результат недели|личное]]\n'
        nav.write_text(text + '`[[Directions/Личное]]`\n')
        result = vault.rename_record(self.root, record["id"], record["revision"], "Life", dry_run=True)
        self.assertEqual([x["line"] for x in result["affectedLinks"] if x["path"] == "Home.md"], [1, 2])
        self.assertTrue(nav.read_text().startswith(text))
        vault.rename_record(self.root, record["id"], record["revision"], "Life")
        self.assertIn('[label](Directions/Life.md#Результат%20недели)', nav.read_text())
        self.assertIn('[[Directions/Life#Результат недели|личное]]', nav.read_text())
        self.assertIn('`[[Directions/Личное]]`', nav.read_text())
        self.assertEqual(vault.check_vault(self.root, links=True)["status"], "ok")

    def test_no_private_content_or_paths_no_external_traversal(self):
        (self.root / "Home.md").write_text(
            "[p](People/Secret.md) [[People/Secret]] [[Settings/Owner]] [o](Settings/Owner.md)\n"
            "[escape](../Secret.md) [absolute](%2Fetc%2Fpasswd)\n")
        (self.root / "Notes" / "link.md").symlink_to(self.root.parent / "Secret.md")
        original = Path.open
        def private_guard(path, *args, **kwargs):
            if "People" in path.parts or path.name in ("Owner.md", "link.md") or self.root not in path.parents:
                self.fail("attempt to open a private or external file")
            return original(path, *args, **kwargs)
        with patch.object(Path, "open", private_guard):
            result = vault.check_vault(self.root, links=True)
        self.assertEqual(result["status"], "ok", result)
        self.assertNotRegex(json.dumps(result), "Secret|People|Owner|passwd")

    def test_public_indexes_check_targets_without_reading_originals_or_manifests(self):
        migration = self.root / "Archive/Migration"
        (migration / "Catalog").mkdir(parents=True)
        (migration / "Catalog.md").write_text("[archive](gone.zip)\n[[Archive/Migration/Catalog/Part-1]]")
        (migration / "Catalog/Part-1.md").write_text(
            "[copy](../../../Sources/Originals/Import/1.md) [card](../../../Archive/Collections/1.md)")
        (migration / "Catalog-old.md").write_text("[old](gone.md)")
        (migration / "Manifest.md").write_text("[hidden](hidden.md)")
        (self.root / "Sources/Originals/Private.md").write_text("[hidden](gone.md)")
        (self.root / "Settings/Templates/Form.md").write_text("[link](url) [wiki](url-к-отчёту) [ok](URL_here)")
        (self.root / "Notes/Catalog.md").write_text("[[Sources/Originals/Private]] [[Archive/Migration/Manifest]]")
        (self.root / "Sources/Processed/Index.md").write_text("[[Directions/Old]]")
        (self.root / "Notes/Guide.md").write_text("[guide](../.runtime/README.md)")
        (self.root / "Notes/Date 01.01.26.md").write_text("See [[Notes/Date 01.01.26]]")
        (self.root / "Reports/Report.md").write_text(
            '---\nrelated: "[[Plans/Old Name]]"\nlegacy_path: "Old/Name.md"\nsource_path: "Original/Name.md"\n---\n')
        (self.root / "Notes/Catalog.pdf.md").write_text("[[Catalog.pdf]] [[Notes/Catalog.pdf]]")
        (self.root / "Notes/Archive.dat").write_text("attachment")
        (self.root / "Notes/Entry.md").write_text("[[Notes/Archive.dat]]")
        check = vault.check_vault(self.root, links=True, limit=20)
        paths = [item["path"] for item in check["issues"]["items"]]
        self.assertEqual(len(paths), 7, paths)
        self.assertEqual(paths.count("Archive/Migration/Catalog/Part-1.md"), 2)
        self.assertIn("Sources/Processed/Index.md", paths)
        self.assertIn("Notes/Guide.md", paths)
        self.assertIn("Reports/Report.md", paths)
        self.assertNotRegex(json.dumps(check), "Private|Manifest|gone|runtime|Originals")

    def test_cli_mcp_and_snapshot_isolation(self):
        (self.root / "Home.md").write_text("[one](1.md) [two](2.md)")
        self.assertEqual(vault.check_vault(self.root)["status"], "ok")
        cli = subprocess.run([sys.executable, "-m", "second_brain", "--vault", str(self.root),
                              "check", "--links", "--offset", "1", "--limit", "1"],
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(cli.returncode, 1, cli.stderr)
        page = json.loads(cli.stdout)
        self.assertEqual(page["issues"]["total"], 2)
        for tool in (tool_vault_check, tool_vault_inspect):
            view = tool(self.root, {"links": True, "limit": 1, "offset": 1}, default_lang=None, effective_lang="ru")
            self.assertEqual(view["issues"], page["issues"])
            with self.assertRaises(ValueError):
                tool(self.root, {"links": True, "snapshot": "new"}, default_lang=None, effective_lang="ru")
