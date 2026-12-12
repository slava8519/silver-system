"""Plan filters and the per-board header catalogue use original record identities."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Cycles, Gantt, Planning, set_scope
from second_brain.okr.api import KeyResults


class BoardScopeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name))
        self.server = SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)
        pl = Planning(self.root)
        self.key = KeyResults(self.root)
        self.plan = pl.create_plan("Cycle")["id"]
        self.dirs = [storage.read_record(storage.create(self.root, "direction", d))["id"]
                     for d in ("ИТ", "Личное", "Парфюмерия")]
        self.project_path = storage.create(self.root, "project", "Platform", direction=self.dirs[0])
        self.project = storage.read_record(self.project_path)["id"]
        self.tasks = [pl.create_task("Release", project=self.project)["id"],
                      pl.create_task("Review", direction=self.dirs[0])["id"],
                      pl.create_task("Read", direction=self.dirs[1])["id"]]
        self.goal = self.key.create_objective("Launch", plan_id=self.plan, direction=self.dirs[0])["id"]
        kr = self.key.create("Done", objective_id=self.goal, task_ids=self.tasks)
        self.result = kr["id"]
        self.key.context_project(self.result, self.project, present=True, revision=self.key.show(self.result)["revision"])

    def call(self, **args):
        reply = self.server.call_tool("plan_read", {"action": "view", "id": self.plan, **args})
        self.assertFalse(reply["isError"], reply.get("content"))
        return reply["structuredContent"]

    def test_intersections_and_pagination_in_full_and_compact_views(self):
        for historical in (False, True):
            if historical:
                cycles = Cycles(self.root)
                cycles.close(self.plan, cycles.preview(self.plan)["revision"])
            self.assertIn("tree", self.call(compact=False))
            for compact in (True, False):
                for args, expected in [
                    ({"objective_id": self.goal}, self.tasks),
                    ({"direction": self.dirs[0], "objective_id": self.goal}, self.tasks[:2]),
                    ({"direction": self.dirs[0], "result_id": self.result}, self.tasks[:2]),
                    ({"project_id": self.project, "result_id": self.result}, self.tasks[:1]),
                    ({"direction": self.dirs[1]}, self.tasks[2:]),
                    ({"direction": self.dirs[1], "objective_id": self.goal}, self.tasks[2:]),
                    ({"direction": self.dirs[1], "result_id": self.result}, self.tasks[2:]),
                    ({"direction": self.dirs[2], "objective_id": self.goal}, []),
                ]:
                    with self.subTest(historical=historical, compact=compact, filters=args):
                        ids = []
                        while True:
                            page = self.call(compact=compact, limit=1, offset=len(ids), **args)
                            self.assertEqual(page["itemsTotal"], len(expected))
                            ids.extend(item["id"] for item in page["items"])
                            if not page["truncated"]:
                                break
                            self.assertEqual(page["nextOffset"], len(ids))
                        self.assertEqual(ids, expected)

    def test_excluded_result_remains_visible_with_its_members_and_decision(self):
        set_scope(self.root, self.plan, "key_result", self.result, "Позже", self.call()["revision"])
        for compact in (True, False):
            page = self.call(compact=compact, result_id=self.result)
            self.assertEqual([row["id"] for row in page["items"]], self.tasks)
            self.assertTrue(page["objectives"][0]["results"][0]["exclusion"])

    def test_one_scan_fresh_next_request_and_conflicting_ids(self):
        gantt = Gantt(self.root)
        with patch.object(storage, "read_header", wraps=storage.read_header) as reader:
            gantt.view(self.plan)
            # Direct task and context link validation still checks each link target.
            self.assertEqual(reader.call_count, len(list(storage.iter_markdown_paths(self.root))) + len(self.tasks) + 1)
        moved = self.root / "Notes" / "renamed.md"
        self.project_path.rename(moved)
        moved.write_text(moved.read_text().replace("Platform", "Rediscovered"))
        self.assertEqual(gantt.view(self.plan)["items"][0]["projectTitle"], "Rediscovered")
        self.project_path.write_bytes(moved.read_bytes())
        with self.assertRaises((storage.ConflictError, ValueError)):
            gantt.view(self.plan)
