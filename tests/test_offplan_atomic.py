"""One owner decision changes plan membership and the selected KR together."""

from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.__main__ import command_line, run
from second_brain.core import state_store, storage
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Planning
from second_brain.projects.api import ProjectActivity, ProjectMembership


class CombinedMembershipTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        dirs = [storage.read_record(storage.create(self.root, "direction", label))["id"]
                for label in ("ИТ-проекты", "Личное", "Парфюмерия")]
        self.projects = [storage.read_record(storage.create(self.root, "project", f"Проект {i}", direction=d))["id"]
                         for i, d in enumerate([dirs[0], dirs[0], dirs[1], dirs[2]])]
        self.planning = Planning(self.root)
        self.results = KeyResults(self.root)
        plan = self.planning.create_plan("План квартала")
        objective = self.results.create_objective("Ускорить работу", plan_id=plan["id"], direction=dirs[0])
        kr = self.results.create("Отклик сервиса", objective_id=objective["id"], target=25, unit="мс")
        self.plan, self.kr = plan["id"], kr["id"]
        self.revision = self.planning.view(self.plan)["revision"]
        self.kr_revision = self.results.show(self.kr)["revision"]
        self.subject, self.other = self.projects[:2]
        self.payload = dict(id=self.plan, projectId=self.subject, present=True, revision=self.revision,
                            krId=self.kr, krRevision=self.kr_revision)
        self.service = ProjectMembership(self.root)
        self.server, worker = start_background(self.root, port=0)
        self.addCleanup(stop_background, self.server, worker)

    def post(self, **changes):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request("POST", "/api/plan/project-membership", json.dumps(self.payload | changes),
                         {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.server.server_port}",
                          "X-Brain-Vault": self.server.vault_binding})
            response = conn.getresponse()
            return response.status, json.load(response)
        finally:
            conn.close()

    def links(self):
        projects = ProjectActivity(self.root).catalog()["projects"]
        plans = next(row["plans"] for row in projects if row["id"] == self.subject)
        return [(p["explicitlyIncluded"], p["contextResultCount"]) for p in plans]

    def test_create_and_retry_across_interfaces(self):
        status, saved = self.post()
        self.assertEqual(status, 200, saved)
        self.assertTrue(saved["changed"])
        self.assertEqual(saved["krRevision"], self.results.show(self.kr)["revision"])
        self.assertEqual(saved["revision"], self.planning.view(self.plan)["revision"])
        self.assertEqual(self.links(), [(True, 1)])
        replay = SecondBrainMCPServer(self.root).call_tool("plan_gantt", {
            "action": "set_project", "id": self.plan, "project_id": self.subject,
            "present": True, "revision": self.revision, "kr_id": self.kr, "kr_revision": self.kr_revision,
        })
        self.assertFalse(replay.get("isError"), replay)
        self.assertFalse(replay["structuredContent"]["changed"])
        self.assertEqual(replay["structuredContent"]["krRevision"], saved["krRevision"])
        cli = command_line().parse_args([
            "--vault", str(self.root), "plan-project", self.plan, "--include", self.subject,
            "--revision", self.revision, "--kr-id", self.kr, "--kr-revision", self.kr_revision,
        ])
        self.assertFalse(run(cli)["changed"])
        for kind, identifier, field in (("plan", self.plan, "projectChanges"), ("key_result", self.kr, "linksHistory")):
            self.assertEqual(len(state_store.get_domain(self.root, kind, identifier, field)[1]), 1)

    def test_concurrent_change_to_kr_rejects_both_requested_edits(self):
        self.results.context_project(self.kr, self.other, present=True, revision=self.kr_revision)
        self.assertEqual(self.post()[0], 409)
        self.assertEqual(self.links(), [])
        self.assertEqual(self.planning.view(self.plan)["revision"], self.revision)
        self.assertEqual([p["id"] for p in self.results.show(self.kr)["contextProjects"]], [self.other])

    def test_plan_changed_or_mismatched_target(self):
        other = self.planning.create_plan("Другой план")
        self.assertEqual(self.post(id=other["id"], revision=other["revision"])[0], 409)
        for kwargs in ({"present": False}, {"krId": None}, {"krRevision": None}, {"krRevision": ""}):
            self.assertEqual(self.post(**kwargs)[0], 400)
        self.service.set(self.plan, self.other, present=True, revision=self.revision)
        self.assertEqual(self.post()[0], 409)
        self.assertEqual(self.links(), [])
        self.assertEqual(self.results.show(self.kr)["revision"], self.kr_revision)

    def test_adding_missing_link_checks_both_revisions(self):
        single = self.service.set(self.plan, self.subject, present=True, revision=self.revision)
        self.assertEqual(self.post()[0], 409)
        self.assertEqual(self.links(), [(True, 0)])
        self.assertEqual(self.post(revision=single["revision"])[0], 200)
        self.assertEqual(self.links(), [(True, 1)])

    def test_all_four_writes_are_rolled_back(self):
        targets = {self.planning.find("plan", self.plan)[0], self.results.find(self.kr)[0],
                   state_store.state_path(self.root, "plan", self.plan),
                   state_store.state_path(self.root, "key_result", self.kr)}
        before = {path: path.read_bytes() if path.exists() else None for path in targets}
        original = storage.replace_bytes
        for fail in targets:
            with self.subTest(target=fail.name):
                def fail_once(path, old, new):
                    if path == fail and new != before[fail]:
                        raise OSError("interrupted")
                    return original(path, old, new)

                with patch.object(storage, "replace_bytes", side_effect=fail_once):
                    self.assertEqual(self.post()[0], 409)
                self.assertEqual(before, {path: path.read_bytes() if path.exists() else None for path in targets})
                self.assertFalse((self.root / storage.PENDING_JOURNAL).exists())
        self.assertEqual(self.post()[0], 200)
