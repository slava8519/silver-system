"""One reviewed fact with independent project outcomes, including a task shared by two plans."""
from __future__ import annotations

from daily_harness import DailyHarness, Json
from second_brain.gateway import api
from second_brain.okr.api import Progress


_DAY = "2026-04-15"
_TEST = "Испытания кластеров"
_COMPARE = "Сравнение платформ"
_REPORT = (f"{_DAY}. Проект «{_TEST}» завершил испытания всех четырёх кластеров. "
           f"Проект «{_COMPARE}» получил исходные данные для анализа.")
_CONFIRMATION = (f"Подтверждаю итог за {_DAY}. Все четыре кластера проверены в проекте «{_TEST}», "
                 f"результаты переданы в проект «{_COMPARE}».")


class DailySharedFact(DailyHarness):
    def approve(self, tool: str, args: Json, text: str) -> str:
        self.fail(f"Unexpected manual step in {tool}.{args.get('action')}")

    async def project(self, title: str, work: str) -> tuple[str, str]:
        parent = await self.call("record_write", action="create", title=title, type="project",
                                 direction=self.area, status="В работе")
        task = await self.call("task_manage", action="create", project=parent["id"], title=work)
        return parent["id"], task["id"]

    async def plan(self, title: str, *tasks: str) -> str:
        plan = await self.call("plan_gantt", action="create", title=title)
        for task in tasks:
            plan = await self.call("task_manage", action="add_to_plan", plan_id=plan["id"],
                                   task_id=task, revision=plan["revision"])
        return plan["id"]

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        area = await self.call("record_write", action="create", type="direction", title="ИТ-проекты")
        self.area = area["id"]
        self.a, self.test_task = await self.project(_TEST, "Провести испытания четырёх кластеров")
        self.b, self.compare_task = await self.project(_COMPARE, "Сопоставить результаты и объяснить ограничения")
        self.c, self.other = await self.project("Мониторинг", "Проверить оповещения")
        self.full = await self.plan("Квартал", self.test_task, self.compare_task, self.other)
        self.week = await self.plan("Неделя", self.test_task)
        self.cards = {
            self.a: ("Все четыре кластера испытаны.", "Серия испытаний готова, дальше выпуск отчёта."),
            self.test_task: ("Прогоны выполнены на четырёх кластерах.", "Весь набор прогонов выполнен."),
            self.b: ("Для сравнения поступили результаты.", "Данные получены, впереди анализ ограничений."),
            self.compare_task: ("Собраны входные данные.", "Можно начинать сопоставление показателей."),
        }
        # Seed manual Gantt state through its existing writer before the incoming message.
        service = Progress(self.vault)
        for task, prior in ((self.test_task, 50), (self.compare_task, 10)):
            service.set_readiness(task, revision=service.readiness(task)["revision"], value=prior, kind="estimate",
                                  actor="manual", from_gantt=True, date="2026-04-14", reason="Сверка в Ганте.")

    async def read_card(self, identifier: str) -> Json:
        if identifier in (self.a, self.b, self.c):
            return await self.call("project_updates", action="read", id=identifier, compact=False)
        return await self.call("task_manage", action="show", id=identifier, compact=False)

    def records(self) -> dict[str, tuple[int, bytes]]:
        return {str(path): (path.stat().st_mtime_ns, path.read_bytes())
                for folder in ("Tasks", "Plans", "Projects", "Settings/State", "Sources")
                for path in (self.vault / folder).rglob("*") if path.is_file()}

    async def review(self, prior: Json | None = None) -> tuple[Json, Json]:
        quote = _CONFIRMATION if prior else _REPORT
        captured = await self.call("inbox_manage", action="capture_text", title="Сводка испытаний", text=quote)
        revisions = {key: (await self.read_card(key))["revision"] for key in self.cards}
        targets = []
        for identifier in (self.test_task, self.b, self.compare_task):
            target = dict(kind="task", id=identifier, revision=revisions[identifier])
            if identifier == self.b:
                target.update(kind="project", project_quote=_COMPARE)
            if not prior:
                target.update(text=self.cards[identifier][0], summary=self.cards[identifier][1])
            targets.append(target)
        action = dict(direction=self.area, expected_revision=revisions[self.a], rule_revision=None,
                      line=1, quote=quote, targets=targets)
        if prior:
            action.update(kind="context", same_as=dict(source_id=prior["source"]["id"],
                                                       event_id=prior["applied"][0]["eventId"]))
        else:
            action.update(kind="project_event", project=self.a, date=_DAY,
                          text=self.cards[self.a][0], summary=self.cards[self.a][1])
        request = dict(action="apply", path=captured["path"], revision=captured["revision"], actions=[action])
        receipt = await self.call("inbox_manage", **request)
        self.assertEqual(receipt["triage"], [])
        self.assertEqual(receipt["source"]["id"], captured["revision"])
        self.assertEqual((receipt["sync"]["facts"], receipt["sync"]["needsReview"]), (1, 0), receipt)
        return request, receipt

    async def check_cards(self, sources: list[Json]) -> dict[str, str]:
        ids = {}
        for identifier, (text, summary) in self.cards.items():
            row = await self.read_card(identifier)
            project = identifier in (self.a, self.b)
            event, = row["events" if project else "latest"]
            ids[identifier] = event["entryId" if project else "id"]
            self.assertEqual((event["text"], event["date"], row["brief"]["text"]), (text, _DAY, summary))
            self.assertEqual([{k: ref[k] for k in ("id", "path", "line", "quote")}
                              for ref in event["sources"]], sources)
            if project:
                card = await self.call("record_get", id=identifier)
                self.assertEqual(card["status"], "В работе")
                self.assertFalse(card.get("resolution"))
            else:
                self.assertIsNone(row["completed"])
                self.assertFalse(row.get("resolution"))
        return ids

    async def estimate(self, task: str, value: int, reason: str) -> Json:
        row = await self.read_card(task)
        event, = row["latest"]
        source = event["sources"][0]
        self.assertEqual(source["quote"], _REPORT)
        request = dict(action="readiness", id=task, revision=row["revision"], actor="ai", kind="estimate",
                       date=_DAY, value=value, source=source, reason=reason)
        result = await self.call("task_manage", **request)
        current = result["readiness"]
        self.assertEqual((current["value"], current["kind"], current["actor"], current["ownerConfirmed"]),
                         (str(value), "estimate", "ai", False))
        self.assertEqual((current["source"], current["workEventId"], current["reason"]), (source, event["id"], reason))
        before = self.records()
        self.assertEqual(await self.call("task_manage", **request), result)
        self.assertEqual(self.records(), before)
        return current

    async def check_plans(self, fact_id: str, entries: dict[str, str]) -> None:
        summary = await self.call("plan_read", action="summary", plan_id=self.full, limit=1)
        self.assertTrue(summary["complete"])
        self.assertEqual((summary["uniqueTasks"], summary["duplicates"], summary["completed"],
                          summary["readyWithoutCompleted"]), (3, 0, 0, 1))
        values = {self.test_task: "100", self.compare_task: "35", self.other: None}
        for plan, expected in ((self.full, values), (self.week, {self.test_task: "100"})):
            page = await self.call("plan_read", action="task_readiness", plan_id=plan)
            self.assertEqual(page["planTotal"], len(expected))
            self.assertEqual({row["id"]: row["value"] for row in page["items"]}, expected)
        history = await self.call("plan_read", action="task_show", kind="plan", id=self.full,
                                  plan_id=self.full, work_events=True)
        self.assertEqual(history["total"], 1)
        event, = history["items"]
        self.assertEqual((event["factId"], event["date"]), (fact_id, _DAY))
        self.assertEqual([source["quote"] for source in event["sources"]], [_REPORT, _CONFIRMATION])
        self.assertCountEqual(
            [(e["projectId"], e["taskId"], e["entryId"], e["text"]) for e in event["effects"]],
            [(project, task, entries[task], self.cards[task][0])
             for project, task in ((self.a, self.test_task), (self.b, self.compare_task))],
        )
        weekly = await self.call("plan_read", action="task_show", kind="plan", id=self.week,
                                 plan_id=self.week, work_events=True)
        self.assertEqual(weekly["total"], 1)
        single, = weekly["items"]
        self.assertEqual((single["factId"], single["taskId"], single["id"]),
                         (fact_id, self.test_task, entries[self.test_task]))
        self.assertNotIn(self.compare_task, [e["taskId"] for e in single.get("effects", [])])

    async def test_one_fact_updates_two_projects_without_repeating_the_work(self) -> None:
        untouched = [await self.read_card(key) for key in (self.c, self.other)]
        request, first = await self.review()
        primary = dict(first["source"], line=1, quote=_REPORT)
        entries = await self.check_cards([primary])
        other_before = await self.read_card(self.compare_task)
        tested = await self.estimate(self.test_task, 100, "Все четыре кластера испытаны, объём прогонов исчерпан.")
        self.assertEqual(await self.read_card(self.compare_task), other_before)
        compared = await self.estimate(self.compare_task, 35, "Есть только исходные данные, выводы ещё не сделаны.")
        self.assertEqual(tested["source"], compared["source"])
        self.assertNotEqual(tested["workEventId"], compared["workEventId"])
        before = self.records()
        self.assertEqual(await self.call("inbox_manage", **request), first)
        self.assertEqual(self.records(), before)

        confirmation, second = await self.review(first)
        fact_id = first["sync"]["items"][0]["factId"]
        self.assertEqual(second["sync"]["items"][0]["factId"], fact_id)
        sources = [primary, dict(second["source"], line=1, quote=_CONFIRMATION)]
        self.assertEqual(await self.check_cards(sources), entries)
        before = self.records()
        row = await self.read_card(self.compare_task)
        for source in row["latest"][0]["sources"]:
            rejected = await self.error("task_manage", action="readiness", id=self.compare_task, actor="ai",
                                        revision=row["revision"], value=80, kind="estimate", date=_DAY,
                                        source=source, reason="Другая формулировка того же результата.")
            self.assertNotIn("gateway/confirmation_required", rejected)
        self.assertEqual(await self.call("inbox_manage", **confirmation), second)
        self.assertEqual(await self.call("inbox_manage", **request), first)
        self.assertEqual(self.records(), before)
        for task, current, previous in ((self.test_task, tested, "50"), (self.compare_task, compared, "10")):
            history = await self.call("plan_read", action="task_readiness", task_id=task)
            latest, manual = history["items"]
            self.assertEqual(latest, current)
            self.assertEqual((manual["value"], manual["actor"], manual["origin"]), (previous, "manual", "gantt"))
        self.assertEqual([await self.read_card(key) for key in (self.c, self.other)], untouched)
        await self.check_plans(fact_id, entries)
        self.assertEqual((await self.call("vault_inspect", action="check"))["issues"]["total"], 0)
        self.assertFalse(api.status(self.home, self.vault)["local"]["pending"])

    async def test_home_delivery_one_fact_three_projects_retry_and_no_estimates(self) -> None:
        readiness = await self.call("plan_read", action="task_readiness", plan_id=self.full)
        area = await self.call("record_write", action="create", type="direction", title="Дом")
        names = ["Ремонт кухни", "Сборка шкафа", "Вывоз упаковки", "Утепление балкона"]
        keys = [(await self.call("record_write", action="create", type="project", title=name,
                                 direction=area["id"], status="В работе"))["id"] for name in names]
        before = [await self.call("project_updates", action="read", id=key) for key in keys]
        line = f"{_DAY}. Ремонт кухни получил мебель. Сборка шкафа и Вывоз упаковки могут начаться."
        incoming = await self.call("inbox_manage", action="capture_text", text=line)
        texts = ["Мебель доставлена.", "Можно собирать шкаф.", "Коробки готовы к вывозу."]
        targets = [dict(kind="project", id=keys[i], revision=before[i]["revision"], project_quote=names[i],
                        text=texts[i], summary=texts[i]) for i in (2, 1)]
        event = dict(kind="project_event", direction=area["id"], rule_revision=None, project=keys[0],
                     line=1, quote=line, date=_DAY, text=texts[0], expected_revision=before[0]["revision"],
                     summary=texts[0], targets=targets)
        targets[1]["revision"] = "0"*64
        denied = await self.call("inbox_manage", action="apply", path=incoming["path"],
                                 revision=incoming["revision"], actions=[event])
        conflict, = denied["triage"]
        self.assertTrue(conflict["retryable"])
        self.assertEqual([await self.call("project_updates", action="read", id=key) for key in keys], before)
        targets[1]["revision"] = before[1]["revision"]
        retry = dict(action="retry", id=conflict["id"], actions=[event])
        saved = await self.call("inbox_manage", **retry)
        self.assertEqual((saved["sync"]["facts"], saved["sync"]["cards"]), (1, 3))
        after = self.records()
        self.assertEqual(saved, await self.call("inbox_manage", **retry))
        self.assertEqual(after, self.records())
        period = await self.call("report_read", action="period_events", start=_DAY, end=_DAY)
        self.assertEqual(period["total"], 1)
        fact, = period["groups"][0]["events"]
        self.assertEqual({e["recordId"]: e["text"] for e in fact["effects"]}, dict(zip(keys, texts)))
        for key, text in zip(keys, texts):
            self.assertEqual((await self.call("project_updates", action="read", id=key))["brief"]["text"], text)
        self.assertEqual(await self.call("project_updates", action="read", id=keys[3]), before[3])
        self.assertEqual(await self.call("plan_read", action="task_readiness", plan_id=self.full), readiness)
        self.assertFalse(api.status(self.home, self.vault)["local"]["pending"])
