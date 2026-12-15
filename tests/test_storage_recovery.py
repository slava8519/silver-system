"""Simulate process loss after each publication, including unlinks."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Planning
from second_brain.projects.api import write_update
from second_brain.reports import api as reports
from second_brain.vault import api as vault

CHILD = """
import json, os, sys
from pathlib import Path
from second_brain.core import storage
from second_brain.planning.api import Planning
from second_brain.reports import api as reports
from second_brain.vault import api as vault
root = Path(sys.argv[1])
case, threshold, args = json.loads(sys.argv[2])
writes = 0
replace = storage.replace_bytes
unlink = Path.unlink
def advance():
    global writes
    writes += 1
    if writes == threshold:
        os._exit(37)
def write(path, before, after):
    replace(path, before, after)
    advance()
def remove(path, *a, **kw):
    if path == storage.tx_journal(root):
        return unlink(path,*a,**kw)
    unlink(path,*a,**kw)
    advance()
storage.replace_bytes=write
Path.unlink=remove
if case=='task':
    Planning(root).create_task_in_plan(args['id'],'New task')
elif case=='report':
    reports.save_issue(root,**args)
elif case=='archive':
    vault.archive_record(root,args['id'],args['revision'])
elif case=='delete':
    vault.delete_record(root,args['id'],args['revision'])
