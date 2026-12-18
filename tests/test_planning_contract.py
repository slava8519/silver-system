"""Cross-check CLI and MCP on the three coexisting practice directions."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import unittest

from examples.planning_vault import generate
from second_brain.mcp_server import SecondBrainMCPServer, tool_definitions
from second_brain.okr.api import KeyResults
from second_brain.planning.api import set_scope


class PlanningContractTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = generate(Path(tmp.name) / "Practice")
        self.server = SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)

    def cli(self, *args: str) -> dict[str, Any]:
        result = subprocess.run(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), *args],
            text=True, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def call(self, action: str, *, tool: str = "plan_read", **args: Any) -> dict[str, Any]:
        reply = self.server.call_tool(tool, {"action": action, **args})
        wire = reply["content"][0]["text"]
        self.assertFalse(reply["isError"], wire[:240])
        self.assertLessEqual(len(wire.encode()), args.get("max_chars", 8800))
        return reply["structuredContent"]

    def test_discovery_and_summary_across_all_practice_directions(self) -> None:
        tools = {t["name"]: t for t in tool_definitions()}
        plan = tools["plan_read"]
        self.assertTrue(plan["annotations"]["readOnlyHint"])
        properties = plan["inputSchema"]["properties"]
        self.assertTrue({"summary", "task_history"} <= set(properties["action"]["enum"]))
        self.assertEqual(set(properties["field"]["enum"]), {"start", "baseline", "due", "forecast", "completed", "all"})
        self.assertEqual(set(properties["history_offsets"]["properties"]), {"due", "forecast", "completed"})
        self.assertEqual(properties["as_of"]["type"], "string")
        self.assertTrue({"status", "include_counts"} <= properties.keys())
        top = self.call("list", status="active", include_counts=True, limit=1)
        self.assertEqual(top["items"], self.cli("plan-list", "--status", "active", "--include-counts",
                                               "--limit", "1")["items"])
        largest, = top["items"]
        self.assertEqual(largest["taskCount"], 3)
        board = self.call("view", plan_id=largest["id"], include_objectives=False)
        self.assertEqual(len({t["direction"] for t in board["items"]}), 3)
        self.assertEqual((board["pageSize"], board["totalMatching"]), (3, 3))
        for task in board["items"]:
            with self.subTest(task=task["title"]):
                direction = task["direction"]
                result = self.call("summary", plan_id=largest["id"], direction=direction)
                self.assertEqual(result, self.cli("plan-summary", largest["id"], "--direction", direction))
                self.assertTrue(result["complete"])
                self.assertEqual((result["uniqueTasks"], result["withoutCompleted"]), (1, 1))
                if task.get("project"):
                    selected = self.call("task_list", project_id=task["project"])
                    self.assertEqual([t["id"] for t in selected["items"]], [task["id"]])

    def test_summary_exclusions_page_has_the_same_ids_and_counts_as_cli(self) -> None:
        plan_id = self.call("list", limit=1)["items"][0]["id"]
        tasks = self.call("view", plan_id=plan_id)["items"]
        for task in tasks:
            revision = self.call("summary", plan_id=plan_id)["revision"]
            set_scope(self.root, plan_id, "task", task["id"], "Перенос", revision)
        expected = {task["id"] for task in tasks}
        found = set()
        for offset in range(len(expected)):
            page = self.call("summary", plan_id=plan_id, include_exclusions=True, limit=1, offset=offset)
            self.assertEqual(page, self.cli("plan-summary", plan_id, "--include-exclusions",
                                            "--limit", "1", "--offset", str(offset)))
            self.assertEqual(page["excluded"], len(expected))
            row, = page["excludedWork"]["items"]
            found.add(row["id"])
        self.assertEqual(found, expected)

    def test_preserve_normal_creation_and_schedule_across_clients(self) -> None:
        plan = self.call("list", include_counts=True, limit=1)["items"][0]
        tasks = self.call("view", plan_id=plan["id"], include_objectives=False)["items"]
        for task in tasks:
            with self.subTest(task=task["title"]):
                args = dict(title="Проверка", direction=task["direction"], due="2028-04-04",
                            request_id="test-" + task["id"])
                rejected = self.server.call_tool("task_manage", {"action": "create", "dry_run": True, **args})
                self.assertTrue(rejected["isError"])
                self.assertEqual(self.call("task_list", direction=task["direction"], match="Проверка")["total"], 0)
                created = self.call("create", tool="task_manage", **args)
                key = created["id"]
                schedule = dict(id=key, field="due", value="2028-04-06")
                preview = self.call("schedule", tool="task_manage", **schedule)
                apply = {**schedule, "revision": preview["revision"]}
                blocked = self.server.call_tool("task_manage", {"action": "schedule", "dry_run": True, **apply})
                self.assertTrue(blocked["isError"])
                self.assertEqual(self.call("task_history", id=key)["total"], 0)
                self.assertTrue(self.call("schedule", tool="task_manage", **apply)["changed"])
                self.assertTrue(self.call("schedule", tool="task_manage", **apply)["replayed"])
                detail = self.call("task_show", task_id=key)
                self.assertEqual((detail["dueHistoryTotal"], detail["scheduleHistoryTotal"]), (1, 0))
                history = self.call(**detail["historyHint"]["arguments"])
                self.assertEqual(history["items"], self.cli("task-history", key)["items"])
                self.assertEqual(self.cli("task-history", key, "--field", "forecast")["total"], 0)
                combined = self.call("task_history", task_id=key, field="all", as_of="2020-03-01T04:30Z")
                self.assertEqual(combined, self.cli("task-history", key, "--field", "all", "--as-of", "2020-03-01T04:30Z"))
                self.assertEqual(combined["histories"]["due"]["total"], 1)
                self.assertEqual(self.cli("task-history", key, "--field", "all", "--due-offset", "1")
                                 ["histories"]["due"]["items"], [])
                entry, = history["items"]
                self.assertNotIn("line", entry)
                self.assertEqual((entry["before"], entry["after"]), ("2028-04-04", "2028-04-06"))
                self.assertEqual(entry["revision"], preview["revision"])
                self.assertTrue((self.root / entry["path"]).is_file())

    def test_project_membership_can_be_checked_without_opening_individual_cards(self) -> None:
        plan = self.call("list", include_counts=True, limit=1)["items"][0]
        tasks = self.call("view", plan_id=plan["id"], include_objectives=False)["items"]
        service = KeyResults(self.root)
        objective = service.create_objective("Готовность", plan_id=plan["id"], direction=tasks[0]["direction"])
        kr = service.create("Сверка", objective_id=objective["id"], unit="%", task_ids=[t["id"] for t in tasks])
        expected = {task["id"]: task.get("project") for task in tasks}
        linked: list[dict[str, Any]] = []
        while True:
            page = self.call("show", tool="okr_read", id=kr["id"], section="tasks", limit=2, offset=len(linked))
            linked.extend(page["tasks"])
            if not page["truncated"]:
                self.assertNotIn("nextOffset", page)
                break
            self.assertEqual(page["nextOffset"], len(linked))
            self.assertLess(len(linked), len(tasks))
        for rows in (linked, self.cli("okr-show", kr["id"])["tasks"], self.call("show", tool="okr_read", id=kr["id"])["tasks"]):
            self.assertEqual({row["id"]: row.get("project") for row in rows}, expected)
        for project in set(expected.values()) - {None}:
            assert project is not None
            filters = dict(plan_id=plan["id"], result_id=kr["id"], project_id=project)
            summary = self.call("summary", **filters)
            self.assertEqual(summary, self.cli("plan-summary", "--plan", plan["id"], "--kr", kr["id"], "--project", project))
            self.assertEqual(summary["uniqueTasks"], sum(row.get("project") == project for row in linked))
