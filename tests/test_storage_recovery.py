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
