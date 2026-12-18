"""Public CLI workflows for trusted local agents using disposable vaults."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from examples import gantt_vault
from second_brain.__main__ import command_line, run


class DirectVaultCLI(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "Учебное хранилище"
        self.parser = command_line()

    def cli(self, *args: str, data: Any = None) -> dict[str, Any]:
        request = self.parser.parse_args(["--vault", str(self.root), "--json", *args])
        raw = data if isinstance(data, str) else json.dumps(data)
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(raw.encode("utf-8")))):
            return run(request)

    def test_local_cli_runs_without_loading_mcp_or_gateway(self) -> None:
        probe = """
import sys
import importlib.abc

class NoTransport(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname.startswith(("second_brain.interfaces.mcp", "second_brain.mcp_server",
                                "second_brain_gateway", "mcp.")) or fullname == "mcp":
            raise AssertionError(fullname)

sys.meta_path.insert(0, NoTransport())
from second_brain.__main__ import command_line, run
parser = command_line()
def cli(*args):
    return run(parser.parse_args(["--vault", sys.argv[1], "--json", *args]))
assert cli("init", "--with-skills")["skills"]["skillsCount"] == 16
project = cli("create", "project", "Rollout")
assert cli("show", project["id"])["title"] == "Rollout"
assert cli("plan-list")["items"] == []
"""
        result = subprocess.run([sys.executable, "-S", "-c", probe, str(self.root)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_full_show_and_brief_use_the_same_state_and_mask_lost_sources(self) -> None:
        gantt_vault.generate(self.root, with_project_updates=True)
        task, = self.cli("task-list", "--match", "восстановление базы")["items"]
        project = task["project"]
        full = self.cli("show", project)
        history = self.cli("project-updates", project, "--limit", "1")
        self.assertEqual(full["revision"], self.cli("show", project, "--brief")["revision"])
        self.assertEqual(full["revision"], history["revision"])
        event = history["events"][0]
        self.assertIn(event["text"], full["body"])
        original = self.root / event["sources"][0]["path"]
        self.assertEqual(original.parent, self.root / "Sources/Originals")
        original.rename(self.root.parent / "withheld.md")
        for args in (("show", project), ("show", project, "--brief"), ("project-updates", project)):
            self.assertNotIn(event["text"], json.dumps(self.cli(*args), ensure_ascii=False))

    def test_source_paging_and_evidence(self) -> None:
        self.cli("init")
        body = ("## Sources\n- mcp: metrics — Shop\n"
                "- context: metrics | North | sales | candidate | - | Orders\n"
                "- context: metrics | West | sales | candidate | - | Orders\n")
        env = self.cli("create", "note", "Shop", "--alias", "environment/v1", "--body", body)
        args = ("source-context", env["id"], "metrics", "--limit", "1")
        page = self.cli(*args)
        self.assertEqual(page["nextOffset"], 1)
        self.assertEqual(page["items"][0]["instance"], "North")
        last = self.cli(*args, "--offset", str(page["nextOffset"]))
        self.assertEqual(last["items"][0]["instance"], "West")
        self.assertFalse(last["truncated"])
        with self.assertRaises(ValueError):
            self.cli("source-context", env["id"], "other")
        self.cli("create", "note", "Orders", "--body", "Orders placed")
        self.assertEqual(self.cli("search", "Orders", "--brief", "--limit", "1")["nextOffset"], 1)
        path = self.cli("show", env["id"])["path"]
        lines = self.cli("read-batch", data=[{"path": path, "start": 1, "end": 1}])
        self.assertEqual(lines["errors"], 0)
        citation = {"path": path, "line": 1, "quote": lines["items"][0]["text"].strip()}
        checked = self.cli("verify-citations", data=[citation, {**citation, "quote": "missing"}])
        self.assertEqual([item["available"] for item in checked["items"]], [True, False])
        for batch in ([], [{"path": path, "start": 1, "end": 601}], [{"path": path, "start": True, "end": 2}]):
            with self.assertRaises(ValueError):
                self.cli("read-batch", data=batch)

    def test_card_changes_preview_and_reject_stale_writes(self) -> None:
        self.cli("init")
        note = self.cli("create", "note", "Trial", "--body", "Sample")
        uid = note["id"]
        note = self.cli("show", uid, "--brief")
        self.assertEqual(self.cli("find-references", uid)["total"], 0)
        rename = ("record-rename", uid, "New name", "--revision", note["revision"])
        self.assertTrue(self.cli(*rename)["dryRun"])
        self.assertEqual(self.cli("show", uid)["title"], "Trial")
        self.assertEqual(self.cli(*rename, "--apply")["title"], "New name")
        with self.assertRaises(ValueError):
            self.cli("record-delete", uid, "--revision", note["revision"], "--apply")
        archive = ("record-archive", uid, "--revision", self.cli("show", uid)["revision"])
        self.assertTrue(self.cli(*archive)["dryRun"])
        self.assertTrue(self.cli(*archive, "--apply")["to"].startswith("Archive/"))
        item = self.cli("create", "note", "Discard")
        delete = ("record-delete", item["id"], "--revision", self.cli("show", item["id"])["revision"])
        self.assertTrue(self.cli(*delete)["dryRun"])
        self.cli(*delete, "--apply")
        self.assertFalse(self.cli("list", "--match", "Discard")["items"])

    def test_merge_and_promote_require_explicit_apply(self) -> None:
        self.cli("init")
        one, two = [self.cli("person-create", name, "--request-id", name)["id"] for name in ("One", "Two")]
        merge = ("person-merge", one, two, "--keep-revision", self.cli("person", one)["revision"],
                 "--merge-revision", self.cli("person", two)["revision"])
        self.assertTrue(self.cli(*merge)["dryRun"])
        self.assertEqual(self.cli("people")["total"], 2)
        self.assertEqual(self.cli(*merge, "--apply")["keepId"], one)
        self.assertEqual(self.cli("people")["total"], 1)
        direction = self.cli("create", "direction", "IT")
        source = self.cli("create", "note", "Decision", "--body", "Testing")
        path = self.cli("show", source["id"])["path"]
        line = self.cli("search", "Testing", "--path", path)["items"][0]["start"]
        updated = self.cli("project-update", direction["id"], "--revision", self.cli("show", direction["id"])["revision"],
                           "--field", "desk", "--text", "Testing", "--source", path, "--line", str(line),
                           "--quote", "Testing")
        args = ("promote-to-project", direction["id"], "Rollout", "--revision", updated["revision"],
                "--request-id", "rollout", "--entry-id", updated["desk"][0]["entryId"])
        self.assertTrue(self.cli(*args)["dryRun"])
        self.assertEqual(self.cli("list", "--type", "project")["total"], 0)
        result = self.cli(*args, "--apply")
        self.assertEqual(result["closedDeskCount"], 1)
        self.assertEqual(result["migratedDeskCount"], 1)
        self.assertEqual(self.cli("show", result["project"]["id"])["title"], "Rollout")

    def test_note_receipt_checks_saved_text_and_detects_a_replayed_creation_after_edit(self) -> None:
        self.cli("init")
        for area, subject in (("IT", "Стенд"), ("Дом", "Термометр"), ("Парфюмерия", "Пробник")):
            with self.subTest(direction=area):
                direction = self.cli("create", "direction", area)["id"]
                original = subject + " в верхнем ящике.\r\n"
                args = ("create", "note", subject, "--direction", direction, "--body", original, "--request-id", area)
                created = self.cli(*args)
                self.assertTrue(created["bodyMatches"])
                self.assertNotIn("body", created)
                self.assertEqual(self.cli(*args), created)
                hit, = self.cli("search", subject, "--brief", "--direction", direction)["items"]
                self.assertEqual((hit["path"], hit["text"]), (created["path"], original.rstrip()))
                self.assertNotIn("truncatedFields", hit)
                self.assertEqual(hit["text"], self.cli("read", hit["path"], str(hit["start"]), str(hit["end"]))["text"])
                note = self.cli("show", created["id"])
                self.assertEqual(note["revision"], created["revision"])
                edited = note["body"].replace("\r\n", "\n") + "Сверено.\n"
                saved = self.cli("update", note["id"], "--body", edited, "--revision", note["revision"])
                self.assertTrue(saved["bodyMatches"])
                self.assertNotEqual(saved["revision"], created["revision"])
                replay = self.cli(*args)
                self.assertFalse(replay["bodyMatches"])
                self.assertEqual(replay["revision"], saved["revision"])
                with self.assertRaises(ValueError):
                    self.cli("update", note["id"], "--body", "Stale", "--revision", note["revision"])
                current = self.cli("show", note["id"])
                self.assertEqual(current["body"], edited.replace("\n", "\r\n"))
                self.assertEqual(current["revision"], saved["revision"])

    def test_long_line_requires_read_and_the_draft_is_outside_the_index(self) -> None:
        self.cli("init")
        draft = self.root / "Drafts" / "sample.md"
        draft.parent.mkdir(exist_ok=True)
        draft.write_text("Черновая гипотеза.\n", encoding="utf-8")
        text = "Согласование " + "теста " * 120 + "отменили."
        note = self.cli("create", "note", "Сроки", "--body", text)
        self.assertEqual(self.cli("search", "гипотеза", "--brief")["items"], [])
        item, = self.cli("search", "Согласование", "--brief")["items"]
        self.assertIn("text", item["truncatedFields"])
        self.assertNotIn("отменили", item["text"])
        self.assertEqual(self.cli("read", note["path"], str(item["start"]), str(item["end"]))["text"], text)

    def test_browser_launch_only_shares_the_public_url_with_the_cli(self) -> None:
        self.cli("init")
        output = io.StringIO()
        with patch.dict(os.environ, HOME=str(self.root.parent)), patch("sys.stdout", output), \
                patch("second_brain.interfaces.web.webserver.VaultHTTPServer.serve_forever"), \
                patch("webbrowser.open", return_value=True) as launch:
            self.cli("work", "--port", "0", "--lang", "en", "--open-browser")
            owner = launch.call_args.args[0]
            self.assertIn("/owner/", owner)
            self.assertEqual(output.getvalue().strip(), owner.split("/owner/")[0] + "/?lang=en")
            launch.return_value = False
            with self.assertRaises(ValueError):
                self.cli("work", "--port", "0", "--open-browser")
            self.assertNotIn("/owner/", output.getvalue())

    def test_chunk_review_in_multiple_invocations(self) -> None:
        self.cli("init")
        self.cli("inbox-text", "--title", "Trial", data="Hello\nWelcome\nGoodbye")
        for index in (1, 2, 3):
            page = self.cli("inbox-prepare-chunk", "--window-size", "1", "--overlap", "0")
            data = {"chunk_id": page["chunkId"], "actions": [{"kind": "context", "lines": [index]}]}
            with self.assertRaises(ValueError):
                self.cli("inbox-apply-chunk", data={**data, "ignore_conflicts": True})
            applied = self.cli("inbox-apply-chunk", data=data)
            self.assertEqual(applied["remainingLines"], 3 - index)
        self.assertEqual(self.cli("inbox-new")["total"], 0)
