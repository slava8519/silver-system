"""The planned start belongs to the KR's outcome, independently of any tasks."""

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.interfaces.web.planning_web import planning_request
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Planning

if __package__:
    from .cli_test_helpers import run_cli_json
    from .mcp_server_fixture import MCPServerFixture
else:
    from cli_test_helpers import run_cli_json
    from mcp_server_fixture import MCPServerFixture


class KRStartInterfaces(MCPServerFixture):
    def setUp(self):
        super().setUp()
        self.plan = Planning(self.root).create_plan("Spring")
        self.owners = []
        keys = KeyResults(self.root)
        for area, title in (("IT", "Test backups"), ("Travel", "Obtain visas"), ("Perfumery", "Compare samples")):
            direction = storage.read_record(storage.create(self.root, "direction", area))
            goal = keys.create_objective(area, direction=direction["id"], plan_id=self.plan["id"])
            result = keys.create(title, objective_id=goal["id"])
            self.owners.append("result/" + result["id"])

    def test_web_and_cli_share_dates_and_omission_preserves_start(self):
        revision = self.plan["revision"]
        for owner in self.owners:
            with self.subTest(owner=owner):
                payload = {"id": self.plan["id"], "ownerKey": owner, "revision": revision,
                           "mode": "deadline", "due": "2027-03-19"}
                url = "/api/plan/outcome"
                with self.assertRaises(ValueError):
                    planning_request(self.root, url, {**payload, "start": "2027-03-20"}, post=True)
                saved = planning_request(self.root, url, {**payload, "start": "2027-03-01"}, post=True)
                self.assertEqual(saved["outcome"]["start"], "2027-03-01")
                payload["revision"] = saved["revision"]
                self.assertFalse(planning_request(self.root, url, payload, post=True)["changed"])
                clear = planning_request(self.root, url, {**payload, "start": None, "reason": "Replan"}, post=True)
                self.assertIsNone(clear["outcome"]["start"])
                revision = clear["revision"]

        cli = ("gantt-outcome", self.plan["id"], self.owners[0], "--mode", "deadline", "--due", "2027-03-19",
               "--actor", "manual", "--reason", "Window", "--revision")
        saved = run_cli_json(self.root, *cli, revision, "--start", "2027-03-12")
        self.assertEqual(saved["outcome"]["start"], "2027-03-12")
        self.assertFalse(run_cli_json(self.root, *cli, saved["revision"])["changed"])
        clear = run_cli_json(self.root, *cli, saved["revision"], "--clear-start")
        self.assertIsNone(clear["outcome"]["start"])
        self.assertEqual(clear["outcome"]["due"], "2027-03-19")
        self.assertEqual(clear["outcome"]["history"][-2]["start"], "2027-03-12")

    def test_mcp_keeps_citations_and_requires_an_explicit_clear(self):
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)
        call = self._call_helper(server)
        scope = {"id": self.plan["id"], "owner_key": self.owners[0]}
        read = {"action": "outcomes", **scope}
        write = {"action": "set_outcome", **scope, "mode": "deadline", "revision": self.plan["revision"],
                 "start": "2027-03-01", "due": "2027-03-19"}
        call("plan_gantt", write, expect_error=True)
        claim = "Planned start 2027-03-01. Deadline 2027-03-19."
        removed = "Start date cleared. Deadline 2027-03-19."
        note = storage.create(self.root, "note", "Backup window", claim + "\n" + removed)
        line = storage.read_record(note)["body_start"]
        ref = {"path": note.relative_to(self.root).as_posix(), "line": line, "quote": claim}
        write["sources"] = [ref]
        call("plan_gantt", {**write, "start": "2027-03-20"}, expect_error=True)
        call("plan_gantt", {**write, "sources": [{**ref, "quote": "Wrong quote"}]}, expect_error=True)
        saved = call("plan_gantt", write)
        current = call("plan_read", {**read, "compact": True})["items"][0]["outcome"]
        self.assertEqual((current["start"], current["actor"]), ("2027-03-01", "ai"))
        self.assertEqual(current["sources"][0]["quote"], claim)
        del write["start"]
        write["revision"] = saved["revision"]
        self.assertFalse(call("plan_gantt", write)["changed"])
        call("plan_gantt", {**write, "start": None, "sources": []}, expect_error=True)
        clear = call("plan_gantt", {**write, "start": None, "reason": "Replan",
                                   "sources": [{**ref, "line": line + 1, "quote": removed}]})
        outcome = call("plan_read", read)["items"][0]["outcome"]
        self.assertTrue(clear["changed"])
        self.assertEqual([e["start"] for e in outcome["history"]], ["2027-03-01", None])
        self.assertEqual(outcome["due"], "2027-03-19")
        manual = planning_request(self.root, "/api/plan/outcome", {
            "id": self.plan["id"], "ownerKey": scope["owner_key"], "revision": clear["revision"],
            "mode": "deadline", "start": "2027-03-11", "due": "2027-03-19",
        }, post=True)
        call("plan_gantt", {**write, "start": "2027-03-01", "revision": manual["revision"]}, expect_error=True)
        self.assertEqual(call("plan_read", read)["items"][0]["outcome"]["start"], "2027-03-11")
