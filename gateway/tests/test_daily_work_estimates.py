"""A reviewed work event can update a working estimate through ordinary daily stdio."""

from __future__ import annotations

from daily_harness import DailyHarness, Json
from second_brain.gateway import api
from second_brain.okr.api import Progress
from second_brain_gateway.policy import compact

_DAY = "2026-04-15"
_TESTS = "Основные испытания четырёх кластеров PostgreSQL проведены. Остались сравнение и анализ ограничения."
_REASON = "Испытания прошли на всех четырёх кластерах. Сравнение и анализ ещё впереди."


class DailyWorkEstimates(DailyHarness):
    def approve(self, tool: str, args: Json, text: str) -> str:
        self.fail(f"Unexpected manual step in {tool}.{args.get('action')}")

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        area = await self.call("record_write", action="create", type="direction", title="ИТ-проекты")
        self.area = area["id"]
        project = await self.call("record_write", action="create", type="project",
                                  title="Производительность", direction=self.area, status="В работе")
        self.project = project["id"]
        task = await self.call("task_manage", action="create", project=self.project,
                               title="Сравнить кластеры PostgreSQL")
        self.task = task["id"]
        self.manual(50, "2026-04-14")

    def manual(self, value: int, day: str) -> None:
        # Same writer as the Gantt editor, outside the agent session.
        service = Progress(self.vault)
        service.set_readiness(self.task, value=value, kind="estimate", date=day, actor="manual",
                              from_gantt=True, reason="Сверка в Ганте", revision=service.readiness(self.task)["revision"])

    def records(self) -> dict[str, tuple[int, bytes]]:
        return {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for folder in ("Tasks", "Projects", "Settings/State")
                for p in (self.vault / folder).rglob("*") if p.is_file()}

    async def review(self, text: str, day: str = _DAY, *, task: str | None = None,
                     before_edit: bool = False) -> Json:
        target = task or self.task
        quote = f"{day}. {text}"
        captured = await self.call("inbox_manage", action="capture_text", title="Статус испытаний", text=quote)
        if before_edit:
            self.manual(55, day)
        project = await self.call("project_updates", action="read", id=self.project)
        row = await self.call("task_manage", action="show", id=target)
        action = dict(kind="project_event", direction=self.area, project=self.project, line=1, quote=quote,
                      date=day, rule_revision=None, expected_revision=project["revision"],
                      targets=[dict(kind="task", id=target, revision=row["revision"])])
        receipt = await self.call("inbox_manage", action="apply", path=captured["path"],
                                  revision=captured["revision"], actions=[action])
        self.assertEqual(receipt["sync"]["needsReview"], 0, receipt)
        row = await self.call("task_manage", action="show", id=self.task)
        return dict(action="readiness", id=self.task, date=day, actor="ai", kind="estimate", value=70,
                    reason=_REASON, revision=row["revision"], source={**receipt["source"], "line": 1, "quote": quote})

    async def write(self, request: Json) -> Json:
        # Deliberately never call the auto-approval helper for a percentage.
        reply = await self.client.invoke("task_manage", request)
        self.assertFalse(reply["isError"], reply["content"])
        self.assertFalse(api.status(self.home, self.vault)["local"]["pending"])
        self.assertLess(len(compact(reply["structuredContent"]).encode()), 4000)
        return reply["structuredContent"]

    async def refuse(self, request: Json) -> None:
        before = self.records()
        result = await self.client.invoke("task_manage", request)
        self.assertTrue(result["isError"], result)
        self.assertNotIn("gateway/confirmation_required", result["content"][0]["text"])
        self.assertEqual(before, self.records())

    async def test_gantt_to_review_to_estimate_and_manual_correction(self) -> None:
        request = await self.review(_TESTS)
        await self.refuse({k: v for k, v in request.items() if k != "reason"})
        await self.refuse(dict(request, revision="a"*64))
        saved = await self.write(request)
        before = self.records()
        self.assertEqual(saved, await self.write(request))
        self.assertEqual(before, self.records())
        history = await self.call("plan_read", action="task_readiness", task_id=self.task)
        current, previous = history["items"]
        self.assertEqual(current, saved["readiness"])
        self.assertEqual((current["value"], current["kind"], current["actor"], current["ownerConfirmed"]),
                         ("70", "estimate", "ai", False))
        self.assertEqual((previous["value"], previous["actor"], previous["origin"]), ("50", "manual", "gantt"))
        self.assertEqual((current["reason"], current["date"]), (_REASON, _DAY))
        task = await self.call("task_manage", action="show", id=self.task)
        project = await self.call("project_updates", action="read", id=self.project, compact=False)
        self.assertEqual(current["workEventId"], task["latest"][0]["id"])
        self.assertEqual(current["source"], task["latest"][0]["sources"][0])
        self.assertEqual(current["source"]["quote"], project["events"][0]["sources"][0]["quote"])
        self.assertIsNone(task["completed"])
        self.assertFalse(task.get("resolution"))
        self.manual(60, _DAY)
        self.assertEqual((await self.call("task_manage", action="show", id=self.task))["readiness"]["value"], "60")
        await self.refuse(request)
        revision = Progress(self.vault).readiness(self.task)["revision"]
        await self.refuse(dict(request, revision=revision))
        await self.refuse(dict(request, date="2026-04-16", revision=revision))
        await self.refuse(await self.review(_TESTS, "2026-04-16"))
        await self.refuse(await self.review("Повторяю, основные испытания проведены.", "2026-04-17"))
        later = await self.review("Сравнение кластеров PostgreSQL завершено. Остался анализ ограничения.")
        unchanged = self.records()
        self.assertEqual((await self.write(dict(later, value=60)))["readiness"]["actor"], "manual")
        self.assertEqual(self.records(), unchanged)
        saved = await self.write(dict(later, value=90, reason="Завершено сравнение, остался анализ."))
        self.assertEqual(saved["readiness"]["value"], "90")
        rows = (await self.call("task_manage", action="readiness", id=self.task))["items"]
        self.assertEqual([row["value"] for row in rows], ["90", "60", "70", "50"])
        self.assertEqual((await self.call("vault_inspect", action="check"))["issues"]["total"], 0)

    async def test_unrelated_work_plans_negations_and_manual_approval(self) -> None:
        other = await self.call("task_manage", action="create", title="Проверить сеть", project=self.project)
        await self.refuse(await self.review("Проверка сети завершена.", task=other["id"]))
        await self.refuse(await self.review("Испытания четырёх кластеров будут проведены на следующей неделе."))
        await self.refuse(await self.review("Испытания четырёх кластеров не проведены."))
        await self.refuse(await self.review("Испытания четырёх кластеров проведены?", day="2026-04-16"))
        request = await self.review(_TESTS, day="2026-04-13")
        await self.refuse(request)
        before = self.records()
        for override in (dict(actor="manual"), dict(owner_confirmed=True)):
            error = await self.error("task_manage", **dict(request, **override))
            self.assertIn("gateway/confirmation_required", error)
        self.assertEqual(before, self.records())
        self.assertEqual(Progress(self.vault).readiness(self.task)["total"], 1)

    async def test_old_incoming_linked_late_and_a_live_card_edited_in_markdown(self) -> None:
        await self.refuse(await self.review(_TESTS, before_edit=True))
        await self.refuse(await self.review("План на завтра — сравнение показателей."))
        await self.refuse(await self.review("Прошла встреча по сравнению показателей."))
        new = await self.review("Сопоставили задержки и расход памяти.")
        shown = await self.call("task_manage", action="show", id=self.task)
        card = self.vault / shown["path"]
        card.write_text(card.read_text().replace("Сопоставили задержки", "Перепроверим задержки"))
        current = await self.call("task_manage", action="show", id=self.task)
        await self.refuse(dict(new, revision=current["revision"]))
        self.assertEqual(current["readiness"]["value"], "55")

    async def test_direction_task_without_plan_or_project_and_a_separate_measurement(self) -> None:
        area = await self.call("record_write", action="create", type="direction", title="Парфюмерия")
        created = await self.call("task_manage", action="create", direction=area["id"], title="Подобрать композицию")
        self.task = created["id"]
        self.manual(15, _DAY)
        quote = f"{_DAY}. Смешали два варианта композиции. Стойкость первого образца составила 8 часов."
        captured = await self.call("inbox_manage", action="capture_text", title="Журнал проб", text=quote)
        action = dict(kind="direction_event", direction=area["id"], rule_revision=None, line=1,
                      expected_revision=area["revision"], date=_DAY, quote=quote,
                      targets=[dict(kind="task", id=self.task)])
        receipt = await self.call("inbox_manage", action="apply", path=captured["path"],
                                  revision=captured["revision"], actions=[action])
        self.assertEqual(receipt["sync"]["needsReview"], 0, receipt)
        row = await self.call("task_manage", action="show", id=self.task)
        source = row["latest"][0]["sources"][0]
        changed = await self.write(dict(action="readiness", actor="ai", kind="estimate", id=self.task, value=45,
                                        revision=row["revision"], date=_DAY, source=source,
                                        reason="Две композиции собраны, нужна вторая оценка стойкости."))
        self.assertEqual(changed["readiness"]["value"], "45")
        self.assertFalse(row.get("project"))
        kr = await self.call("okr_manage", action="create_kr", title="Стойкость образца",
                             direction=area["id"], objective="Выбрать образец", unit="часов", target=10)
        measured = await self.call("okr_manage", action="measure", id=kr["id"], value=8, date=_DAY,
                                   source=source, revision=kr["revision"])
        self.assertEqual(measured["measurement"]["value"], "8")
        self.assertEqual(measured["measurement"]["source"]["quote"], quote)
        again = await self.call("task_manage", action="readiness", id=self.task)
        self.assertEqual([r["value"] for r in again["items"]], ["45", "15"])
        self.assertEqual(again["revision"], changed["revision"])

    async def test_two_results_already_in_inbox_keep_manual_history_without_a_prompt(self) -> None:
        first = await self.review("Испытания прошли, завтра обсудим отчёт.")
        last = await self.review("Сопоставили результаты, подписали протокол.", "2026-04-16")
        step = await self.write(dict(first, revision=last["revision"], value=65))
        final = await self.write(dict(last, revision=step["revision"], value=90))
        await self.refuse(dict(first, revision=final["revision"], value=95))
        self.assertNotEqual(step["readiness"]["workEventId"], final["readiness"]["workEventId"])
        history = await self.call("plan_read", action="task_readiness", task_id=self.task)
        self.assertEqual([(r["value"], r["actor"]) for r in history["items"]],
                         [("90", "ai"), ("65", "ai"), ("50", "manual")])

    async def test_original_supports_only_the_date_and_result_it_reports(self) -> None:
        partial = (await self.review("Завершили первую проверку. Осталось ещё две."))["source"]
        args = dict(action="schedule", id=self.task, field="completed", value=_DAY)
        await self.refuse(dict(args, sources=[partial]))
        await self.refuse(dict(args, field="forecast", sources=[partial]))
        await self.refuse(dict(args, field="due", sources=[partial]))
        await self.refuse(dict(args, field="forecast", source=partial))
        full = (await self.review("Сравнение кластеров завершено."))["source"]
        await self.refuse(dict(args, value="2026-04-16", sources=[full]))
        preview = await self.call("task_manage", **args, sources=[full])
        changed = await self.call("task_manage", **args, sources=[full], revision=preview["revision"])
        self.assertEqual(changed["change"]["sources"][0]["quote"], full["quote"])
        current = await self.call("task_manage", action="show", id=self.task)
        self.assertEqual((current["completed"], current["forecast"], current["due"]), (_DAY, None, None))
        self.assertEqual((await self.call("vault_inspect", action="check"))["issues"]["total"], 0)
