"""Plan edits across daily Gateway and the public read-only tools."""

from __future__ import annotations

from daily_harness import DailyHarness
from second_brain_gateway.effects import classify


class DailyMembership(DailyHarness):
    async def test_preview_plan_edges_transfer_and_stale_target(self) -> None:
        direction = await self.call("record_write", action="create", title="ИТ-проекты", type="direction")
        old, new = [await self.call("plan_gantt", action="create", title=title) for title in ("Q4 2026", "Q1 2027")]
        task, pickup = [await self.call("task_manage", action="create", title=title, direction=direction["id"])
                        for title in ("1.2.1 Замены и согласование замен", "Самовывоз")]
        goal = await self.call("okr_manage", action="create_objective", title="Заказы", plan_id=old["id"],
                               direction=direction["id"])
        kr = await self.call("okr_manage", action="create_kr", title="1.2 Замены", objective_id=goal["id"])
        old = await self.call("task_manage", action="add_to_plan", task_id=task["id"], plan_id=old["id"],
                              revision=old["revision"])
        for action in ("link", "weight", "unlink"):
            args = dict(action=action, id=kr["id"], task_id=task["id"], revision=kr["revision"])
            if action == "weight":
                args["weight"] = 1
            self.assertEqual(classify("okr_manage", dict(args, dry_run=True)), "read")
            impact = await self.call("okr_manage", dry_run=True, **args)
            self.assertEqual(impact["results"][0]["id"], kr["id"])
            self.assertEqual(classify("okr_manage", dict(args, token=impact["token"])), "write")
            kr = await self.call("okr_manage", token=impact["token"], **args)
        self.assertFalse(impact["leavesPlan"])
        scope = dict(action="set_scope", plan_id=old["id"], kind="task", row_id=task["id"], reason="Перенос",
                     revision=old["revision"])
        preview = await self.call("plan_gantt", **scope, dry_run=True)
        old = await self.call("plan_gantt", **scope, token=preview["token"])
        request = dict(action="remove_task", plan_id=old["id"], task_id=task["id"], revision=old["revision"],
                       target_plan_id=new["id"], target_revision=new["revision"])
        self.assertEqual(classify("plan_gantt", request), "read")
        preview = await self.call("plan_gantt", **request)
        self.assertEqual(preview["excludedReason"], "Перенос")
        apply = dict(request, token=preview["token"])
        self.assertEqual(classify("plan_gantt", apply), "write")
        await self.error("plan_read", **apply)
        await self.error("plan_gantt", **apply, dry_run=True)
        for t in (pickup, task):
            new = await self.call("task_manage", action="add_to_plan", task_id=t["id"], plan_id=new["id"],
                                  revision=new["revision"])
        denied = await self.client.invoke("plan_gantt", apply)
        self.assertEqual(denied["_meta"]["second-brain/error"], "conflict")
        summary = await self.call("plan_read", action="summary", plan_id=old["id"])
        self.assertEqual((summary["uniqueTasks"], summary["excluded"]), (1, 1))
        request["target_revision"] = new["revision"]
        preview = await self.call("plan_gantt", **request)
        self.assertTrue(preview["targetAlreadyPresent"])
        saved = await self.call("plan_gantt", token=preview["token"], **request)
        self.assertEqual(saved["targetRevision"], new["revision"])
        self.assertTrue((await self.call("plan_gantt", token=preview["token"], **request))["replayed"])
        summary = await self.call("plan_read", action="summary", plan_id=old["id"])
        self.assertEqual((summary["uniqueTasks"], summary["excluded"]), (0, 0))
        destination = await self.call("plan_read", action="view", plan_id=new["id"])
        self.assertEqual([r["id"] for r in destination["items"]], [pickup["id"], task["id"]])
