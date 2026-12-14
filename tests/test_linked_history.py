"""Public fact reconciliation on disposable vaults and the standalone KR workflow."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest

from second_brain.core import state_store, storage
from second_brain.inbox.api import Routing
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Cycles, Gantt, GanttGroups, work_events
from second_brain.project_records import api as streams
from second_brain.inbox.linked_history import sync_fact

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class LinkedHistoryTests(MCPServerFixture):
    def setUp(self):
        super().setUp()
        self.groups = GanttGroups(self.root)
        self.gantt = Gantt(self.root)
        self.planning = self.groups.planning
        self.okr = self.groups.okr
        self.it, self.home, self.scent = [
            storage.read_record(storage.create(self.root, "direction", title))["id"]
            for title in ("ИТ", "Дом", "Парфюмерия")
        ]
        self.project = storage.read_record(storage.create(self.root, "project", "Выпуск", direction=self.it))["id"]
        self.task = self.planning.create_task("Проверка", project=self.project, due="2026-12-01", kind="milestone")["id"]
        self.plan, self.other = [self.planning.create_plan(title)["id"] for title in ("Квартал", "Неделя")]
        for plan in (self.plan, self.other):
            self.planning.add_task(plan, self.task)
        self.goal = self.okr.create_objective("Запустить", plan_id=self.plan, direction=self.it)["id"]
        self.result = self.okr.create("Доступность", objective_id=self.goal, task_ids=[self.task])["id"]
        self.independent = self.okr.create("Вне плана", objective="Качество", direction=self.it, task_ids=[self.task])["id"]
        self.source = self.note("Протокол", "2026-11-26. Запуск проверен. Риск снят.")
        self.base = dict(fact_id="fact", text="Запуск проверен.", date="2026-11-26", sources=[self.source], direction=self.it)

    def note(self, title, quote):
        path = storage.create(self.root, "note", title, quote)
        return {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"], "quote": quote}

    def apply(self, *targets, **options):
        fact = {**self.base, "targets": list(targets), **options}
        result = sync_fact(self.root, fact)
        self.assertEqual(result["fact_id"], fact["fact_id"])
        return result["items"]

    def snapshot(self):
        return {p: p.read_bytes() for folder in ("Tasks", "Plans", "Projects", "Directions", "Settings/State")
                for p in (self.root / folder).rglob("*") if p.is_file()}

    def task_target(self, **options):
        return dict(kind="task", id=self.task, **options)

    def test_one_task_two_periods_implicit_links_and_explicit_level_specific_history(self):
        before = self.gantt.detail(self.task)
        targets = [
            self.task_target(plan_id=self.plan, summary="Принято."),
            self.task_target(plan_id=self.other, summary="Принято."),
            dict(kind="key_result", id=self.result),
            dict(kind="key_result", id=self.independent, text="Проверено качество.", summary="Готово • Сделано: проверка"),
            dict(kind="objective", id=self.goal, text="Риск для цели снят."),
            dict(kind="group", id="project/" + self.project, plan_id=self.plan, text="Снят риск выпуска."),
            dict(kind="plan", id=self.plan, text="Для квартала снят риск."),
            dict(kind="project", id=self.project, summary="Готовность подтверждена."),
            dict(kind="direction", id=self.it),
        ]
        receipts = self.apply(*targets)
        self.assertTrue(all(item["history"] in ("linked", "added") for item in receipts), receipts)
        self.assertEqual(sum(r["kind"] == "task" for r in receipts), 1)
        self.assertEqual({r["id"] for r in receipts if r["kind"] == "plan"}, {self.plan, self.other})
        self.assertEqual(next(r for r in receipts if r["id"] == self.result)["history"], "linked")
        self.assertEqual(self.groups.detail(self.plan, "key_result", self.result)["latestTotal"], 0)
        self.assertEqual(work_events(self.root, self.plan, "key_result", self.result, limit=1, offset=0)["total"], 1)
        self.assertEqual(self.groups.detail(self.plan, "objective", self.goal)["latest"][0]["text"], "Риск для цели снят.")
        self.assertEqual(self.groups.detail(None, "key_result", self.independent)["latestTotal"], 1)
        self.assertFalse(self.groups.detail(self.other, "group", "project/" + self.project)["stored"])
        after = self.gantt.detail(self.task)
        self.assertEqual(after["latestTotal"], 1)
        self.assertEqual(after["brief"]["text"], "Принято.")
        self.assertEqual(after["latest"][0]["sources"][0]["quote"], self.source["quote"])
        for field in ("kind", "due", "forecast", "completed", "readiness"):
            self.assertEqual(after[field], before[field])
        self.assertIsNone(self.okr.show(self.independent)["measurement"])
        saved = self.snapshot()
        self.assertFalse(any(row["history"] == "added" for row in self.apply(*targets)))
        self.assertEqual(self.snapshot(), saved)
        self.assertEqual(self.apply(dict(kind="key_result", id=self.result))[0]["history"], "linked")

    def test_existing_origin_stays_untouched_and_unrelated_and_stale_targets_are_isolated(self):
        before = streams.write_update(self.root, self.project, field="event", text=self.base["text"],
                                      revision=streams.read_updates(self.root, self.project)["revision"],
                                      date=self.base["date"], sources=[self.source])
        foreign = self.planning.create_task("Другое", direction=self.home)["id"]
        unrelated = self.okr.create("Не связан", objective_id=self.goal)["id"]
        receipts = self.apply(self.task_target(), dict(kind="task", id=foreign), dict(kind="key_result", id=unrelated),
                              dict(kind="project", id=self.project, summary="Не применять."),
                              dict(kind="key_result", id=self.result, text="Изменить.", revision="stale"),
                              origin_id=self.project)
        statuses = {r["id"]: r["history"] for r in receipts}
        self.assertEqual(statuses[self.task], "added")
        self.assertEqual(statuses[self.project], "existing")
        for identifier in (foreign, unrelated, self.result):
            self.assertEqual(statuses[identifier], "needs_review")
        self.assertEqual(streams.read_updates(self.root, self.project), before)
        self.assertEqual(self.gantt.detail(foreign)["latestTotal"], 0)
        with self.assertRaises(storage.ConflictError):
            self.apply(self.task_target(), origin_id=self.project, text="Другая формулировка.")

    def test_one_line_two_facts_two_documents_one_event_each_and_replay(self):
        targets = [self.task_target(), dict(kind="key_result", id=self.independent, text="Приёмка подтверждена."),
                   dict(kind="project", id=self.project)]
        first = self.apply(*targets)
        other = self.note("Итоги", "2026-11-26. Испытания прошли.")
        confirmed = self.apply(*targets, same_as=True, sources=[other], text="Проверка пройдена.")
        for row in confirmed:
            if row["kind"] not in ("task", "project") and row["id"] != self.independent:
                continue
            self.assertEqual(row["history"], "existing")
            self.assertEqual(row["sources_added"], 1)
            self.assertEqual(row["entry_id"], next(e["entry_id"] for e in first if e["id"] == row["id"]))
        saved = self.snapshot()
        self.apply(*targets, same_as=True, sources=[other])
        self.assertEqual(saved, self.snapshot())
        for row in (self.gantt.detail(self.task), self.groups.detail(None, "key_result", self.independent)):
            self.assertEqual(row["latestTotal"], 1)
            self.assertEqual([s["quote"] for s in row["latest"][0]["sources"]], [self.source["quote"], other["quote"]])
        self.assertEqual(len(streams.read_updates(self.root, self.project)["events"][0]["sources"]), 2)
        self.assertEqual(len(self.gantt.detail(self.task)["history"][0]["beforeSources"]), 1)
        self.apply(self.task_target(), fact_id="another", text="Риск снят.")
        self.assertEqual(self.gantt.detail(self.task)["latestTotal"], 2)

    def test_only_reviewed_explicit_origin_summary_can_change_the_original_card(self):
        for kind, card in (("project", self.project), ("direction", self.it)):
            before = streams.write_update(self.root, card, field="event", text=self.base["text"],
                                          revision=streams.read_updates(self.root, card)["revision"],
                                          date=self.base["date"], sources=[self.source])
            event = before["events"][0]["entryId"]
            options = {"origin_id": card, "origin_entry_id": event}
            target = dict(kind=kind, id=card, summary="Выпуск проверен.", revision=before["revision"])
            self.apply(target, **options)
            self.apply(dict(kind=kind, id=card), **options, recovering=True, summary="Общая сводка.")
            self.assertEqual(streams.read_updates(self.root, card), before)
            stale = self.apply(dict(target, revision="stale"), **options, recovering=True)[0]
            self.assertEqual(stale["summary"], "needs_review")
            receipt = self.apply(target, **options, recovering=True)[0]
            self.assertEqual((receipt["history"], receipt["summary"]), ("existing", "updated"))
            after = streams.read_updates(self.root, card)
            self.assertEqual(after["brief"]["text"], target["summary"])
            self.assertEqual(after["brief"]["author"], "ai")
            self.assertEqual([item["entryId"] for item in after["events"]], [event])
            self.apply(target, **options, recovering=True)
            self.assertEqual(streams.read_updates(self.root, card), after)
            manual = streams.write_update(self.root, card, field="brief", text="Решение владельца.",
                                          revision=after["revision"], actor="manual")
            target["revision"] = manual["revision"]
            self.assertEqual(self.apply(target, **options, recovering=True)[0]["summary"], "manual_preserved")
            self.assertEqual(streams.read_updates(self.root, card), manual)

    def test_recovered_origin_respects_newer_decisions_and_disabled_summary_permission(self):
        before = streams.write_update(self.root, self.project, field="event", text=self.base["text"],
                                      revision=streams.read_updates(self.root, self.project)["revision"],
                                      date=self.base["date"], sources=[self.source])
        target = dict(kind="project", id=self.project, summary="Первоначальный итог.")
        options = dict(origin_id=self.project, recovering=True)
        newer = self.note("После проверки", "2026-11-30. Выпуск отложили.")
        decision = streams.write_update(self.root, self.project, revision=before["revision"], field="event",
                                        text="Отложили.", date="2026-11-30", sources=[newer])
        last = streams.write_update(self.root, self.project, revision=decision["revision"], field="brief",
                                    text="Выпуск отложили.", sources=[newer])
        self.assertEqual(self.apply(target, **options)[0]["summary"], "newer_preserved")
        Routing(self.root).set_rule(self.it, "Только события проекта.", project_fields=["event"])
        self.assertEqual(self.apply(target, **options)[0]["summary"], "not_permitted")
        self.assertEqual(streams.read_updates(self.root, self.project), last)

    def test_marker_never_resurrects_manual_edit_removed_event_or_replaced_source(self):
        self.apply(self.task_target())
        replacement = self.note("Итоги", "2026-11-26. Запуск проверен повторно.")
        row = self.gantt.detail(self.task)
        path = self.root / row["path"]
        original = path.read_bytes()
        for changed in (original.replace(self.base["text"].encode(), "Решение владельца".encode()),
                        original.split("## Последнее".encode())[0]):
            path.write_bytes(changed)
            receipt = self.apply(self.task_target(), same_as=True, sources=[replacement])[0]
            self.assertEqual(receipt["history"], "needs_review", receipt)
            self.assertEqual(path.read_bytes(), changed)
            path.write_bytes(original)
        source = self.root / self.source["path"]
        source.write_text(source.read_text().replace("Запуск", "Ответ"), encoding="utf-8")
        self.assertEqual(self.apply(self.task_target(), same_as=True, sources=[replacement])[0]["history"], "needs_review")
        self.assertEqual(path.read_bytes(), original)

    def test_manual_and_more_recent_briefs_survive_late_events_prior_versions_preserved(self):
        target = self.task_target(summary="Первый итог.")
        self.apply(target)
        next_source = self.note("Текущая ситуация", "2026-11-30. Условия утверждены.")
        self.apply(self.task_target(summary="Действующее решение."), fact_id="latest", text="Утвердили.",
                   date="2026-11-30", sources=[next_source])
        row = self.gantt.detail(self.task)
        self.assertEqual(row["brief"]["text"], "Действующее решение.")
        self.assertEqual(row["history"][0]["before"], "Первый итог.")
        self.assertEqual(row["history"][0]["beforeAuthor"], "ai")
        self.assertEqual(row["history"][0]["beforeSources"][0]["quote"], self.source["quote"])
        delayed = self.apply(target, fact_id="earlier", text="Дополнение к проверке.")[0]
        self.assertEqual((delayed["history"], delayed["summary"]), ("added", "newer_preserved"))
        row = self.gantt.detail(self.task)
        self.gantt.edit(dict(id=self.task, field="brief", revision=row["revision"], actor="manual", text="Решение владельца."))
        manual = self.apply(target, fact_id="unknown", text="Без даты.", date=None)[0]
        self.assertEqual((manual["history"], manual["summary"]), ("added", "manual_preserved"))
        self.assertEqual(self.gantt.detail(self.task)["brief"]["text"], "Решение владельца.")

    def test_closed_rows_sealed_independent_result_and_open_work_continue(self):
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        snapshot = self.okr.board(self.plan)
        rows = self.apply(self.task_target(), dict(kind="plan", id=self.plan, text="Период."),
                          dict(kind="key_result", id=self.result, text="Закрыто."),
                          dict(kind="objective", id=self.goal, text="Цель."))
        self.assertEqual({item["id"] for item in rows if item["history"] == "closed"}, {self.plan, self.goal, self.result})
        self.assertEqual(self.okr.board(self.plan), snapshot)
        self.assertIn(self.independent, [item["id"] for item in rows if item["history"] == "linked"])
        with self.assertRaises(storage.ConflictError):
            self.groups.detail(None, "key_result", self.result)

    def test_directions_permissions_invalid_date_and_nonpublic_input(self):
        for direction in (self.it, self.home, self.scent):
            task = self.planning.create_task("Проверка " + direction, direction=direction)["id"]
            result = self.apply(dict(kind="task", id=task), direction=direction)
            self.assertEqual(result[0]["history"], "added")
        Routing(self.root).set_rule(self.it, "Только чтение проекта", project_fields=[])
        self.assertEqual(self.apply(self.task_target())[0]["history"], "not_permitted")
        for options in ({"date": "2026-12-12"}, {"visibility": "personal"}, {"sources": []},
                        {"sources": [{**self.source, "quote": "Неверная цитата"}]}):
            with self.assertRaises(ValueError):
                self.apply(self.task_target(), **options)
        with self.assertRaises(ValueError):
            self.apply(dict(kind="person", id="someone"))
        self.assertEqual(self.gantt.detail(self.task)["latestTotal"], 0)
        self.assertIsNone(state_store.read_state(self.root, "task", self.task))

    def test_standalone_result_mcp_cli_revision_feedback_and_work_events(self):
        self.apply(self.task_target())
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        call = self._call_helper(server)
        view = dict(kind="key_result", id=self.independent)
        detail = call("plan_read", {**view, "action": "task_show"})
        self.assertIsNone(detail["planId"])
        event = dict(field="latest", revision=detail["revision"], sources=[self.source], date=self.base["date"], text="Решение.")
        updated = call("task_manage", {**view, **event, "action": "gantt_edit"})
        self.assertEqual(updated["latestTotal"], 1)
        call("task_manage", {**view, **event, "action": "gantt_edit"}, expect_error=True)
        call("plan_read", {**view, "id": self.result, "action": "task_show"}, expect_error=True)
        self.assertEqual(call("plan_read", {**view, "action": "task_show", "work_events": True})["total"], 1)
        self.assertEqual(call("plan_read", {**view, "action": "task_show", "changes": True})["total"], 1)
        self.assertLess(len(json.dumps(updated, ensure_ascii=False).encode()), 8800)

        def cli(*args, data=None):
            value = subprocess.run([sys.executable, "-m", "second_brain", "--vault", str(self.root), *args],
                                   input=json.dumps(data) if data else None, text=True, capture_output=True, timeout=15)
            self.assertEqual(value.returncode, 0, value.stderr)
            return json.loads(value.stdout)

        row = cli("gantt-row", self.independent, "--kind", "key_result")
        self.assertEqual(row["revision"], updated["revision"])
        saved = cli("gantt-edit", data=dict(**view, revision=row["revision"], field="brief", sources=[self.source],
                                            text="Принято • Сделано: проверка"))
        self.groups.edit(None, "key_result", self.independent, dict(revision=saved["revision"], actor="manual",
                                                                   field="brief", text="Ручная сводка"))
        pending = next(item for item in self.groups.pending() if item["id"] == self.independent)
        self.assertIsNone(pending["planId"])
        self.groups.acknowledge(self.independent, pending["token"])
        self.assertNotIn(self.independent, [r["id"] for r in self.groups.pending()])
