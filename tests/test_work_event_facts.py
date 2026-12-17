"""One reviewed Inbox fact can have separate consequences in two projects."""

from __future__ import annotations

from examples.planning_vault import create_examples
from second_brain.core import state_store, storage
from second_brain.inbox.linked_history import sync_fact
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Gantt, Planning, work_events

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class WorkEventFactsTests(MCPServerFixture):
    day = "2026-04-15"
    quote = "15.04.2026 подтверждено общее окно переключения для базы заказов и кабинета поддержки."
    impacts = ("Можно восстановить базу в новом кластере.", "Можно переключить вход в кабинет.")

    def setUp(self):
        super().setUp()
        create_examples(self.root)
        records = {record["title"]: record for _, record in storage.iter_records(self.root)}
        self.projects = [records[title] for title in ("Переезд базы заказов", "Запуск кабинета поддержки")]
        planning = Planning(self.root)
        self.tasks = [planning.create_task(title, project=project["id"])["id"] for title, project in
                      zip(("Восстановить базу", "Переключить вход"), self.projects)]
        self.plans = [planning.create_plan(title)["id"] for title in ("Квартал", "Неделя")]
        for plan, order in zip(self.plans, (self.tasks, reversed(self.tasks))):
            for task in order:
                planning.add_task(plan, task)
        self.gantt = Gantt(self.root)
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)

    def apply(self, *, keys=None, impacts=None, quote=None, dates=None):
        quote = quote or self.quote
        capture = self.call("inbox_manage", dict(action="capture_text", text=quote))
        actions = []
        for index, project in enumerate(self.projects):
            current = self.call("project_updates", dict(action="read", id=project["id"]))
            target = dict(kind="task", id=self.tasks[index], text=(impacts or self.impacts)[index])
            action = dict(kind="project_event", direction=project["direction"], project=project["id"],
                          expected_revision=current["revision"], rule_revision=None, line=1, quote=quote,
                          date=dates[index] if dates else self.day, targets=[target])
            if keys:
                action["fact_key"] = keys[index]
            actions.append(action)
        result = self.call("inbox_manage", dict(action="apply", path=capture["path"],
                                                 revision=capture["revision"], actions=actions))
        self.assertEqual(result["sync"]["needsReview"], 0, result["sync"])
        return result["sync"]

    def page(self, plan, offset=0, limit=1):
        return self.call("plan_read", dict(action="task_show", kind="plan", plan_id=plan, id=plan,
                                            work_events=True, offset=offset, limit=limit))

    def manual(self, task, text, date, **fields):
        row = self.gantt.detail(task)
        self.gantt.edit(dict(id=task, field="latest", revision=row["revision"], actor="manual",
                             date=date, text=text, **fields))

    def test_one_fact_two_consequences_in_both_plans_and_one_in_each_project_group(self):
        sync = self.apply()
        self.assertEqual(sync["facts"], 1)
        first, other = (self.page(plan) for plan in self.plans)
        self.assertEqual(first, other)
        self.assertEqual((first["total"], first["truncated"]), (1, False))
        fact, = first["items"]
        self.assertEqual(fact["factId"], sync["items"][0]["factId"])
        self.assertEqual(fact["sources"][0]["quote"], self.quote)
        self.assertEqual(fact["date"], self.day)
        self.assertEqual(len(fact["effects"]), 2)
        for task, project, text in zip(self.tasks, self.projects, self.impacts):
            row = self.gantt.detail(task)
            entry, = row["latest"]
            self.assertIn(dict(taskId=task, taskPath=row["path"], taskTitle=row["title"], text=text,
                               entryId=entry["id"], projectId=project["id"]), fact["effects"])
            scoped = work_events(self.root, self.plans[0], "group", "project/" + project["id"], limit=1, offset=0)
            local, = scoped["items"]
            self.assertNotIn("effects", local)
            self.assertEqual((local["taskId"], local["text"], local["factId"]), (task, text, fact["factId"]))
        self.manual(self.tasks[0], "Ожидаем окно.", "2026-04-14")
        self.manual(self.tasks[1], "Проверка началась.", "2026-04-16")
        for plan in self.plans:
            pages = [self.page(plan, offset) for offset in range(4)]
            self.assertEqual([page["total"] for page in pages], [3] * 4)
            self.assertEqual([page["truncated"] for page in pages], [True, True, False, False])
            self.assertEqual(pages[-1]["items"], [])
            rows = [page["items"][0] for page in pages[:3]]
            self.assertEqual([r["date"] for r in rows], ["2026-04-16", self.day, "2026-04-14"])
            self.assertEqual(rows[1], fact)
            self.assertNotIn("factId", rows[0])

    def test_distinct_facts_on_same_line_and_date_with_identical_wording_survive(self):
        text = "Проверка пройдена."
        sync = self.apply(keys=["database", "portal"], impacts=[text, text],
                          quote="15.04.2026 проверены восстановление базы и одноразовый вход в кабинет.")
        expected = {item["factId"] for item in sync["items"]}
        self.assertEqual(len(expected), 2)
        self.assertEqual(self.page(self.plans[0], limit=2), self.page(self.plans[1], limit=2))
        for plan in self.plans:
            pages = [self.page(plan, offset) for offset in range(2)]
            self.assertEqual([page["total"] for page in pages], [2, 2])
            rows = [page["items"][0] for page in pages]
            self.assertEqual({row["factId"] for row in rows}, expected)
            self.assertTrue(all(row["text"] == text and "effects" not in row for row in rows))

    def test_manual_correction_preserves_both_histories(self):
        self.apply()
        task = self.tasks[0]
        entry, = self.gantt.detail(task)["latest"]
        self.manual(task, "Окно ещё нужно согласовать.", self.day, entryId=entry["id"])
        page = self.page(self.plans[0], limit=2)
        self.assertEqual(page["total"], 2)
        corrected, = [event for event in page["items"] if event["manual"]]
        self.assertEqual(corrected["text"], "Окно ещё нужно согласовать.")
        self.assertNotIn("factId", corrected)
        self.assertFalse(any("effects" in event for event in page["items"]))

    def test_mismatched_entry_digest_is_not_evidence_of_a_shared_fact(self):
        sync = self.apply()
        task = self.tasks[0]
        _, links = state_store.get_domain(self.root, "task", task, "linkedFacts")
        links[sync["items"][0]["factId"]]["digest"] = "0" * 64
        state_store.write_domain(self.root, "task", task, "linkedFacts", links)
        page = self.page(self.plans[0], limit=2)
        self.assertEqual(page["total"], 2)
        self.assertEqual([event["taskId"] for event in page["items"] if "factId" not in event], [task])

    def test_withdrawn_shared_access_hides_original_and_does_not_group(self):
        self.apply(impacts=[self.quote, self.quote])
        source = self.gantt.detail(self.tasks[0])["latest"][0]["sources"][0]
        receipt = self.root / "Sources" / "Processed" / (source["id"] + ".md")
        with receipt.open("a", encoding="utf-8") as file:
            file.write(f"\n- Факт · Личное · строка 1 — {self.quote}\n")
        page = self.page(self.plans[0], limit=2)
        self.assertEqual(page["total"], 2)
        self.assertNotIn(self.quote, str(page))
        for row in page["items"]:
            self.assertNotIn("factId", row)
            self.assertEqual(row["sources"], [{"unavailable": True}])

    def test_disagreeing_dates_are_not_merged(self):
        sync = self.apply(quote="15.04.2026 и 16.04.2026 согласовали окна переключения двух систем.",
                          dates=[self.day, "2026-04-16"])
        self.assertEqual(sync["facts"], 1)
        page = self.page(self.plans[0], limit=2)
        self.assertEqual([event["date"] for event in page["items"]], ["2026-04-16", self.day])

    def test_additional_source_belongs_only_to_the_corroborated_task(self):
        sync = self.apply()
        quote = "15.04.2026 подтверждено окно для базы."
        path = storage.create(self.root, "note", "Подтверждение", quote)
        source = dict(path=path.relative_to(self.root).as_posix(), line=storage.read_record(path)["body_start"],
                      quote=quote)
        result = sync_fact(self.root, dict(fact_id=sync["items"][0]["factId"], direction=self.projects[0]["direction"],
                                           sources=[source], text=quote, same_as=True, date=self.day,
                                           targets=[dict(kind="task", id=self.tasks[0])]))
        self.assertEqual(result["items"][0]["sources_added"], 1)
        fact, = self.page(self.plans[0])["items"]
        refs = {impact["taskId"]: [s["quote"] for s in impact.get("sources", fact["sources"])]
                for impact in fact["effects"]}
        self.assertEqual(refs, {self.tasks[0]: [self.quote, quote], self.tasks[1]: [self.quote]})
        path.write_text(path.read_text(encoding="utf-8").replace(quote, "Новая запись."), encoding="utf-8")
        page = self.page(self.plans[0], limit=2)
        self.assertEqual(page["total"], 2)
        stale, = [row for row in page["items"] if row["taskId"] == self.tasks[0]]
        self.assertEqual(stale["sources"][0]["quote"], self.quote)
        self.assertTrue(stale["sources"][1]["unavailable"])
        self.assertNotIn("factId", stale)
