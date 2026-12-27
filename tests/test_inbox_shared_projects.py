"""One reviewed Inbox decision may have different effects in several independent projects."""

from __future__ import annotations

import json
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.inbox.api import Batch, Routing, validate_applied_inbox_events
from second_brain.planning.api import Cycles, Planning
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import Progress
from second_brain.project_records.api import read_updates, write_update

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class SharedProjectTests(MCPServerFixture):
    day = "2026-03-10"
    reported = "2026-03-12"

    def setUp(self):
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.scent, self.home = (storage.read_record(storage.create(self.root, "direction", label))["id"]
                                 for label in ("Парфюмерия", "Дом"))
        self.a = self.project("Весенняя композиция")
        self.b = self.project("Подбор флакона")
        self.c = self.project("Карточка аромата")
        self.other = self.project("Поставка сырья")
        self.work = self.task(self.a, "Согласовать образец")
        self.next = self.task(self.b, "Выбрать совместимый флакон")
        self.quote = f"{self.day}. Весенняя композиция утверждена. Подбор флакона и Карточка аромата получили образец."

    def project(self, title, *, direction=None, linked=False):
        body = ""
        if linked:
            path = storage.find_record(self.root, self.a)
            body = "## Связанные проекты\n\n- " + storage.markdown_link("Композиция", path, self.root / "Projects")
        path = storage.create(self.root, "project", title, direction=direction or self.scent, body=body)
        return storage.read_record(path)["id"]

    def task(self, parent, title):
        return self.call("task_manage", dict(action="create", title=title, project=parent))["id"]

    def card(self, key):
        return self.call("task_manage", dict(action="show", id=key, compact=False))

    def snapshot(self):
        return {p: (p.stat().st_mtime_ns, p.read_bytes())
                for folder in ("Projects", "Tasks", "Directions", "Settings/State/projects", "Settings/State/tasks")
                for p in (self.root / folder).rglob("*") if p.is_file()}

    def target(self, key, text, *, task=False, **kw):
        if task:
            return dict(kind="task", id=key, text=text, revision=self.card(key)["revision"], **kw)
        name = storage.read_record(storage.find_record(self.root, key))["title"]
        return dict(kind="project", id=key, text=text, project_quote=name,
                    revision=read_updates(self.root, key)["revision"], **kw)

    def request(self, *targets, quote=None, prior=None):
        quote = quote or self.quote
        item = self.call("inbox_manage", dict(action="capture_text", title="Письмо", text=quote))
        event = dict(line=1, quote=quote, direction=self.scent, rule_revision=None, targets=list(targets),
                     expected_revision=read_updates(self.root, self.a)["revision"])
        if prior:
            event.update(kind="context", same_as=dict(source_id=prior["source"]["id"],
                                                        event_id=prior["applied"][0]["eventId"]))
        else:
            event.update(kind="project_event", project=self.a, text="Композиция согласована.", date=self.day,
                         summary="Образец принят.")
        return dict(action="apply", path=item["path"], revision=item["revision"], actions=[event])

    def period(self, **kw):
        return self.call("report_read", dict(action="period_events", start=self.day, end=self.day, **kw))

    def test_grouped_sources_keep_complete_quotes_without_duplicate_flat_list(self):
        self.call("inbox_manage", self.request(self.target(self.b, "Проба получена.")))
        full = self.period(compact=False)
        groups = self.period(include_quotes=True)
        self.assertIn("items", full)
        self.assertNotIn("items", groups)
        self.assertEqual(groups["groups"], full["groups"])
        event, = groups["groups"][0]["events"]
        self.assertTrue(event["factId"])
        self.assertEqual(len(event["effects"]), 2)
        for effect in event["effects"]:
            self.assertEqual(effect["sources"][0]["quote"], self.quote)

    def test_three_distinct_project_effects_in_a_chunk_no_percentage_change(self):
        before = read_updates(self.root, self.other)
        tasks = [self.card(key) for key in (self.work, self.next)]
        header = "Письмо от " + self.reported
        item = self.call("inbox_manage", dict(action="capture_text", title="Письмо", text=header+"\n"+self.quote))
        window = self.call("inbox_read", dict(action="prepare_chunk", path=item["path"]))
        targets = [self.target(self.c, "Можно готовить описание.", summary="Есть образец для съёмки."),
                   self.target(self.b, "Появился материал для проверки совместимости.", summary="Сверяем тару.")]
        event = dict(kind="project_event", target=self.a, line=2, quote=self.quote, text="Принят образец.",
                     summary="Формула согласована.", date=self.day, reported_on=self.reported,
                     sources=[dict(line=1, quote=header)], targets=targets)
        request = dict(action="apply_chunk", chunk_id=window["chunkId"], default_context=True, actions=[event])
        receipt = self.call("inbox_manage", request)
        self.assertEqual(receipt["triageCount"], 0, receipt)
        self.assertEqual((receipt["sync"]["facts"], receipt["sync"]["cards"]), (1, 3))
        self.assertEqual(receipt, self.call("inbox_manage", request))
        page = self.period()
        self.assertEqual(page["total"], 1)
        fact, = page["groups"][0]["events"]
        self.assertEqual(fact["factId"], receipt["sync"]["items"][0]["factId"])
        self.assertEqual({e["recordId"]: e["text"] for e in fact["effects"]},
                         {self.a: event["text"], **{t["id"]: t["text"] for t in targets}})
        for key, summary in [(self.a, event["summary"]), *((t["id"], t["summary"]) for t in targets)]:
            row = read_updates(self.root, key)
            self.assertEqual(row["brief"]["text"], summary)
            saved, = row["events"]
            self.assertEqual((saved["date"], saved["reportedOn"]), (self.day, self.reported))
        self.assertEqual(self.period(date_field="reported")["total"], 0)
        self.assertEqual([self.card(k) for k in (self.work, self.next)], tasks)
        self.assertEqual(read_updates(self.root, self.other), before)

    def test_late_project_corroboration_keeps_manual_correction_and_one_fact(self):
        first = self.request(self.target(self.work, "Образец согласован.", task=True),
                             quote=f"{self.day}. Весенняя композиция утверждена.")
        receipt = self.call("inbox_manage", first)
        row = self.card(self.work)
        fact = row["latest"][0]
        self.call("task_manage", dict(action="readiness", id=self.work, revision=row["revision"], value=100,
                  actor="ai", date=self.day, kind="estimate", reason="Утверждён весь образец.", source=fact["sources"][0]))
        progress = Progress(self.root)
        progress.set_readiness(self.work, value=95, actor="manual", from_gantt=True, date=self.day, kind="estimate",
                               reason="Осталось получить подпись.", revision=self.card(self.work)["revision"])
        corrected = progress.readiness(self.work)
        second = self.request(self.target(self.b, "Начать проверку материала флакона."),
                              self.target(self.next, "Доступен образец.", task=True), prior=receipt,
                              quote="Утверждённый образец передан в проект «Подбор флакона».")
        confirmation = self.call("inbox_manage", second)
        self.assertFalse(confirmation["triage"], confirmation)
        self.assertEqual(confirmation["sync"]["items"][0]["factId"], receipt["sync"]["items"][0]["factId"])
        self.assertEqual(progress.readiness(self.work), corrected)
        self.assertEqual([r["value"] for r in corrected["items"]], ["95", "100"])
        event, = self.card(self.next)["latest"]
        self.assertEqual([s["id"] for s in event["sources"]], [first["revision"], second["revision"]])
        self.assertEqual(self.period()["total"], 1)
        self.assertEqual(len(self.period()["groups"][0]["events"][0]["effects"]), 2)
        before = self.snapshot()
        self.assertEqual(confirmation, self.call("inbox_manage", second))
        self.assertEqual(receipt, self.call("inbox_manage", first))
        self.assertEqual(before, self.snapshot())

    def test_stale_destination_stops_the_whole_fact_and_allows_technical_retry(self):
        request = self.request(self.target(self.work, "Согласовано.", task=True),
                               self.target(self.b, "Образец получен.", summary="Проверяем тару."),
                               self.target(self.next, "Готов материал для испытания.", task=True))
        write_update(self.root, self.b, field="brief", text="Ручное уточнение.", actor="manual",
                     revision=read_updates(self.root, self.b)["revision"])
        before = self.snapshot()
        refusal = self.call("inbox_manage", request)
        self.assertEqual(refusal["applied"], [])
        question, = refusal["triage"]
        self.assertEqual(question["reasonCode"], "revision_conflict")
        self.assertEqual(self.snapshot(), before)
        action = request["actions"][0]
        action["targets"][1]["revision"] = read_updates(self.root, self.b)["revision"]
        retry = dict(action="retry", id=question["id"], actions=[action])
        saved = self.call("inbox_manage", retry)
        self.assertFalse(saved["triage"], saved)
        self.assertEqual(read_updates(self.root, self.b)["brief"]["text"], "Ручное уточнение.")
        self.assertEqual(self.period()["total"], 1)
        self.assertEqual([self.card(k)["latestTotal"] for k in (self.work, self.next)], [1, 1])
        after = self.snapshot()
        self.assertEqual(saved, self.call("inbox_manage", retry))
        self.assertEqual(self.snapshot(), after)

    def test_only_named_projects_live_links_and_both_rules_can_cross_directions(self):
        isolated = self.project("Комната отдыха", direction=self.home)
        connected = self.project("Домашняя мастерская", direction=self.home, linked=True)
        other_work = self.task(connected, "Проверить запах на ткани")
        target = self.target(connected, "Проба доступна для мастерской.")
        no_id = {k: v for k, v in target.items() if k not in ("id", "revision")}
        for n, bad in enumerate((self.target(isolated, "Проба для комнаты."),
                                 dict(no_id, project_quote="Комната отдыха"),
                                 dict(no_id, project_quote="Поставка сырья"),
                                 dict(no_id, project_quote="мастерская"),
                                 dict(target, project_quote=""))):
            with self.subTest(n=n):
                request = self.request(bad, quote=f"{self.day}. Согласован образец {n}. Комната отдыха и Домашняя мастерская.")
                before = self.snapshot()
                failed = self.call("inbox_manage", request)
                self.assertTrue(failed["triage"], failed)
                self.assertEqual(self.snapshot(), before)
        # Explicit project ID does NOT require project_quote in the source quote.
        no_quote_target = {k: v for k, v in self.target(self.other, "Без упоминания имени.").items() if k != "project_quote"}
        ok_explicit = self.call("inbox_manage", self.request(no_quote_target, quote=f"{self.day}. Общая поставка."))
        self.assertFalse(ok_explicit["triage"], ok_explicit)
        blocked = Routing(self.root).set_rule(self.home, "Только чтение.", project_fields=[])
        task = self.target(other_work, "Можно пробовать на ткани.", task=True)
        request = self.request(task, target, quote=f"{self.day}. Домашняя мастерская получила утверждённый образец.")
        before = self.snapshot()
        self.assertTrue(self.call("inbox_manage", request)["triage"])
        self.assertEqual(before, self.snapshot())
        Routing(self.root).set_rule(self.home, "Только события.", project_fields=["event"],
                                    expected_revision=blocked["revision"])
        request = self.request(dict(target, summary="Не разрешено."), task,
                               quote=f"{self.day}. Образец для проекта «Домашняя мастерская» готов.")
        result = self.call("inbox_manage", request)
        self.assertFalse(result["triage"], result)
        self.assertEqual(self.card(other_work)["latestTotal"], 1)
        self.assertFalse(read_updates(self.root, connected)["brief"])
        self.assertEqual(self.period()["total"], 2)
        scoped = self.period(direction=self.home, compact=False)
        self.assertEqual(scoped["total"], 1)
        self.assertNotIn(self.a, str(scoped))
        self.assertNotIn("Композиция согласована.", str(scoped))

    def test_sourced_status_uses_ordinary_permission_and_no_task_completion(self):
        area = Routing(self.root).set_rule(self.scent, "Разрешены статусы.",
                                           project_fields=["event", "summary", "status"])
        text = f"{self.day}. Проба согласована. Подбор флакона. Статус проекта — На проверке."
        target = self.target(self.b, "Получен образец для подбора тары.")
        request = self.request(target, quote=text)
        request["actions"][0]["rule_revision"] = area["revision"]
        request["actions"].append(dict(kind="project", line=1, quote=text, direction=self.scent,
                                       project=self.b, field="status", value="На проверке",
                                       expected_revision=target["revision"], rule_revision=area["revision"]))
        before = self.card(self.next)
        saved = self.call("inbox_manage", request)
        self.assertFalse(saved["triage"], saved)
        self.assertEqual(self.call("record_get", dict(id=self.b))["status"], "На проверке")
        self.assertEqual(self.card(self.next), before)
        self.assertEqual(self.period()["total"], 1)
        current = self.snapshot()
        self.assertEqual(saved, self.call("inbox_manage", request))
        self.assertEqual(current, self.snapshot())

    def test_comment_code_or_ambiguous_alias_is_not_a_project_link(self):
        for n, pattern in enumerate(("<!--\n{}\n-->", "%%\n{}\n%%", "```\n{}\n```", "{}")):
            title = f"Выставка {n}"
            other = self.project(title, direction=self.home)
            path = storage.find_record(self.root, other)
            link = storage.markdown_link("Композиция", storage.find_record(self.root, self.a), path.parent)
            indent = "    " if n == 3 else ""
            with path.open("a", encoding="utf-8") as file:
                file.write("\n" + pattern.format("## Связанные проекты\n" + indent + "- " + link) + "\n")
            before = self.snapshot()
            request = self.request(self.target(other, "Можно готовить стенд."),
                                   quote=f"{self.day}. {title} получила образец.")
            self.assertTrue(self.call("inbox_manage", request)["triage"])
            self.assertEqual(self.snapshot(), before)
        self.call("record_write", dict(action="create", title="Другая партия", type="project",
                                       direction=self.home, aliases=["Подбор флакона"]))
        before = self.snapshot()
        by_quote = {k: v for k, v in self.target(self.b, "Пробу получили.").items() if k not in ("id", "revision")}
        request = self.request(by_quote)
        ambiguous = self.call("inbox_manage", request)
        self.assertEqual(ambiguous["triage"][0]["reasonCode"], "ambiguous_target")
        self.assertEqual(self.snapshot(), before)
        # Explicit ID resolves unambiguously without relying on project_quote.
        explicit = self.call("inbox_manage", self.request(
            self.target(self.b, "Пробу получили."),
            quote=f"{self.day}. Весенняя композиция утверждена. Партия Б.",
        ))
        self.assertFalse(explicit["triage"], explicit)

    def test_unverified_fanout_from_direction_or_incomplete_second_report_is_atomic(self):
        tasks = [self.target(t, "Уточнить использование пробы.", task=True) for t in (self.work, self.next)]
        before = self.snapshot()
        missing_project = self.request(tasks[1], quote=self.quote + " Ожидается выбор.")
        self.assertTrue(self.call("inbox_manage", missing_project)["triage"])
        self.assertEqual(self.snapshot(), before)
        for n, targets in enumerate((tasks, tasks + [dict(kind="project", id=k) for k in (self.a, self.b)])):
            req = self.request(*targets, quote=f"{self.day}. Опыт {n} завершён.")
            action = req["actions"][0]
            action.pop("project")
            action.update(kind="direction_event", expected_revision=read_updates(self.root, self.scent)["revision"])
            before = self.snapshot()
            self.assertTrue(self.call("inbox_manage", req)["triage"])
            self.assertEqual(before, self.snapshot())
        targets = [self.target(self.b, "Есть образец."), dict(kind="project", id=self.a, text="Первый вариант."),
                   dict(kind="project", id=self.a, text="Второй вариант.")]
        before = self.snapshot()
        conflict = self.request(*targets, quote=self.quote + " Нужна проверка.")
        self.assertTrue(self.call("inbox_manage", conflict)["triage"])
        self.assertEqual(before, self.snapshot())
        receipt = self.call("inbox_manage", self.request(tasks[0], self.target(self.b, "Есть образец."), tasks[1]))
        self.assertFalse(receipt["triage"], receipt)
        tasks = [dict(t, revision=self.card(t["id"])["revision"]) for t in tasks]
        second = self.request(*tasks, prior=receipt, quote="Оба проекта получили образец.")
        before = self.snapshot()
        self.assertTrue(self.call("inbox_manage", second)["triage"])
        self.assertEqual(self.snapshot(), before)

    def test_same_as_retry_is_bound_to_the_failed_event_and_targets(self):
        receipt = self.call("inbox_manage", self.request(self.target(self.b, "Есть образец.")))
        target = self.target(self.b, "Есть образец.")
        second = self.request(dict(target, revision="a"*64), prior=receipt,
                              quote="Подтверждаю получение образца для подбора тары.")
        before = self.snapshot()
        refused = self.call("inbox_manage", second)
        question, = refused["triage"]
        self.assertTrue(question["retryable"])
        event = dict(second["actions"][0], targets=[target])
        other = dict(event, same_as=dict(event["same_as"], event_id="0"*64))
        self.call("inbox_manage", dict(action="retry", id=question["id"], actions=[other]), expect_error=True)
        self.assertEqual(self.snapshot(), before)
        retry = dict(action="retry", id=question["id"], actions=[event])
        saved = self.call("inbox_manage", retry)
        self.assertFalse(saved["triage"], saved)
        self.assertEqual(saved, self.call("inbox_manage", retry))
        for key in (self.a, self.b):
            entry, = read_updates(self.root, key)["events"]
            self.assertEqual(len(entry["sources"]), 2)

    def test_equal_wording_two_batches_and_one_later_letter_confirming_both(self):
        receipts = []
        for number in (1, 2):
            req = self.request(self.target(self.b, "Образец доставлен."),
                               quote=f"{self.day}. Проба №{number} утверждена. Подбор флакона получил её.")
            receipts.append(self.call("inbox_manage", req))
        ids = {receipt["sync"]["items"][0]["factId"] for receipt in receipts}
        self.assertEqual(len(ids), 2)
        lines = ["Подтверждена доставка пробы №1.", "Подтверждена доставка пробы №2."]
        item = self.call("inbox_manage", dict(action="capture_text", text="\n".join(lines)))
        actions = [
            dict(kind="context", line=n, quote=line, rule_revision=None, direction=self.scent,
                 expected_revision=read_updates(self.root, self.a)["revision"],
                 same_as=dict(source_id=receipt["source"]["id"], event_id=receipt["applied"][0]["eventId"]),
                 targets=[self.target(self.b, "Образец доставлен.")])
            for n, (line, receipt) in enumerate(zip(lines, receipts), 1)
        ]
        req = dict(action="apply", path=item["path"], revision=item["revision"], actions=actions)
        confirmation = self.call("inbox_manage", req)
        self.assertFalse(confirmation["triage"], confirmation["triage"])
        self.assertEqual(confirmation, self.call("inbox_manage", req))
        page = self.period(compact=False)
        self.assertEqual(page["total"], 2)
        rows = page["groups"][0]["events"]
        self.assertEqual({row["factId"] for row in rows}, ids)
        for row in rows:
            self.assertEqual({e["recordId"] for e in row["effects"]}, {self.a, self.b})
            for effect in row["effects"]:
                first, second = effect["sources"]
                self.assertEqual(second["id"], item["revision"])
                self.assertIn(f"№{second['line']}", first["quote"])

    def test_same_line_different_keys_never_share_a_local_entry(self):
        for number, (a, b) in enumerate(((True, True), (True, False), (False, True), (False, False))):
            with self.subTest(equal_primary=a, equal_secondary=b):
                request = self.request(self.target(self.b, "Проба получена."),
                                       quote=f"{self.quote} Встреча {number}. Утверждены партии А и Б.")
                action, = request["actions"]
                request["actions"] = [
                    {**action, "fact_key": key, "text": "Принято." if a else f"Принято {key}.",
                     "targets": [{**action["targets"][0], "text": "Проба получена." if b else f"Получено {key}."}]}
                    for key in ("А", "Б")
                ]
                receipt = self.call("inbox_manage", request)
                self.assertFalse(receipt["triage"])
                self.assertEqual(self.call("inbox_manage", request), receipt)
                facts = {item["factId"] for item in receipt["sync"]["items"]}
                self.assertEqual(len(facts), 2)
                for project in (self.a, self.b):
                    _, links = state_store.get_domain(self.root, "project", project, "linkedFacts")
                    self.assertEqual(len({links[fact]["entry"] for fact in facts}), 2)
                report = self.period(compact=False, limit=100)
                events = [e for g in report["groups"] for e in g["events"] if e["factId"] in facts]
                self.assertEqual([len(e["effects"]) for e in events], [2, 2])

        self.assertEqual(self.period()["total"], 8)
        prior = dict(receipt, applied=[receipt["applied"][1]])
        later = self.request(self.target(self.b, request["actions"][1]["targets"][0]["text"]),
                             quote="Поступило подтверждение партии Б.", prior=prior)
        checked = self.call("inbox_manage", later)
        self.assertFalse(checked["triage"])
        self.assertEqual(checked["sync"]["items"][0]["factId"], receipt["sync"]["items"][1]["factId"])

    def two_steps(self, *, deferred=False, secondary_only=False):
        lines = [f"{self.quote} Одобрена партия {n}." for n in (1, 2)]
        item = self.call("inbox_manage", dict(action="capture_text", text="\n".join(lines)))
        actions = [
            dict(kind="project_event", line=i, quote=line, date=self.day, project=self.a, direction=self.scent,
                 text=f"Согласована партия {i}.", expected_revision=read_updates(self.root, self.a)["revision"],
                 rule_revision=None, targets=[self.target(self.b, f"Доставлена партия {i}.")])
            for i, line in enumerate(lines, 1)
        ]
        if deferred:
            actions[1]["targets"] = [self.target(self.work, "Образец принят.", task=True)]
        if secondary_only:
            actions[1].update(project=self.b, expected_revision=actions[1]["targets"][0]["revision"], targets=[])
        return dict(action="apply", path=item["path"], revision=item["revision"], actions=actions)

    def cut_step(self, *, after, secondary_only=False):
        request = self.two_steps(secondary_only=secondary_only)
        service = Batch(self.root)
        append = service.inbox.append_review_locked

        def interrupt(path, digest, entries, **kwargs):
            if entries[0][0]["op"] != "step":
                return append(path, digest, entries, **kwargs)
            if after:
                append(path, digest, entries, **kwargs)
            raise RuntimeError("interruption")

        with patch.object(service.inbox, "append_review_locked", interrupt), self.assertRaisesRegex(RuntimeError, "interruption"):
            service.apply({k: v for k, v in request.items() if k != "action"})
        self.assertEqual([len(read_updates(self.root, p)["events"]) for p in (self.a, self.b)], [int(after)] * 2)
        return request

    def assert_resumed(self, request, counts):
        receipt = self.call("inbox_manage", request)
        self.assertFalse(receipt["triage"])
        self.assertEqual(receipt["sync"]["facts"], 2)
        self.assertEqual([len(read_updates(self.root, p)["events"]) for p in (self.a, self.b)], counts)
        self.assertEqual(receipt, self.call("inbox_manage", request))
        self.assertEqual(self.period()["total"], 2)

    def test_crash_before_shared_step_commits_no_consequence(self):
        self.assert_resumed(self.cut_step(after=False), [2, 2])

    def test_crash_after_shared_step_reuses_final_revisions(self):
        self.assert_resumed(self.cut_step(after=True), [2, 2])

    def test_crash_after_shared_step_then_write_only_second_project(self):
        self.assert_resumed(self.cut_step(after=True, secondary_only=True), [1, 2])

    def test_manual_edit_after_shared_step_still_conflicts(self):
        request = self.cut_step(after=True)
        path = storage.find_record(self.root, self.b)
        path.write_text(path.read_text() + "\nВладелец приостановил поставку.\n")
        before = self.snapshot()
        receipt = self.call("inbox_manage", request)
        self.assertEqual(len(receipt["triage"]), 1)
        self.assertTrue(receipt["triage"][0]["retryable"])
        self.assertEqual(before, self.snapshot())
        self.assertEqual(receipt, self.call("inbox_manage", request))

    def test_old_full_and_mixed_history_load_identically_after_manual_edits(self):
        request = self.two_steps(deferred=True)
        receipt = self.call("inbox_manage", request)
        self.assertFalse(receipt["triage"])
        self.assertEqual(receipt["sync"]["needsReview"], 0)
        history, = (self.root / "Settings/State/history_links").glob("*.json")
        first, deferred = json.loads(history.read_bytes())["items"]
        self.assertEqual(first, {"step": 0})
        self.assertEqual(deferred, receipt["sync"]["items"][1])
        path = storage.find_record(self.root, self.b)
        path.write_text(path.read_text() + "\nРучная пометка.\n")
        before = self.snapshot()
        self.assertEqual(receipt, self.call("inbox_manage", request))
        history.write_text(json.dumps(receipt["sync"]))
        self.assertEqual(receipt, self.call("inbox_manage", request))
        self.assertEqual(before, self.snapshot())
        state = state_store.read_state(self.root, "project", self.a)["appliedInboxEvents"]
        token, entry = next(iter(state.items()))
        self.assertNotIn("key", entry)
        self.assertNotIn("kind", entry)
        kind, key = token.split(":")
        state[token] = dict(entry, kind=kind, key=key)
        self.assertEqual(validate_applied_inbox_events(state), state)
        state[token]["key"] = "0" * 64
        with self.assertRaises(ValueError):
            validate_applied_inbox_events(state)

    def test_closed_review_freezes_one_fact_and_keeps_all_four_consequences(self):
        request = self.request(self.target(self.b, "Доставлена партия."),
                               self.target(self.work, "Есть образец.", task=True),
                               self.target(self.next, "Возможна проверка.", task=True))
        receipt = self.call("inbox_manage", request)
        fact = receipt["sync"]["items"][0]["factId"]
        planning = Planning(self.root)
        plan = planning.create_plan("Поставка")["id"]
        for task in (self.work, self.next):
            planning.add_task(plan, task)
        cycles = Cycles(self.root)
        preview = cycles.preview(plan)
        cycles.close(plan, preview["revision"])
        for project in (self.a, self.b):
            state_store.write_domain(self.root, "project", project, "linkedFacts", {})
        query = dict(action="weekly_review", plan_id=plan, start=self.day, end=self.day, timezone="UTC")
        items = []
        while True:
            page = self.call("report_read", dict(query, limit=2, offset=len(items)))
            self.assertEqual((page["eventCount"], page["distinctFactCount"]), (4, 1))
            items.extend(page["items"])
            if not page["truncated"]:
                break
        self.assertEqual([e["factId"] for e in items if e["kind"] == "event"], [fact] * 4)
        saved = self.call("report_manage", dict(query, save=True))
        replay = self.call("report_manage", dict(query, save=True))
        self.assertEqual(saved["id"], replay["id"])
        self.assertTrue(replay["replayed"])
        edited = "Правка проекта после закрытия."
        path = storage.find_record(self.root, self.b)
        path.write_text(path.read_text().replace("Доставлена партия.", edited))
        page = self.call("report_read", dict(query, limit=100))
        self.assertNotIn(edited, str(page))
        self.assertEqual(page["eventCount"], 3)
        self.assertIsNone(page["distinctFactCount"])
        self.assertTrue(page["warningTotal"])

    def test_existing_collision_is_diagnosed_and_never_merged(self):
        request = self.request(self.target(self.b, "Образец доставлен."))
        receipt = self.call("inbox_manage", request)
        _, links = state_store.get_domain(self.root, "project", self.b, "linkedFacts")
        links["a" * 64] = next(iter(links.values()))
        state_store.write_domain(self.root, "project", self.b, "linkedFacts", links)
        before = self.snapshot()
        checked = self.call("vault_inspect", dict(action="check"))
        self.assertIn("state.structure", [issue["code"] for issue in checked["issues"]["items"]])
        self.assertEqual(self.period()["total"], 2)
        later = self.request(self.target(self.b, "Образец доставлен."),
                             quote="Поступило подтверждение доставки.", prior=receipt)
        self.assertTrue(self.call("inbox_manage", later)["triage"])
        self.assertEqual(before, self.snapshot())

    def test_staged_review_omits_unrelated_note_but_checks_duplicates_and_citations(self):
        from second_brain.inbox import intake_history

        note = storage.create(self.root, "note", "Склад", body="Склад принял образец.", direction=self.scent)
        unused = storage.create(self.root, "note", "Заявление", body="Смена прописки.", direction=self.home)
        original = intake_history.snapshot
        copied = []

        def observe(root, stage):
            result = original(root, stage)
            copied.append((stage / unused.relative_to(root)).exists())
            return result

        with patch.object(intake_history, "snapshot", observe):
            self.call("inbox_manage", self.request(self.target(self.b, "Доставлено.")))
        self.assertEqual(copied, [False])
        request = self.request(self.target(self.b, "Взяли пробу."), quote=self.quote + " Новая партия.")
        ref = dict(path=note.relative_to(self.root).as_posix(), line=storage.read_record(note)["body_start"],
                   quote="Склад принял образец.")
        request["actions"][0]["sources"] = [ref]
        applied = self.call("inbox_manage", request)
        self.assertFalse(applied["triage"])
        self.assertIn(ref["quote"], [s["quote"] for e in read_updates(self.root, self.b)["events"] for s in e["sources"]])

    def test_note_with_duplicate_project_id_is_never_omitted(self):
        request = self.request(self.target(self.b, "Проверка."), quote=self.quote + " На проверке.")
        unused = storage.create(self.root, "note", "Заявление", body="Смена прописки.", direction=self.home)
        unused.write_text(unused.read_text().replace(storage.read_record(unused)["id"], self.b))
        before = self.snapshot()
        self.assertTrue(self.call("inbox_manage", request)["triage"])
        self.assertEqual(before, self.snapshot())

    def test_external_note_change_during_rehearsal_blocks_publication(self):
        from second_brain.inbox import intake_history

        note = storage.create(self.root, "note", "Поправка", body="Переезд.", direction=self.home)
        request = self.request(self.target(self.b, "Доставлено."))
        original = intake_history.snapshot
        before = self.snapshot()

        def move(root, stage):
            result = original(root, stage)
            note.rename(note.with_name("Переезд.md"))
            return result

        with patch.object(intake_history, "snapshot", move):
            self.assertTrue(self.call("inbox_manage", request)["triage"])
        self.assertEqual(before, self.snapshot())
