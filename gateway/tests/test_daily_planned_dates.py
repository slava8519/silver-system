"""Daily Gateway must keep planned dates attributed to the agent and consent to the owner."""
from __future__ import annotations

from daily_harness import DailyHarness
from second_brain_gateway.effects import classify


class DailyPlannedDates(DailyHarness):
    async def test_agent_edits_owner_start_only_after_exact_approval(self) -> None:
        task = await self.call("task_manage", action="create", title="Замены и согласование замен", due="2027-02-03")
        first = dict(action="schedule", id=task["id"], field="start", value="2026-12-28",
                     owner_confirmed=True, reason="Первоначальный план")
        preview = await self.call("task_manage", **first)
        await self.call("task_manage", **first, revision=preview["revision"])
        request = dict(first, value="2027-01-21", reason="Начинаем после самовывоза")
        self.assertIn("actor", await self.error("task_manage", **request, actor="manual"))
        self.assertEqual(classify("task_manage", request), "read")
        preview = await self.call("task_manage", **request)
        apply = dict(request, revision=preview["revision"])
        self.assertEqual(classify("task_manage", apply), "write")
        blocked = await self.error("task_manage", **apply)
        before = await self.call("plan_read", action="task_show", id=task["id"])
        self.assertEqual((before["start"], before["revision"]), ("2026-12-28", preview["taskRevision"]))
        self.approve("task_manage", apply, blocked)
        saved = await self.call("task_manage", **apply)
        self.assertEqual((saved["start"], saved["due"]), ("2027-01-21", "2027-02-03"))
        history = await self.call("plan_read", action="task_history", id=task["id"], field="start")
        self.assertEqual(history["total"], 2)
        event = history["items"][0]
        self.assertEqual((event["actor"], event["ownerConfirmed"], event["revision"]),
                         ("ai", True, preview["revision"]))
        self.assertEqual(history["taskRevision"], saved["taskRevision"])

    async def test_task_show_arguments_are_distinct_from_access_denials(self) -> None:
        direction = await self.call("record_write", action="create", title="Парфюмерия", type="direction")
        plan = await self.call("plan_gantt", action="create", title="Квартал")
        goal = await self.call("okr_manage", action="create_objective", title="Подготовить серию",
                               plan_id=plan["id"], direction=direction["id"])
        result = await self.call("okr_manage", action="create_kr", title="Сравнить пробы", objective_id=goal["id"])
        item = await self.call("task_manage", action="create", title="Забрать пробы", direction=direction["id"])
        await self.call("okr_manage", action="link", id=result["id"], task_id=item["id"], revision=result["revision"])
        args = dict(action="task_show", id=item["id"])
        invalid = await self.client.invoke("plan_read", dict(args, plan_id=plan["id"]))
        self.assertEqual(invalid["_meta"]["second-brain/gateway"], {
            "code": "arguments", "reason": "task_card_plan", "field": "plan_id", "action": "check_schema",
        })
        text = invalid["content"][0]["text"]
        self.assertIn("work_events=true", text)
        self.assertNotIn("changes", text)
        self.assertNotIn("Connections", text)
        card = await self.call("plan_read", **args)
        self.assertEqual(card["id"], item["id"])
        events = await self.call("plan_read", **args, plan_id=plan["id"], work_events=True)
        self.assertEqual(events["total"], 0)