"""


class JournalRecovery(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        for title in ("ИТ-проекты", "Личное", "Парфюмерия"):
            storage.create(self.root, "direction", title)
        self.planning = Planning(self.root)

    def crash(self, case, step, args):
        outcome = subprocess.run([sys.executable, "-c", CHILD, str(self.root),
                                  json.dumps((case, step, args))], timeout=30)
        self.assertEqual(outcome.returncode, 37)
        self.assertTrue(storage.tx_journal(self.root).exists())
        check = vault.check_vault(self.root)
        self.assertEqual(check["status"], "incomplete")
        self.assertIn("transaction.pending", [item["code"] for item in check["issues"]["items"]])

    def recover(self):
        with storage.write_lock(self.root):
            storage.recover_transaction(self.root)
        self.assertFalse(storage.tx_journal(self.root).exists())
        self.assertEqual(vault.check_vault(self.root)["status"], "ok")

    def people_server(self):
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)

        def call(tool, **args):
            result = server.call_tool(tool, args)
            self.assertFalse(result["isError"], result)
            return result["structuredContent"]

        return server, call

    def test_create_person_or_team_does_not_commit_card_without_links(self):
        server, call = self.people_server()
        manager = call("people_manage", action="create", name="Test Manager", request_id="manager")
        replace = storage.replace_bytes

        def fail(target, before, after):
            if self.root / "Settings/State" in target.parents:
                raise OSError("no space")
            replace(target, before, after)

        for kind in ("person", "team"):
            with self.subTest(kind=kind):
                links = {"manager": manager["id"]} if kind == "person" else {"leads": [manager["id"]]}
                args = dict(action="create", name=f"Test {kind}", kind=kind, request_id=kind)
                listing = "list" if kind == "person" else "teams"
                initial = call("people_read", action=listing)
                with patch.object(storage, "replace_bytes", fail):
                    self.assertTrue(server.call_tool("people_manage", {**args, **links})["isError"])
                self.assertEqual(call("people_read", action=listing), initial)
                self.assertFalse(storage.tx_journal(self.root).exists())
                created = call("people_manage", **args, **links)
                self.assertEqual(call("people_manage", **args, **links), created)
                self.assertTrue(server.call_tool("people_manage", args)["isError"])

    def test_create_key_result_preserves_membership_on_retry_after_state_failure(self):
        results = KeyResults(self.root)
        replace = storage.replace_bytes

        def fail(target, before, after):
            if target.parent == self.root / "Settings/State/key_results":
                raise OSError("no space")
            replace(target, before, after)

        for area in storage.record_headers(self.root, ("direction",)):
            with self.subTest(area=area["title"]):
                task = self.planning.create_task("Task", direction=area["id"])
                args = dict(objective="Goal", direction=area["id"], task_ids=[task["id"]], request_id=area["id"])
                with patch.object(storage, "replace_bytes", fail), self.assertRaises(OSError):
                    results.create("Result", **args)
                self.assertEqual(results.list(direction=area["id"]), [])
                self.assertFalse(storage.tx_journal(self.root).exists())
                created = results.create("Result", **args)
                self.assertEqual(results.create("Result", **args), created)
                state = state_store.read_state(self.root, "key_result", created["id"])
                self.assertEqual(state["members"], [{"id": task["id"], "path": task["path"]}])

    def test_merge_people_rolls_back_all_changes_on_archive_state_failure(self):
        server, call = self.people_server()
        keep = call("people_manage", action="create", name="Test Manager", request_id="keeper")
        duplicate = call("people_manage", action="create", name="Test Copy", request_id="copy", manager=keep["id"])
        people = [call("people_read", action="show", id=card["id"]) for card in (keep, duplicate)]
        args = dict(action="merge_people", keep_id=keep["id"], merge_id=duplicate["id"],
                    keep_revision=people[0]["revision"], merge_revision=people[1]["revision"])
        replace = storage.replace_bytes

        def fail(target, before, after):
            if target.parent == self.root / "Archive/State/people":
                raise OSError("no space")
            replace(target, before, after)

        with patch.object(storage, "replace_bytes", fail):
            self.assertTrue(server.call_tool("record_lifecycle", args)["isError"])
        self.assertFalse(storage.tx_journal(self.root).exists())
        self.assertEqual([call("people_read", action="show", id=card["id"]) for card in (keep, duplicate)], people)
        merged = call("record_lifecycle", **args)
        self.assertEqual(call("people_read", action="show", id=keep["id"])["revision"], merged["revision"])

    def test_create_task_sees_neither_new_path_nor_new_plan_membership(self):
        plan = self.planning.create_plan("Test")
        before = self.planning.view(plan["id"])
        for step in range(1, 5):
            with self.subTest(step=step):
                try:
                    self.crash("task", step, {"id": plan["id"]})
                    self.assertEqual(list(self.planning.entries("task")), [])
                    self.assertEqual(self.planning.view(plan["id"]), before)
                finally:
                    self.recover()

    def test_new_report_hidden_until_journal_committed(self):
        reports.save_template(self.root, title="Test", body="Text", guidance="", audience="", request_id="template")
        template = reports.save_template(self.root, title="Test", body="Text", guidance="", audience="", request_id="template")
        args = dict(title="Report", template_id=template["id"], template_version=1,
                    request_id="retry", sources=[dict(path="Home.md", line=1)], body="Ready")
        for step in range(1, 4):
            with self.subTest(step=step):
                try:
                    self.crash("report", step, args)
                    self.assertEqual(reports.list_issues(self.root)["total"], 0)
                    self.assertEqual(reports.issue_request(self.root, "retry"), {"found": False})
                finally:
                    self.recover()
        self.assertTrue(reports.save_issue(self.root, **args)["sources"][0]["available"])
        self.assertTrue(reports.save_issue(self.root, **args)["replayed"])

    def test_archive_and_delete_keep_task_history_readable_until_recovery(self):
        task = self.planning.create_task("Task")
        state_store.write_domain(self.root, "task", task["id"], "history", [{"entry": 1}])
        before = self.planning.task(task["id"])
        raw = (self.root / task["path"]).read_bytes()
        for case, steps in (("archive", 5), ("delete", 3)):
            for step in range(1, steps + 1):
                with self.subTest(case=case, step=step):
                    try:
                        self.crash(case, step, {"id": task["id"], "revision": before["revision"]})
                        self.assertEqual(self.planning.task(task["id"]), before)
                        self.assertEqual(state_store.read_state(self.root, "task", task["id"])["history"], [{"entry": 1}])
                    finally:
                        self.recover()
                    self.assertEqual((self.root / task["path"]).read_bytes(), raw)
                    self.assertEqual(self.planning.task(task["id"]), before)
                    self.assertEqual(list((self.root / "Archive").rglob("*.*")), [])

    def test_archive_write_error_rolls_back_project_card_and_state(self):
        path = storage.create(self.root, "project", "Alpha")
        card = storage.read_record(path)
        edited = write_update(self.root, card["id"], field="brief", text="Review", actor="manual",
                              revision=card["revision"])
        state = state_store.state_path(self.root, "project", card["id"])
        expected = (path.read_bytes(), state.read_bytes())
        replace = storage.replace_bytes

        def fail(target, before, after):
            if target.parent == self.root / "Archive/State/projects":
                raise OSError("no space")
            replace(target, before, after)

        with patch.object(storage, "replace_bytes", fail), self.assertRaises(OSError):
            vault.archive_record(self.root, card["id"], edited["revision"])
        self.assertEqual((path.read_bytes(), state.read_bytes()), expected)
        self.assertEqual(vault.check_vault(self.root)["status"], "ok")

    def test_external_save_after_interrupted_archive_restores_task_history(self):
        for area in storage.direction_headers(self.root):
            with self.subTest(direction=area["title"]):
                task = self.planning.create_task(area["title"], direction=area["id"])
                path = self.root / task["path"]
                edited = path.read_bytes() + b"\nOwner edit\n"
                state, history = state_store.write_domain(self.root, "task", task["id"], "history", [{"entry": 1}])
                revision = self.planning.task(task["id"])["revision"]
                self.crash("archive", 5, {"id": task["id"], "revision": revision})
                self.assertFalse(state.exists())
                path.write_bytes(edited)
                with self.assertRaisesRegex(storage.ConflictError, "внешние правки"):
                    self.recover()
                self.assertEqual(path.read_bytes(), edited)
                self.assertEqual(state.read_bytes(), history)
                self.assertFalse(storage.tx_journal(self.root).exists())
                self.assertEqual(list((self.root / "Archive").rglob("*.*")), [])
                self.assertEqual(vault.check_vault(self.root)["status"], "ok")

    def test_conflicting_inputs_are_not_journalled_as_our_writes(self):
        path = self.root / "Notes" / "Existing.md"
        path.write_bytes(b"Owner")
        for before in (None, b"Earlier"):
            with self.subTest(before=before), storage.write_lock(self.root):
                with self.assertRaises(storage.ConflictError):
                    storage.publish_transaction(self.root, [(path, before, b"Owner")])
                self.assertEqual(path.read_bytes(), b"Owner")
                self.assertFalse(storage.tx_journal(self.root).exists())

    def test_concurrent_matching_files_survive_rollback_of_earlier_writes(self):
        first, conflict, last = (self.root / "Notes" / name for name in ("One.md", "Two.md", "Three.md"))
        changes = [(first, None, b"One"), (conflict, None, b"Two"), (last, None, b"Three")]
        replace = storage.replace_bytes

        def intervene(path, before, after):
            if path == conflict:
                conflict.write_bytes(b"Two")
                last.write_bytes(b"Three")
            replace(path, before, after)

        with storage.write_lock(self.root), patch.object(storage, "replace_bytes", intervene):
            with self.assertRaises(storage.ConflictError):
                storage.publish_transaction(self.root, changes)
        self.assertFalse(first.exists())
        self.assertEqual(conflict.read_bytes(), b"Two")
        self.assertEqual(last.read_bytes(), b"Three")
        self.assertFalse(storage.tx_journal(self.root).exists())

    def test_archive_and_delete_refuse_another_cards_state_even_with_matching_revision(self):
        task = self.planning.create_task("Trial")
        path = self.root / task["path"]
        foreign = state_store.serialize("task", "other", {"history": ["Owner decision"]})
        state = state_store.state_path(self.root, "task", task["id"])
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_bytes(foreign)
        revision = self.planning.task(task["id"])["revision"]
        for operation in (vault.archive_record, vault.delete_record):
            for preview in (True, False):
                with self.subTest(operation=operation.__name__, preview=preview):
                    with self.assertRaises(storage.ConflictError):
                        operation(self.root, task["id"], revision, dry_run=preview, force=True)
                    self.assertTrue(path.is_file())
                    self.assertEqual(state.read_bytes(), foreign)
                    self.assertFalse(storage.tx_journal(self.root).exists())
        note = storage.read_record(storage.create(self.root, "note", "No JSON"))
        self.assertIn("to", vault.archive_record(self.root, note["id"], note["revision"]))

    def test_redirected_state_never_falls_back_to_the_markdown_revision(self):
        task = self.planning.create_task("Trial")
        state, raw = state_store.write_domain(self.root, "task", task["id"], "history", [{"entry": 1}])
        target = state.rename(state.with_suffix(".backup"))
        state.symlink_to(target)
        with self.assertRaises(storage.ConflictError):
            self.planning.task(task["id"])
        with self.assertRaises(storage.ConflictError):
            vault.archive_record(self.root, task["id"], task["revision"])
        self.assertTrue((self.root / task["path"]).is_file())
        self.assertEqual(target.read_bytes(), raw)

    def test_nested_absolute_write_uses_the_relative_callers_lock(self):
        code = """
import os, sys
from pathlib import Path
from second_brain.core import storage
root = Path(sys.argv[1])
os.chdir(root.parent)
with storage.write_lock(root.name):
    storage.create(root, "note", "Nested")
    alias = root.with_name(root.name.swapcase())
    if alias.exists() and alias.samefile(root):
        storage.create(alias, "note", "Alias")
with storage.vault_lock(root.name, write=False):
    try:
        storage.create(root, "note", "Forbidden")
    except RuntimeError:
        pass
    else:
        raise AssertionError("read lock upgraded")
"""
        subprocess.run([sys.executable, "-c", code, str(self.root)], timeout=10, check=True)
        self.assertTrue((self.root / "Notes" / "Nested.md").is_file())
        self.assertFalse((self.root / "Notes" / "Forbidden.md").exists())
