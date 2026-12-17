"""Regression cases for scope and pagination of the monthly plan surface."""

from argparse import Namespace
import json
import subprocess
import sys
import unittest

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.interfaces.cli.gantt_report_cli import report_page
from second_brain.interfaces.mcp.mcp_plan_budgets import budget_plan_view
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Planning

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class ReportPageTests(unittest.TestCase):
    def test_paginate_snapshots_and_standalone_goals(self):
        goals = [{"id": str(i), "metrics": [], "results": []} for i in range(6)]
        goals[1]["metrics"].append({"id": "primary", "resultId": "r1", "measurement": None, "acceptedOn": "2023-08-03"})
        data = {"objectives": goals, "snapshotId": None,
                "snapshots": [{"id": str(i)} for i in range(7)]}
        for full in (False, True):
            seen, snapshots = [], []
            offset = 0
            while offset is not None:
                page = report_page(data, Namespace(result=None, limit=2, offset=offset, full=full))
                self.assertEqual((page["resultsTotal"], page["rowsTotal"]), (0, 6))
                self.assertLessEqual(max(len(page["objectives"]), len(page["snapshots"])), 2)
                seen.extend(page["objectives"])
                snapshots.extend(page["snapshots"])
                offset = page["nextOffset"]
            self.assertEqual(seen, goals)
            self.assertEqual(snapshots, data["snapshots"])

    def test_compact_plan_distinguishes_delivered_and_waiting_for_acceptance(self):
        view = {"items": [], "objectives": [{"id": "o1", "title": "Launch", "results": [
            {"id": "r1", "title": "Prototype", "taskIds": [], "progress": {
                "value": "100", "readinessBasis": "work", "awaitingAcceptance": True}},
            {"id": "r2", "title": "Review", "taskIds": [], "progress": {
                "value": "100", "readinessBasis": "delivery", "awaitingAcceptance": False}},
        ], "progress": {"value": "100", "hasEstimates": True}}]}
        goal, = budget_plan_view(view, compact=True, objectives_offset=0)["objectives"]
        self.assertTrue(goal["hasEstimates"])
        a, b = goal["results"]
        self.assertTrue(a["awaitingAcceptance"])
        self.assertEqual((a["readinessBasis"], b["readinessBasis"]), ("work", "delivery"))

    def test_select_goal_including_transfers(self):
        data = {"objectives": [], "snapshots": [], "snapshotId": None, "transfers": [
            {"ownerKey": "result/r1", "objectiveId": "o1"}, {"ownerKey": "objective/o2"},
            {"ownerKey": "result/other"}]}
        for index, key in enumerate(("o1", "o2")):
            args = Namespace(result=None, objective=key, limit=2, offset=0, full=False)
            self.assertEqual(report_page(data, args)["transfers"], [data["transfers"][index]])


class ReportMCPTests(MCPServerFixture):
    def test_scope_and_write_guards(self):
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)
        call = self._call_helper(server)
        keys = KeyResults(self.root)
        plan = Planning(self.root).create_plan("Travel and samples")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "Research"))["id"]
        empty = keys.create_objective("Standalone", plan_id=plan, direction=area)["id"]
        for title in ("Travel", "Collection"):
            goal = keys.create_objective(title, plan_id=plan, direction=area)["id"]
            keys.create("Prepare " + title, objective_id=goal, target="2", unit="items")
        base = {"id": plan, "action": "report", "date": "2024-08-19"}
        single = call("plan_read", {**base, "objective_id": empty})
        self.assertEqual([o["id"] for o in single["objectives"]], [empty])
        self.assertEqual(single["resultsTotal"], 0)
        first = call("plan_read", {**base, "limit": 1})
        self.assertEqual(first["nextOffset"], 1)
        self.assertEqual(len(first["objectives"]), 1)
        call("plan_read", {**base, "result_id": ""}, expect_error=True)
        call("plan_read", {**base, "direction": area}, expect_error=True)
        metrics = {"id": plan, "action": "metrics", "objective_id": goal}
        response = call("plan_read", metrics)
        self.assertFalse(response["historical"])
        row, = response["items"]
        self.assertEqual(row["objectiveId"], goal)
        write = {**base, "revision": single["revision"], "action": "save_report"}
        for extra in ({"plan_id": empty}, {"result_id": ""}, {"objective_id": goal}, {"snapshot_id": "x"}):
            call("plan_gantt", {**write, **extra}, expect_error=True)
        self.assertEqual(call("plan_read", base)["snapshotsTotal"], 0)

    def test_outcome_cli_preserves_multiple_sources_and_rejects_misaligned_citations(self):
        plan = Planning(self.root).create_plan("Garden")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "Home"))["id"]
        goal = KeyResults(self.root).create_objective("Planting", plan_id=plan, direction=area)["id"]
        owner = "objective/" + goal
        cli = [sys.executable, "-m", "second_brain", "--vault", str(self.root)]
        read = [*cli, "gantt-outcomes", plan, "--owner-key", owner]
        initial = json.loads(subprocess.check_output(read))
        write = [*cli, "gantt-outcome", plan, owner, "--mode", "deadline", "--due-quarter", "2024-Q2",
                 "--confirmed-on-time", "--revision", initial["revision"]]
        for name, line in (("Plan", "Agreed deadline Q2 2024."), ("Review", "Planting completed on time.")):
            note = storage.create(self.root, "note", name, line)
            write.extend(["--source", note.relative_to(self.root).as_posix(), "--line",
                          str(storage.read_record(note)["body_start"]), "--quote", line])
        self.assertNotEqual(subprocess.run(write[:-2], capture_output=True).returncode, 0)
        self.assertEqual(json.loads(subprocess.check_output(read)), initial)
        saved = json.loads(subprocess.check_output(write))
        result = json.loads(subprocess.check_output(read))
        self.assertEqual(result["revision"], saved["revision"])
        outcome = result["items"][0]["outcome"]
        self.assertEqual(len(outcome["sources"]), 2)
        self.assertTrue(outcome["confirmedOnTime"])
