"""Public CLI contracts for changing live plans, OKR links, and project decisions."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from second_brain.__main__ import command_line, run
from second_brain.core.api import ConflictError


class PlanChangeCLI(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "Учебное хранилище"
        self.parser = command_line()
        self.cli("init")
        self.direction = self.cli("create", "direction", "ИТ")["id"]
        self.project = self.cli("create", "project", "Восстановление", "--direction", self.direction)["id"]
        self.plan = self.cli("plan-create", "Квартал")["id"]
        self.task = self.cli("task-create", "Восстановить базу", "--project", self.project)["id"]
        self.quote = "2026-11-20 заказчик принял результат восстановления."
        note = self.cli("create", "note", "Протокол приёмки", "--body", self.quote)
        line = self.cli("search", self.quote, "--brief", "--limit", "1")["items"][0]["start"]
        self.source = ("--source", note["path"], "--line", str(line), "--quote", self.quote)

    def cli(self, *args: str) -> dict[str, Any]:
        return run(self.parser.parse_args(["--vault", str(self.root), *args]))

    def plan_revision(self, plan_id: str) -> str:
        return self.cli("plan-summary", plan_id)["revision"]

    def result(self) -> str:
        goal = self.cli("okr-objective-create", "Сохранность данных", "--plan", self.plan,
                        "--direction", self.direction, "--request-id", "goal")
        return self.cli("okr-create", "Успешное восстановление", "--objective-id", goal["id"],
                        "--request-id", "result", "--unit", "мин")["id"]

    def test_move_checks_both_plans_and_replay_does_not_duplicate(self) -> None:
        add = ("plan-add", self.plan, self.task)
        with self.assertRaises(ValueError):
            self.cli(*add, "--preview")
        row = ("plan-show", self.plan, "--task", self.task)
        current = self.cli(*row)
        self.assertEqual((current["status"], current["total"]), ("active", 0))
        add += ("--revision", current["revision"])
        proposed = self.cli(*add, "--preview")
        self.assertFalse(proposed["applied"])
        self.assertEqual(self.cli(*row)["total"], 0)
        self.assertEqual((proposed["links"], proposed["results"], proposed["goals"]), ([], [], []))
        self.assertEqual(proposed["before"], proposed["after"])
        saved = self.cli(*add, "--token", proposed["token"])
        self.assertEqual((saved["id"], saved["taskId"], saved["token"]), (self.plan, self.task, proposed["token"]))
        self.assertTrue(saved["applied"] and saved["present"] and saved["changed"])
        self.assertNotEqual(saved["revision"], current["revision"])
        added = self.cli(*row)
        self.assertEqual((added["total"], added["revision"]), (1, saved["revision"]))
        target = self.cli("plan-create", "Следующий квартал")
        move = ("plan-remove", self.plan, self.task, "--revision", self.plan_revision(self.plan),
                "--target-plan", target["id"])
        with self.assertRaises(ValueError):
            self.cli(*move)
        move += ("--target-revision", target["revision"])
        preview = self.cli(*move)
        self.assertTrue(preview["direct"])
        self.assertFalse(preview["applied"])
        with self.assertRaises(ConflictError):
            self.cli(*move, "--token", "incorrect")
        other = self.cli("task-create", "Проверка отката")["id"]
        self.cli("plan-add", target["id"], other, "--revision", target["revision"])
        with self.assertRaises(ConflictError):
            self.cli(*move, "--token", preview["token"])
        self.assertEqual(self.cli("plan-show", self.plan, "--task", self.task)["total"], 1)
        self.assertEqual(self.cli("plan-show", target["id"], "--task", self.task)["total"], 0)
        move = (*move[:-1], self.plan_revision(target["id"]))
        token = self.cli(*move)["token"]
        saved = self.cli(*move, "--token", token)
        self.assertEqual(saved["targetRevision"], self.plan_revision(target["id"]))
        self.assertTrue(self.cli(*move, "--token", token)["replayed"])
        self.assertEqual(self.cli("plan-show", target["id"], "--task", self.task)["total"], 1)
        self.assertEqual(self.cli("plan-show", self.plan)["total"], 0)
        remove = ("plan-remove", target["id"], self.task, "--revision", saved["targetRevision"])
        self.cli(*remove, "--token", self.cli(*remove)["token"])
        self.assertEqual(self.cli("plan-show", target["id"])["total"], 1)
        self.assertEqual(self.cli("task-show", self.task)["id"], self.task)
        self.assertEqual(self.cli("check")["status"], "ok")

    def test_link_weight_and_unlink_use_reviewed_board_and_filter_before_paging(self) -> None:
        result = self.result()
        rev = self.cli("okr-show", result)["revision"]
        link = ("okr-link", result, self.task, "--revision", rev)
        preview = self.cli(*link, "--preview")
        self.assertEqual(self.cli("okr-show", result)["tasksTotal"], 0)
        linked = self.cli(*link, "--token", preview["token"])
        self.assertEqual(linked["tasksTotal"], 1)
        scoped = ("plan-show", self.plan, "--result", result, "--project", self.project, "--limit", "1")
        self.assertEqual(self.cli(*scoped, "--direction", self.direction)["items"][0]["id"], self.task)
        self.assertEqual(self.cli(*scoped, "--direction", "other")["total"], 0)
        weight = ("okr-weight", result, "--task", self.task, "--revision", linked["revision"], "--value")
        token = self.cli(*weight, "1", "--preview")["token"]
        with self.assertRaises(ConflictError):
            self.cli(*weight, "0.5", "--token", token)
        self.cli(*weight, "1", "--token", token)
        unlink = ("okr-unlink", result, self.task, "--revision", self.cli("okr-show", result)["revision"])
        preview = self.cli(*unlink, "--preview")
        self.assertTrue(preview["leavesPlan"])
        self.assertEqual(self.cli(*scoped)["total"], 1)
        self.cli(*unlink, "--token", preview["token"])
        self.assertEqual(self.cli(*scoped)["total"], 0)

    def test_inclusion_through_kr_already_satisfies_add_if_missing(self) -> None:
        result = self.result()
        link = ("okr-link", result, self.task, "--revision", self.cli("okr-show", result)["revision"])
        linked = self.cli(*link, "--token", self.cli(*link, "--preview")["token"])
        row = ("plan-show", self.plan, "--task", self.task)
        current = self.cli(*row)
        self.assertEqual([item["id"] for item in current["items"]], [self.task])
        add = ("plan-add", self.plan, self.task, "--revision", current["revision"])
        preview = self.cli(*add, "--preview")
        self.assertEqual((preview["changed"], preview["direct"]), (True, False))
        self.assertEqual([item["id"] for item in preview["links"]], [result])
        unlink = ("okr-unlink", result, self.task, "--revision", linked["revision"], "--preview")
        self.assertTrue(self.cli(*unlink)["leavesPlan"])
        # An explicit direct link changes what happens when the KR link is removed.
        self.cli(*add, "--token", preview["token"])
        self.assertFalse(self.cli(*unlink)["leavesPlan"])
        self.assertEqual(self.cli(*row)["total"], 1)

    def test_parent_scope_and_stale_child(self) -> None:
        child = self.cli("task-create", "Сверить строки")["id"]
        for task in (self.task, child):
            self.cli("plan-add", self.plan, task, "--revision", self.plan_revision(self.plan))
        rev = self.plan_revision(self.plan)
        parent = ("plan-parent", self.plan, child, "--parent", self.task, "--revision", rev)
        preview = self.cli(*parent, "--preview")
        due = ("task-due", child, "--date", "2026-11-20")
        self.cli(*due, "--apply", self.cli(*due)["revision"])
        with self.assertRaises(ConflictError):
            self.cli(*parent, "--token", preview["token"])
        self.cli(*parent, "--token", self.cli(*parent, "--preview")["token"])
        scope = ("plan-scope", self.plan, "task", child, "--revision", self.plan_revision(self.plan), "--exclude")
        check = self.cli(*scope, "Переезд", "--preview")
        self.assertEqual(check["parentId"], self.task)
        self.assertEqual(self.cli("plan-summary", self.plan)["excluded"], 0)
        with self.assertRaises(ConflictError):
            self.cli(*scope, "Иная причина", "--token", check["token"])
        self.cli(*scope, "Переезд", "--token", check["token"])
        self.assertEqual(self.cli("plan-summary", self.plan)["excluded"], 1)

    def test_cascade_checks_child_revision_and_confirmation(self) -> None:
        rev = self.cli("show", self.project, "--brief")["revision"]
        close = ("close-cascade", "project", self.project, "--revision", rev, "--date", "2026-11-20",
                 "--resolution", "cancelled", "--reason", "Владелец отменил запуск")
        preview = self.cli(*close)
        self.assertTrue(preview["dryRun"])
        self.assertEqual([task["id"] for task in preview["tasks"]], [self.task])
        with self.assertRaises(ValueError):
            self.cli(*close, "--apply", preview["cascadeRevision"])
        due = ("task-due", self.task, "--date", "2026-11-30")
        self.cli(*due, "--apply", self.cli(*due)["revision"])
        with self.assertRaises(ConflictError):
            self.cli(*close, "--owner-confirmed", "--apply", preview["cascadeRevision"])
        self.assertEqual(self.cli("show", self.project, "--brief")["revision"], rev)
        self.assertNotIn("resolution", self.cli("gantt-row", self.task))
        current = self.cli(*close, "--owner-confirmed")
        saved = self.cli(*close, "--owner-confirmed", "--apply", current["cascadeRevision"])
        self.assertEqual(saved["projectsUpdated"][0]["status"], "cancelled")
        self.assertEqual(saved["tasksUpdated"][0]["resolution"], "cancelled")
        self.assertIsNone(self.cli("task-schedule", self.task)["completed"])

    def test_single_resolution_requires_acceptance_evidence(self) -> None:
        rev = self.cli("gantt-row", self.task)["revision"]
        resolve = ("resolve-item", "task", self.task, "--revision", rev, "--date", "2026-11-20",
                   "--resolution", "accepted_by_stakeholder", "--reason", "Решение заказчика")
        with self.assertRaises(ValueError):
            self.cli(*resolve, "--owner-confirmed")
        accepted = self.cli(*resolve, *self.source)
        self.assertEqual(accepted["item"]["completed"], "2026-11-20")
        self.assertEqual(self.cli("gantt-row", self.task)["resolution"]["actor"], "ai")
        with self.assertRaises(ConflictError):
            self.cli(*resolve, *self.source)

    def test_criterion_weight_acceptance_and_evidence_history(self) -> None:
        kr = self.result()
        saved = self.cli("okr-criterion-add", kr, "Сверка", "--kind", "boolean", "--request-id", "check",
                         "--revision", self.cli("okr-show", kr)["revision"])
        cid = saved["criterion"]["id"]
        weight = self.cli("okr-criterion-weight", kr, cid, "--value", "1", "--revision", saved["revision"])
        self.assertEqual(weight["criterion"]["weight"], "1")
        decide = ("okr-criterion-resolve", kr, cid, "--resolution", "accepted_by_stakeholder",
                  "--date", "2026-11-20", "--reason", "Приёмка", "--revision", weight["revision"])
        with self.assertRaises(ValueError):
            self.cli(*decide)
        self.cli(*decide, *self.source)
        page = self.cli("okr-criterion-show", kr, cid, "--history", "resolutions")
        event, = page["items"]
        self.assertEqual((event["actor"], event["status"]), ("ai", "accepted_by_stakeholder"))
        self.assertEqual(event["source"]["quote"], self.quote)
        self.assertLess(len(json.dumps(page, ensure_ascii=False).encode()), 4096)

    def test_desk_event_preserves_evidence_and_checks_version(self) -> None:
        rev = self.cli("project-updates", self.direction)["revision"]
        desk = self.cli("project-update", self.direction, "--field", "desk", "--text", "Проверить приёмку",
                        "--revision", rev, *self.source)
        close = ("close-desk", self.direction, "--entry-id", desk["desk"][0]["entryId"],
                 "--date", "2026-11-20", "--resolution", "Восстановление принято")
        with self.assertRaises(ConflictError):
            self.cli(*close, "--revision", rev)
        closed = self.cli(*close, "--revision", desk["revision"])
        self.assertFalse(closed["desk"])
        self.assertEqual(closed["events"][0]["sources"][0]["quote"], self.quote)
