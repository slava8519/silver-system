"""Follow plan_read cursors through the MCP server and compare with unpaged synthetic inputs."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Gantt, OffplanGantt, Planning
from second_brain.projects import api as projects


BUDGETS = (1000, 1500, 4000, 8500, 8800, 9000, 40000)
DIRECTIONS = ("ИТ-проекты", "Личное", "Парфюмерия")
LONG = 'Строка "с кавычками" \\ и эмодзи 🪻 ' * 60


def task(number, *, project=None):
    return {"id": f"t{number}", "title": f"Задача {number} · {LONG[:145]}",
            "direction": DIRECTIONS[number % 3], "project": project,
            "path": f"Tasks/task-{number}.md"}


def board():
    tasks = [task(i) for i in range(23)]
    goals = [{"id": f"g{i}", "title": f"Цель {i} {LONG[:80]}", "direction": DIRECTIONS[i % 3],
              "results": [{"id": f"r{i}", "title": f"КР {i} {LONG[:55]}", "taskIds": [f"t{i}"]}]}
             for i in range(11)]
    return {"id": "p", "title": "План", "path": "Plans/p.md", "revision": "a" * 64,
            "plan": {"id": "p", "revision": "a" * 64}, "historical": False,
            "objectives": goals, "items": tasks}


class PlanContinuations(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.server = mcp_server.SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)

    def read(self, action, budget, **args):
        request = {"action": action, "compact": True, **args}
        if budget is not None:
            request["max_chars"] = budget
        response = self.server.call_tool("plan_read", request)
        wire = response["content"][0]["text"]
        self.assertFalse(response["isError"], (request, wire[:150]))
        # Measure the actual serialized wire representation including escaping and cursors.
        self.assertLessEqual(len(wire.encode("utf-8")), budget or 8800, request)
        self.assertEqual(json.loads(wire), response["structuredContent"])
        return response["structuredContent"]

    def task_pages(self, action, budget, *, limit, **args):
        offset = 0
        pages = []
        while True:
            page = self.read(action, budget, limit=limit, offset=offset, **args)
            pages.append(page)
            count = len(page["items"])
            self.assertLessEqual(count, limit)
            if not page["truncated"]:
                self.assertNotIn("nextOffset", page)
                return pages
            self.assertGreater(count, 0)
            self.assertEqual(page["nextOffset"], offset + count)
            offset = page["nextOffset"]
            self.assertLess(offset, 500, "cursor did not terminate for a small input")

    def test_large_project_defaults_to_full_fields_and_respects_explicit_limits(self) -> None:
        step = "Сверить журнал. " * 330
        for label in DIRECTIONS:
            with self.subTest(direction=label):
                area = storage.read_record(storage.create(self.root, "direction", label))["id"]
                project = storage.read_record(storage.create(
                    self.root, "project", label, direction=area, next_step=step,
                ))["id"]
                task = Planning(self.root).create_task("Сверка", project=project)
                args = {"action": "project_gantt", "id": project, "limit": 20}
                reply = self.server.call_tool("plan_read", args)
                wire = reply["content"][0]["text"]
                self.assertFalse(reply["isError"], wire[:150])
                self.assertGreater(len(wire.encode()), 8800)
                data = reply["structuredContent"]
                self.assertEqual(json.loads(wire), data)
                self.assertEqual(data, self.server.call_tool("plan_read", dict(args, compact=False))["structuredContent"])
                self.assertEqual(data["project"]["nextStep"], step)
                self.assertEqual(data["items"][0]["revision"], task["revision"])
                for options in ({"compact": True}, {"max_chars": 8800}, {"compact": False, "max_chars": 8800}):
                    denied = self.server.call_tool("plan_read", {**args, **options})
                    self.assertTrue(denied["isError"])
                    self.assertIn("max_chars", denied["content"][0]["text"])
                small = self.read("project_gantt", 40000, id=project, limit=20)
                self.assertEqual(small["items"][0]["id"], task["id"])
                self.assertNotIn("revision", small["items"][0])
                Planning(self.root).create_task("Повторная сверка", project=project)
                first = self.server.call_tool("plan_read", dict(args, limit=1))["structuredContent"]
                self.assertEqual(first["nextOffset"], 1)
                second = self.read("project_gantt", 40000, id=project, limit=1, offset=1, compact=False)
                self.assertFalse(second["truncated"])
                self.assertNotEqual(first["items"][0]["id"], second["items"][0]["id"])

    def test_view_reassembles_tasks_and_goals_with_independent_cursors(self):
        raw = board()
        expected_tasks = [row["id"] for row in raw["items"]]
        expected_goals = [(g["id"], g["results"][0]["id"]) for g in raw["objectives"]]
        with patch.object(Gantt, "view", return_value=raw):
            for budget in (*BUDGETS, None):
                with self.subTest(budget=budget):
                    pages = self.task_pages("view", budget, limit=5, id="p")
                    tasks = [row["id"] for page in pages for row in page["items"]]
                    self.assertEqual(tasks, expected_tasks)
                    for page in pages:
                        self.assertEqual(page["itemsTotal"], len(expected_tasks))
                        self.assertEqual(page["objectivesTotal"], len(expected_goals))
                        self.assertEqual(page["revision"], raw["revision"])
                    self.assertTrue(all(p.get("objectivesOmitted") and "objectives" not in p for p in pages[1:]))
                    page = pages[0]
                    goals = list(page["objectives"])
                    while page.get("objectivesTruncated"):
                        # Zero is a valid first cursor when the first task took most of the budget.
                        self.assertEqual(page["nextObjectivesOffset"], len(goals))
                        page = self.read("view", budget, id="p", objectives_offset=page["nextObjectivesOffset"], limit=3)
                        self.assertTrue(page["objectivesOnly"])
                        self.assertNotIn("items", page)
                        self.assertNotIn("nextOffset", page)
                        self.assertTrue(page["objectives"])
                        self.assertLessEqual(len(page["objectives"]), 3)
                        goals.extend(page["objectives"])
                        self.assertLessEqual(len(goals), len(expected_goals))
                    self.assertNotIn("nextObjectivesOffset", page)
                    self.assertEqual([(g["id"], g["results"][0]["id"]) for g in goals], expected_goals)

    def test_tree_preserves_branch_keys_and_the_unassigned_tail(self):
        raw = board()
        raw["objectives"][1]["results"][0]["taskIds"].append("t0")
        expected = []
        for i in range(11):
            expected.extend([f"objective/g{i}", f"result/r{i}"])
            if i == 1:
                expected.append("r1/task/t0")  # Same task has two distinct occurrences.
            expected.append(f"r{i}/task/t{i}")
        expected += ["outside", *(f"outside/task/t{i}" for i in range(11, 23))]
        with patch.object(KeyResults, "board", return_value=raw):
            for budget in (*BUDGETS, None):
                with self.subTest(budget=budget):
                    pages = self.task_pages("tree", budget, limit=12, plan_id="p")
                    self.assertEqual([row["key"] for page in pages for row in page["items"]], expected)
                    for page in pages:
                        self.assertEqual(page.get("totalMatching", page["total"]), len(expected))
                    branch = self.task_pages("tree", budget, limit=1, plan_id="p", result_id="r1")
                    self.assertEqual([row["key"] for page in branch for row in page["items"]],
                                     ["result/r1", "r1/task/t0", "r1/task/t1"])

            full = self.task_pages("tree", 1000, limit=12, plan_id="p", compact=False)
            self.assertEqual([row["key"] for page in full for row in page["items"]], expected)

    def walk_columns(self, action, budget, columns, *, limit, **args):
        def identity(key, row):
            if key == "projectCandidates":
                return row["directionId"], tuple(row["entryIds"])
            if key == "okrCandidates":
                return row["taskId"], row["krId"], row["krRevision"]
            return row["id"]

        expected = {key: [identity(key, row) for row in rows] for key, rows in columns.items()}
        actual = {key: [] for key in columns}
        total = sum(map(len, expected.values()))
        offset = 0
        while True:
            page = self.read(action, budget, offset=offset, limit=limit, **args)
            returned = sum(len(page[key]) for key in columns)
            self.assertLessEqual(returned, limit)
            self.assertEqual(page["totalReturned"], returned)
            self.assertEqual(page["offset"], offset)
            for key, ids in expected.items():
                self.assertEqual(page[key + "Total"], len(ids))
                actual[key].extend(identity(key, row) for row in page[key])
                self.assertEqual(actual[key], ids[:len(actual[key])])
            self.assertEqual(page["truncated"], offset + returned < total)
            if not page["truncated"]:
                self.assertNotIn("nextOffset", page)
                break
            self.assertGreater(returned, 0)
            self.assertEqual(page["nextOffset"], offset + returned)
            offset = page["nextOffset"]
        self.assertEqual(actual, expected)
        end = self.read(action, budget, limit=limit, offset=total, **args)
        self.assertFalse(end["truncated"])
        self.assertNotIn("nextOffset", end)
        self.assertFalse(any(end[key] for key in columns))

    def test_work_suggestions_preserve_both_uneven_columns_before_limiting(self):
        candidates = {
            "projectCandidates": [{"kind": "direction_initiative", "suggestedTitle": f"Проект {i}",
                                   "directionId": DIRECTIONS[i % 3], "entryIds": [f"entry{i}"],
                                   "evidence": [{"line": 2, "text": LONG}]} for i in range(7)],
            "okrCandidates": [{"kind": "task", "taskId": f"task{i}", "krId": f"kr{i % 3}",
                               "krRevision": "b" * 64, "taskTitle": LONG} for i in range(26)],
        }

        def provide(root, *, limit, **kwargs):
            return {"summary": {k + "Total": len(rows) for k, rows in candidates.items()},
                    **{k: rows[:limit] for k, rows in candidates.items()}}

        with patch.object(projects, "work_suggestions", side_effect=provide):
            for budget in (*BUDGETS, None):
                with self.subTest(budget=budget):
                    self.walk_columns("work_suggestions", budget, candidates, limit=5, plan_id="p")
            self.walk_columns("work_suggestions", 40000, candidates, limit=5, plan_id="p", compact=False)

    def test_offplan_single_large_project_reassembles_with_standalone_tasks(self) -> None:
        members = [task(i, project="project") for i in range(24)]
        standalone = [task(i) for i in range(24, 30)]
        columns = {
            "projects": [{"id": "project", "title": "Большой проект", "brief": LONG, "tasks": members}],
            "standaloneTasks": standalone, "items": [*members, *standalone],
            "standaloneResults": [{"id": f"free{i}", "title": LONG, "taskIds": [f"t{j}" for j in range(500)]}
                                  for i in range(4)],
            "activeKeyResults": [{"id": f"kr{i}", "title": LONG} for i in range(7)],
            "directions": [{"id": d, "title": d} for d in DIRECTIONS],
            "activePlans": [{"id": "plan", "title": "Общий план"}],
        }
        with patch.object(OffplanGantt, "view", return_value={"scope": "offplan", **columns}):
            for budget in (*BUDGETS, None):
                with self.subTest(budget=budget):
                    self.walk_columns("offplan_gantt", budget, columns, limit=9, include_standalone=True)

    def test_explicit_limit_on_small_offplan_is_shared_across_columns(self) -> None:
        direction = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        project = storage.read_record(storage.create(self.root, "project", "Альфа", direction=direction))["id"]
        Planning(self.root).create_task("Обновить", project=project, direction=direction)
        raw = OffplanGantt(self.root).view()
        keys = ("projects", "standaloneTasks", "items", "activeKeyResults", "directions", "activePlans", "standaloneResults")
        for compact in (True, False):
            self.walk_columns("offplan_gantt", 40000, {key: raw[key] for key in keys}, limit=1, compact=compact)

    def test_three_directions_no_goals_and_no_synthetic_outside_branch(self):
        service = Planning(self.root)
        plan = service.create_plan("План без целей")
        expected = []
        for label in DIRECTIONS:
            direction = storage.read_record(storage.create(self.root, "direction", label))["id"]
            item = service.create_task(label + " · запись", direction=direction)
            service.add_task(plan["id"], item["id"])
            expected.append(item["id"])
        for action in ("view", "tree"):
            pages = self.task_pages(action, 1000, limit=1, id=plan["id"])
            rows = [item for page in pages for item in page["items"]]
            self.assertCountEqual([row["id"] for row in rows], expected)
            self.assertEqual(len(pages), 3)

    def test_oversized_atomic_entry_requires_explicit_error_and_retry(self):
        raw = board()
        raw["items"][3]["exclusion"] = {"kind": "task", "reason": LONG}
        with patch.object(Gantt, "view", return_value=raw):
            first = self.read("view", 4000, id="p", limit=3, include_objectives=False)
            self.assertEqual(first["nextOffset"], 3)
            args = {"action": "view", "id": "p", "compact": True, "offset": first["nextOffset"], "max_chars": 1000}
            response = self.server.call_tool("plan_read", args)
            self.assertTrue(response["isError"])
            self.assertIn("max_chars", response["content"][0]["text"])
            resumed = self.read("view", 40000, id="p", offset=first["nextOffset"])
            self.assertEqual(resumed["items"][0]["id"], "t3")
            self.assertEqual(resumed["items"][0]["exclusion"]["reason"], LONG)
