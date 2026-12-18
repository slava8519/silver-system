"""One physical card across active plans, with independent KR and scope decisions."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults, Progress
from second_brain.planning.api import (
    Cycles, Dependencies, Gantt, Planning, Schedule, change_membership, plan_edit,
    plan_summary, set_parent, set_scope,
)


class ActiveMembership(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Synthetic")
        self.planning = Planning(self.root)
        self.kr = KeyResults(self.root)
        self.progress = Progress(self.root)
        self.areas = [storage.read_record(storage.create(self.root, "direction", label))["id"]
                      for label in ("ИТ-проекты", "Личное", "Парфюмерия")]
        self.old, self.new, self.other = [self.planning.create_plan(title)["id"]
                                          for title in ("Q4 2026", "Q1 2027", "Год")]
        self.task = self.planning.create_task("1.2.1 Замены и согласование замен",
                                             direction=self.areas[0], due="2027-02-03")["id"]
        self.pickup = self.planning.create_task("Самовывоз", direction=self.areas[0], due="2027-01-20")["id"]
        self.planning.add_task(self.new, self.pickup)
        self.planning.add_task(self.other, self.task)
        self.server = SecondBrainMCPServer(self.root, lang="ru")
        self.addCleanup(self.server.close)

    def call(self, tool, **args):
        reply = self.server.call_tool(tool, args)
        self.assertFalse(reply.get("isError"), reply.get("content"))
        return reply["structuredContent"]

    def revision(self, plan_id):
        return self.planning.view(plan_id)["revision"]

    def move(self, **args):
        options = dict(plan_id=self.old, task_id=self.task, revision=self.revision(self.old),
                       target_plan_id=self.new, target_revision=self.revision(self.new), present=False)
        return change_membership(self.root, **{**options, **args})

    def files(self):
        return {p.relative_to(self.root): p.read_bytes() for folder in ("Tasks", "Plans", "Settings/State", "OKR")
                for p in (self.root / folder).rglob("*") if p.is_file()}

    def result(self, plan, tasks, title="1.2", direction=None):
        goal = self.kr.create_objective("Цель " + title, plan_id=plan, direction=direction or self.areas[0])
        return self.kr.create(title, objective_id=goal["id"], task_ids=tasks)["id"]

    def setup_quarter(self, partial):
        self.planning.add_task(self.old, self.task)
        self.planning.add_task(self.new, self.task)
        self.result(self.new, [self.pickup], "Самовывоз в Q1")
        deps = Dependencies(self.root)
        deps.link(self.task, self.pickup, actor="manual")
        schedule = Schedule(self.root)
        for field, value in (("start", "2026-12-28"), ("baseline", "2027-02-01"), ("forecast", "2027-02-03")):
            preview = schedule.preview(self.task, field, value, actor="manual")
            schedule.apply(self.task, field, value, preview["revision"], actor="manual")
        remaining = [self.planning.create_task(label, direction=self.areas[0])["id"]
                     for label in ("1.2.2 Заказы", "1.2.3 Платежи")]
        kr = self.result(self.old, [self.task, *remaining])
        def weight(value, task=None):
            self.progress.set_weight(kr, revision=self.kr.show(kr)["revision"], task_id=task, weight=value)
        weight(1)
        for key, share, value in zip([self.task, *remaining], ["0.25", "0.5", "0.25"], [0, 100, 49]):
            weight(share, key)
            self.progress.set_readiness(key, value=value, kind="fact", actor="manual", date="2026-10-12",
                                        reason="Приёмка", revision=self.planning.task(key)["revision"])
        self.assertEqual(self.kr.board(self.old)["progress"]["value"], "62.25")
        args = dict(action="set_scope", plan_id=self.old, revision=self.revision(self.old),
                    kind="task", row_id=self.task, reason="Перенос")
        proposal = self.call("plan_gantt", **args, dry_run=True)
        self.assertEqual((proposal["before"], proposal["after"]), ("62.25", "83"))
        self.call("plan_gantt", **args, token=proposal["token"])
        if partial:
            args = dict(action="unlink", id=kr, task_id=self.task, revision=self.kr.show(kr)["revision"])
            proposal = self.call("okr_manage", **args, dry_run=True)
            self.assertFalse(proposal["leavesPlan"])
            self.assertEqual(proposal["after"], "83")
            self.call("okr_manage", **args, token=proposal["token"])
        return kr, remaining

    def quarter(self, partial):
        kr, remaining = self.setup_quarter(partial)
        before = self.kr.board(self.old)
        self.assertEqual(before["progress"]["value"], "83")
        self.assertEqual(plan_summary(self.root, self.old)["excluded"], 1)
        old_progress = before["objectives"][0]["results"][0]["progress"]
        files, other = self.files(), self.revision(self.other)
        args = dict(action="remove_task", plan_id=self.old, revision=self.revision(self.old), task_id=self.task,
                    target_plan_id=self.new, target_revision=self.revision(self.new))
        preview = self.call("plan_gantt", **args)
        self.assertLess(len(json.dumps(preview, ensure_ascii=False).encode()), 6000)
        self.assertTrue(preview["targetAlreadyPresent"])
        self.assertEqual((preview["before"], preview["after"]), ("83", "83"))
        self.assertEqual(preview["predecessors"][0]["id"], self.pickup)
        self.assertEqual(files, self.files())
        receipt = self.call("plan_gantt", **args, token=preview["token"])
        self.assertTrue(receipt["applied"])
        committed = self.files()
        retry = self.call("plan_gantt", **args, token=preview["token"])
        self.assertTrue(retry["replayed"])
        self.assertFalse(retry["changed"])
        self.assertEqual(self.files(), committed)
        self.assertEqual(receipt["revision"], self.revision(self.old))
        self.assertEqual(receipt["targetRevision"], args["target_revision"])
        self.assertEqual(other, self.revision(self.other))
        self.assertFalse(self.move()["changed"])
        self.assertNotIn(self.task, [r["id"] for r in Planning(self.root).view(self.old)["items"]])
        gantt = self.call("plan_read", action="view", plan_id=self.old)
        self.assertEqual([r["id"] for r in gantt["items"]], remaining)
        self.assertNotIn(self.task, [r["id"] for r in gantt["tree"]])
        self.assertFalse(gantt.get("exclusions"))
        self.assertEqual(gantt["progress"]["value"], "83")
        summary = self.call("plan_read", action="summary", plan_id=self.old, include_exclusions=True)
        self.assertEqual((summary["uniqueTasks"], summary["excludedWork"]["total"]), (2, 0))
        result = KeyResults(self.root).board(self.old)["objectives"][0]["results"][0]
        self.assertEqual(result["taskIds"], remaining)
        self.assertEqual(result["taskWeights"], dict(zip(remaining, ["0.5", "0.25"])))
        self.assertNotIn(self.task, result["progress"]["effectiveWeights"])
        for task in remaining:
            self.assertEqual(result["progress"]["effectiveWeights"][task], old_progress["effectiveWeights"][task])
        self.assertEqual(result["progress"]["contributions"], old_progress["contributions"])
        self.assertEqual([t["id"] for t in self.kr.show(kr)["tasks"]], remaining)
        new = Gantt(self.root).view(self.new)
        self.assertEqual([r["id"] for r in new["items"]], [self.pickup, self.task])
        row, = [r for r in new["tree"] if r["id"] == self.task]
        self.assertIsNone(row["resultId"])
        self.assertEqual(new["items"][1]["revision"], preview["taskRevision"])
        args = dict(action="schedule", id=self.task, field="start", value="2027-01-21",
                    reason="Решение о старте после самовывоза", owner_confirmed=True)
        proposal = self.call("task_manage", **args)
        self.assertEqual(proposal["before"], "2026-12-28")
        self.call("task_manage", **args, revision=proposal["revision"])
        row = Gantt(self.root).view(self.new)["items"][1]
        self.assertEqual([row[k] for k in ("start", "baseline", "due", "forecast", "completed")],
                         ["2027-01-21", "2027-02-01", "2027-02-03", "2027-02-03", None])
        self.assertEqual(Dependencies(self.root).links(self.task)["predecessors"][0]["id"], self.pickup)
        history = self.call("plan_read", action="task_history", id=self.task, field="start")
        self.assertEqual([r["actor"] for r in history["items"]], ["ai", "manual"])
        self.assertEqual(len([r for r in self.planning.tasks() if r["id"] == self.task]), 1)

    def test_move_dual_membership(self):
        self.quarter(partial=False)

    def test_move_previously_unlinked_excluded_task(self):
        self.quarter(partial=True)

    def test_target_kr_only_keeps_its_own_scope_and_no_direct_duplicate(self):
        self.planning.add_task(self.old, self.task)
        kr = self.result(self.new, [self.task])
        set_scope(self.root, self.new, "task", self.task, "Проверка решения", self.revision(self.new))
        revision = self.revision(self.new)
        preview = self.move()
        self.assertTrue(preview["targetAlreadyPresent"])
        self.move(token=preview["token"])
        self.assertEqual(self.revision(self.new), revision)
        self.assertEqual(self.planning.view(self.old)["items"], [])
        target = self.kr.board(self.new)
        self.assertEqual([r["id"] for r in target["items"]].count(self.task), 1)
        self.assertEqual(target["plan"]["exclusions"][0]["reason"], "Проверка решения")
        self.kr.unlink(kr, self.task, self.kr.show(kr)["revision"])
        self.assertEqual([r["id"] for r in self.planning.view(self.new)["items"]], [self.pickup])

    def test_move_and_link_reuse_existing_alternate_headings(self):
        self.planning.add_task(self.old, self.task)
        kr = self.result(self.new, [self.pickup])
        for key, original, alternate in ((self.new, "## Задачи", "## Связанные работы"),
                                         (kr, "## Связанные работы", "## Задачи")):
            path = self.planning.find("plan", key)[0] if key == self.new else self.root / self.kr.show(key)["path"]
            body = path.read_text(encoding="utf-8")
            self.assertIn(original, body)
            path.write_text(body.replace(original, alternate), encoding="utf-8")
        self.move(token=self.move()["token"])
        self.assertEqual([r["id"] for r in Planning(self.root).view(self.new)["items"]], [self.pickup, self.task])
        self.assertNotIn("## Задачи", self.planning.find("plan", self.new)[0].read_text(encoding="utf-8"))
        self.kr.link(kr, self.task, self.kr.show(kr)["revision"])
        self.assertEqual([t["id"] for t in KeyResults(self.root).show(kr)["tasks"]], [self.pickup, self.task])
        self.assertNotIn("## Связанные работы", (self.root / self.kr.show(kr)["path"]).read_text(encoding="utf-8"))

    def test_missing_target_section_cannot_hide_previous_members(self):
        self.planning.add_task(self.old, self.task)
        path = self.planning.find("plan", self.new)[0]
        path.write_text(path.read_text(encoding="utf-8").replace("## Задачи", "## Мои записи"), encoding="utf-8")
        self.assertEqual([r["id"] for r in self.planning.view(self.new)["items"]], [self.pickup])
        before = self.files()
        with self.assertRaises(storage.ConflictError):
            self.move(token=self.move()["token"])
        self.assertEqual(before, self.files())

    def test_only_kr_links_multiple_results_and_detached_children(self):
        ids = [self.result(self.old, [self.task], label) for label in ("А", "Б")]
        child = self.planning.create_task("Деталь")["id"]
        self.planning.add_task(self.old, child, parent_id=self.task, expected_revision=self.revision(self.old))
        Dependencies(self.root).link(child, self.task)
        proposal = self.move()
        self.assertEqual({r["id"] for r in proposal["results"]}, set(ids))
        self.assertEqual(proposal["children"][0]["id"], child)
        self.assertEqual(proposal["successors"][0]["id"], child)
        self.move(token=proposal["token"])
        remaining, = self.planning.view(self.old)["items"]
        self.assertEqual(remaining["id"], child)
        self.assertNotIn("parentId", remaining)
        self.assertEqual(Dependencies(self.root).links(child)["predecessors"][0]["id"], self.task)
        self.assertTrue(all(not self.kr.show(key)["tasks"] for key in ids))
        self.assertEqual(self.planning.view(self.new)["items"][-1]["id"], self.task)

    def test_three_directions_remove_readd_without_restoring_old_parent_or_exclusion(self):
        for area in self.areas:
            key = self.planning.create_task("Сверка " + area, direction=area)["id"]
            self.planning.add_task(self.other, key)
            set_parent(self.planning, self.other, key, self.task, self.revision(self.other))
            set_scope(self.root, self.other, "task", key, "Отложено", self.revision(self.other))
            for present in (False, True):
                args = dict(plan_id=self.other, task_id=key, present=present, revision=self.revision(self.other))
                before = change_membership(self.root, **args)
                self.assertEqual(before["parentId"], None if present else self.task)
                change_membership(self.root, token=before["token"], **args)
                self.assertEqual(any(t["id"] == key for t in self.planning.view(self.other)["items"]), present)
            row = self.kr.board(self.other)["items"][-1]
            self.assertNotIn("parentId", row)
            self.assertNotIn("exclusion", row)

    def test_both_plans_and_indirect_revisions_and_closed_snapshots(self):
        self.planning.add_task(self.old, self.task)
        kr = self.result(self.old, [self.task])
        for plan in (self.old, self.new):
            preview = self.move()
            self.planning.add_task(plan, self.planning.create_task("Изменение " + plan)["id"])
            files = self.files()
            with self.assertRaises(storage.ConflictError):
                self.move(revision=preview["revision"], target_revision=preview["targetRevision"], token=preview["token"])
            self.assertEqual(files, self.files())
        token = self.move()["token"]
        self.progress.set_weight(kr, weight=1, revision=self.kr.show(kr)["revision"])
        with self.assertRaises(storage.ConflictError):
            self.move(token=token)
        token = self.move()["token"]
        Dependencies(self.root).link(self.task, self.pickup)
        with self.assertRaises(storage.ConflictError):
            self.move(token=token)
        with self.assertRaises(ValueError):
            self.move(target_plan_id=self.old)
        with self.assertRaises(ValueError):
            self.move(target_revision=None)
        cycle = Cycles(self.root)
        for plan in (self.new, self.old):
            cycle.close(plan, cycle.preview(plan)["revision"])
            frozen = Gantt(self.root).view(plan)
            with self.assertRaises(storage.ConflictError):
                self.move()
            self.assertEqual(frozen, Gantt(self.root).view(plan))

    def test_failure_during_target_write_rolls_back_both_plans_and_kr(self):
        self.planning.add_task(self.old, self.task)
        kr = self.result(self.old, [self.task])
        preview = self.move()
        files = self.files()
        original = storage.replace_bytes
        target = state_store.state_path(self.root, "plan", self.new)
        def fail(path, before, after):
            if path == target:
                raise OSError("disk full")
            original(path, before, after)
        with patch.object(storage, "replace_bytes", side_effect=fail), self.assertRaises(OSError):
            self.move(token=preview["token"])
        self.assertEqual(self.files(), files)
        self.assertEqual(self.kr.show(kr)["tasks"][0]["id"], self.task)
        self.assertEqual(self.move(), preview)
        self.move(token=preview["token"])

    def test_preview_stale_weight_and_parent_and_explicit_scope_actor(self):
        self.planning.add_task(self.old, self.task)
        kr = self.result(self.old, [self.task])
        args = dict(action="weight", id=kr, task_id=self.task, revision=self.kr.show(kr)["revision"], weight=1)
        preview = self.call("okr_manage", **args, dry_run=True)
        self.assertEqual(preview["results"][0]["weightsAfter"][self.task], "1")
        self.planning.add_task(self.old, self.pickup)
        with self.assertRaises(storage.ConflictError):
            plan_edit(self.root, "weight", kr, args["revision"], task_id=self.task, weight=1, token=preview["token"])
        args = dict(action="set_parent", task_id=self.pickup, parent_id=self.task, plan_id=self.old,
                    revision=self.revision(self.old))
        preview = self.call("plan_gantt", **args, dry_run=True)
        self.call("plan_gantt", **args, token=preview["token"])
        self.call("plan_gantt", action="set_scope", kind="task", row_id=self.pickup, plan_id=self.old,
                  revision=self.revision(self.old), reason="Не учитываем")
        events = state_store.get_domain(self.root, "plan", self.old, "scopeHistory")[1]
        self.assertEqual(events[-1]["actor"], "ai")
