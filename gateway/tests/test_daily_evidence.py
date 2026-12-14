"""Contract parity, read effects and pagination through real stdio transports."""
from __future__ import annotations

from daily_harness import DailyHarness, Json, Stdio
from second_brain_gateway.effects import classify


class DailyEvidenceTests(DailyHarness):
    async def test_daily_matches_direct_for_scoped_reads_and_selector_conflicts(self) -> None:
        direction = await self.call("record_write", action="create", title="Серия", type="direction")
        person = await self.call("people_manage", action="create", name="Полина Иванова", role="Координатор")
        plan = await self.call("plan_gantt", action="create", title="Проверка")
        goal = await self.call("okr_manage", action="create_objective", title="Качество",
                               plan_id=plan["id"], direction=direction["id"])
        result = await self.call("okr_manage", action="create_kr", title="Отзыв", objective_id=goal["id"])
        task = await self.call("task_manage", action="create", title="Иванова — проверка", direction=direction["id"])
        await self.call("okr_manage", action="link", id=result["id"], task_id=task["id"], revision=result["revision"])
        direct = Stdio()
        self.addAsyncCleanup(direct.close)
        await direct.start(self.vault, self.home)

        async def compare(tool: str, args: Json, *, error: bool = False) -> Json:
            self.assertEqual(classify(tool, args), "read")
            bare = await direct.invoke(tool, args)
            daily = await self.client.invoke(tool, args)
            for reply in (bare, daily):
                self.assertEqual(bool(reply.get("isError")), error, reply)
            if error:
                return {}
            self.assertEqual(bare["structuredContent"], daily["structuredContent"])
            return daily["structuredContent"]

        for tool in ("people_read", "people_manage"):
            review = await compare(tool, dict(action="review_packet", id=person["id"], limit=1, max_chars=3000))
            self.assertEqual(review["coverage"]["availability"], "notChecked")
            self.assertEqual(review["tasks"][0]["matchKind"], "mention")
        history = await compare("plan_read", dict(action="task_history", task_id=task["id"], field="all",
                                                 history_offsets={"due": 0}, as_of="2026-03-08T00:00:00Z"))
        self.assertEqual(set(history["histories"]), {"due", "forecast", "completed"})
        intake = dict(mode="arrivals", materials=True, kind="meeting", resume=True, direction=direction["id"],
                      meeting_from="2026-03-01", received_to="2026-03-08")
        empty = await compare("vault_overview", intake)
        self.assertEqual(empty["selection"]["total"], 0)
        self.assertIsNone(empty["resume"]["ifComplete"])
        await compare("vault_overview", {**intake, "day": "2026-03-08"}, error=True)
        meetings = dict(mode="arrivals", materials=True, kind="meeting", direction=direction["id"])
        boundary = await compare("vault_overview", dict(meetings, arrival_view="boundary"))
        self.assertIsNone(boundary["resume"]["ifComplete"])
        table = await compare("vault_overview", dict(meetings, arrival_view="table", meeting_from="2026-03-01"))
        self.assertEqual(table["selection"]["unknownCount"], 0)
        named = dict(mode="arrivals", materials=True, kind="meeting", direction_title="Серия")
        self.assertEqual(boundary, await compare("vault_overview", dict(named, arrival_view="boundary")))
        filtered = dict(named, arrival_view="table", meeting_from="2026-03-01")
        self.assertEqual(table, await compare("vault_overview", filtered))
        await compare("vault_overview", dict(filtered, direction=direction["id"]), error=True)
        await compare("vault_overview", dict(filtered, project_title="Серия"), error=True)
        await compare("vault_overview", dict(filtered, direction_title="Сери"), error=True)
        await compare("vault_overview", dict(meetings, arrival_view="boundary", day="2026-03-01"), error=True)
        for tool in ("okr_read", "okr_manage"):
            args = dict(action="progress", plan_id=plan["id"])
            await compare(tool, dict(args, objective_id=goal["id"], result_id=result["id"]), error=True)
            work = await compare(tool, dict(args, objective_id=goal["id"], details="work"))
            self.assertEqual(work["items"][0]["taskId"], task["id"])
            detail = await compare(tool, dict(args, result_id=result["id"], details="criteria"))
            self.assertEqual(detail["id"], result["id"])
            by_title = dict(action="progress", details="calculation", match="Проверка", limit=1)
            page = await compare(tool, by_title)
            self.assertEqual(page["planId"], plan["id"])
            self.assertEqual(page["summary"]["links"], 1)
            self.assertEqual(page["nextOffset"], 1)
            next_page = await compare(tool, dict(args, details="calculation", offset=page["nextOffset"]))
            self.assertIn(task["id"], [row.get("taskId") for row in next_page["items"]])
            await compare(tool, dict(by_title, plan_id=plan["id"]), error=True)
        summary = await compare("plan_read", dict(action="summary", plan_id=plan["id"], objective_id=goal["id"],
                                                  result_id=result["id"]))
        self.assertEqual(summary["uniqueTasks"], 1)
