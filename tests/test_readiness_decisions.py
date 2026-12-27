"""Automatic estimates use a real result once, preserving the independent history of each task."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest

from second_brain.core import evidence, state_store, storage
from second_brain.inbox.api import Batch, Routing
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import Progress
from second_brain.planning.api import Planning, plan_readiness


DAY = "2026-04-15"
LATER = "2026-04-16"
Json = dict[str, Any]


class ReadinessDecisions(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Synthetic")
        self.server = SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)
        self.planning = Planning(self.root)
        self.service = Progress(self.root)
        self.serial = 0

    def call(self, tool: str, **args: Any) -> Json:
        reply = self.server.call_tool(tool, args)
        self.assertFalse(reply["isError"], reply["content"][0]["text"][:300])
        return reply["structuredContent"]

    def task(self, area: str = "ИТ", title: str = "Проверить сборку") -> Json:
        self.serial += 1
        direction = storage.read_record(storage.create(self.root, "direction", f"{area} {self.serial}"))
        project = storage.read_record(storage.create(
            self.root, "project", f"Проект {self.serial}", direction=direction["id"],
        ))
        task = self.planning.create_task(title, project=project["id"])
        return dict(id=task["id"], project=project["id"], direction=direction["id"])

    def event(self, task: Json, text: str, day: str = DAY, *, target: Json | None = None) -> Json:
        self.serial += 1
        quote = f"{day}. {text}"
        label = f"Письмо {self.serial}"
        doc = self.call("inbox_manage", action="capture_text", text=quote + "\n" + label)
        project = self.call("plan_read", action="project_updates", id=task["project"])
        identifier = (target or task)["id"]
        event = dict(kind="project_event", direction=task["direction"], project=task["project"],
                     date=day, rule_revision=None, expected_revision=project["revision"], line=1, quote=quote,
                     targets=[dict(kind="task", id=identifier, revision=self.planning.task(identifier)["revision"])])
        receipt = self.call("inbox_manage", action="apply", path=doc["path"], revision=doc["revision"],
                            actions=[event, dict(kind="context", line=2, quote=label)])
        self.assertEqual(receipt["sync"]["needsReview"], 0)
        row = self.call("plan_read", action="task_show", task_id=identifier)
        return next(e for e in row["latest"] if e["sources"][0]["id"] == receipt["source"]["id"])

    def decide(self, task: Json, event: Json, value: int, *, reject: bool = False, **overrides: Any) -> Json:
        before = self.service.readiness(task["id"])
        args = dict(action="readiness", id=task["id"], date=event["date"], kind="estimate", value=value,
                    source=event["sources"][0], reason="Проверены результаты и оставшийся объём.",
                    actor="ai", revision=before["revision"])
        reply = self.server.call_tool("task_manage", {**args, **overrides})
        after = self.service.readiness(task["id"])
        self.assertEqual(reply["isError"], reject, reply["content"][0]["text"][:300])
        if reject:
            self.assertEqual(after, before)
        else:
            self.assertEqual(after["readiness"], reply["structuredContent"]["readiness"])
        return after

    def test_initial_and_subsequent_inbox_estimates_on_three_directions(self) -> None:
        for area, title, first, second in (
            ("ИТ", "Проверить сборку", "Проверили два модуля.", "Сверили выгрузку."),
            ("Личное", "Собрать вещи", "Упаковали книги.", "Перевезли одежду."),
            ("Парфюмерия", "Сравнить пробы", "Проверили пробу 1.", "Проверили пробу 2."),
        ):
            with self.subTest(area=area):
                task = self.task(area, title)
                a = self.event(task, first)
                b = self.event(task, second)
                self.decide(task, a, 40, reject=True, date=LATER)
                self.decide(task, a, 40, reject=True, date="2099-12-01")
                saved = self.decide(task, a, 40)
                self.assertEqual(saved["readiness"]["workEventId"], a["id"])
                self.assertEqual(self.decide(task, a, 40), saved)
                self.decide(task, a, 95, reject=True)
                self.decide(task, a, 40, reason="Иная формулировка.", reject=True)
                changed = self.decide(task, b, 75)
                self.assertEqual(changed["items"][1:], saved["items"])
                self.assertEqual(changed["readiness"]["workEventId"], b["id"])
                self.decide(task, a, 50, reject=True)
                self.decide(task, self.event(task, "Сверили итоговый список.", LATER), 0, reject=True)

    def test_old_first_estimate_without_an_event_id_uses_the_original_journal_order(self) -> None:
        task = self.task()
        first = self.event(task, "Сверили спецификацию.")
        second = self.event(task, "Завершили испытания.")
        self.decide(task, first, 40)
        _, rows = state_store.get_domain(self.root, "task", task["id"], "readiness")
        rows[0].pop("workEventId")
        state_store.write_domain(self.root, "task", task["id"], "readiness", rows)
        self.decide(task, first, 95, reject=True)
        saved = self.decide(task, second, 70)
        self.assertEqual(saved["readiness"]["workEventId"], second["id"])
        self.assertNotIn("workEventId", saved["items"][1])

    def test_one_day_candidate_order_and_owner_cutoff(self) -> None:
        task = self.task()
        plan = self.planning.create_plan("Неделя")
        self.planning.add_task(plan["id"], task["id"])
        early = self.event(task, "Проверили протокол.")
        self.service.set_readiness(task["id"], actor="manual", kind="estimate", reason="Сверка", value=30,
                                   revision=self.planning.task(task["id"])["revision"], date=DAY)
        first = self.event(task, "Выполнили проверку, завтра обсудим отчёт.")
        second = self.event(task, "Подписали акт приёмки.")

        def candidates() -> list[str]:
            page = plan_readiness(self.root, plan["id"], review_on=LATER, candidates=True)
            return [item["id"] for item in page["items"] if "laterCitedEvent" in item["reviewFlags"]]

        self.assertEqual(candidates(), [task["id"]])
        self.decide(task, first, 60)
        self.decide(task, early, 70, reject=True)
        self.assertEqual(candidates(), [task["id"]])
        updated = self.decide(task, second, 100)
        self.assertEqual([r["value"] for r in updated["items"]], ["100", "60", "30"])
        self.assertEqual(candidates(), [])
        self.assertIsNone(self.call("plan_read", action="task_show", task_id=task["id"])["completed"])

    def test_manual_and_fact_guards_stay_strict_while_estimates_ignore_prose(self) -> None:
        task = self.task()
        stale = self.event(task, "Проверили два сценария.")
        self.service.set_readiness(task["id"], actor="manual", kind="estimate", reason="Сверка", value=20,
                                   revision=self.planning.task(task["id"])["revision"], date=DAY)
        self.decide(task, stale, 70, reject=True)
        for area, text in (
            ("ИТ", "Проверим сборку к пятнице."),
            ("Личное", "В прошлом письме написано, что испытания завершены."),
            ("Парфюмерия", "Приняли только первый из четырёх модулей."),
        ):
            t = self.task(area)
            saved = self.decide(t, self.event(t, text), 70)
            self.assertEqual(saved["readiness"]["value"], "70")
        fact_task = self.task()
        fact_ev = self.event(fact_task, "2026-04-15. Готовность 50%.")
        self.decide(fact_task, fact_ev, 50, kind="fact")
        self.decide(fact_task, self.event(fact_task, "Готово на 80%.", LATER), 80, reject=True)

    def test_sources_permutation_counter_and_work_event_id_on_fact_and_manual(self) -> None:
        for deleted in ("reports_work", "partial_result", "confirmed_not_started"):
            self.assertFalse(hasattr(evidence, deleted))
        task = self.task()
        ev = self.event(task, "Не проверили часть, завтра проверим остаток.")
        # Corroborate the event with a second original line so sources has 2 entries.
        self.serial += 1
        extra_quote = f"{DAY}. Дополнительная сверка."
        doc = self.call("inbox_manage", action="capture_text", text=extra_quote)
        batch = Batch(self.root)
        ev_id = next(step["eventId"] for _, jobs, _, _ in batch.receipts() for job in jobs.values()
                     for step in job["steps"].values() if step.get("eventId"))
        batch.apply({"path": doc["path"], "revision": doc["revision"], "actions": [{
            "kind": "context", "line": 1, "quote": extra_quote, "direction": task["direction"],
            "rule_revision": None, "expected_revision": self.call("plan_read", action="project_updates", id=task["project"])["revision"],
            "targets": [{"kind": "task", "id": task["id"]}],
            "same_as": {"source_id": ev["sources"][0]["id"], "event_id": ev_id},
        }]})
        row = self.call("plan_read", action="task_show", task_id=task["id"])
        corroborated = next(e for e in row["latest"] if e["id"] == ev["id"])
        self.assertEqual(len(corroborated["sources"]), 2)
        rev = self.planning.task(task["id"])["revision"]
        # Tampered sources list (duplicate / partial) is rejected.
        for bad_sources in ([corroborated["sources"][0]], [corroborated["sources"][0], corroborated["sources"][0]]):
            with self.assertRaises(storage.ConflictError):
                self.service.set_readiness(task["id"], value=55, date=DAY, kind="estimate", actor="ai",
                                           reason="Проверка", work_event_id=corroborated["id"],
                                           sources=bad_sources, revision=rev)
        # Reordered sources list is accepted and keeps stored order / linkedFacts marker intact.
        before_state = state_store.read_state(self.root, "task", task["id"])
        saved = self.service.set_readiness(task["id"], value=55, date=DAY, kind="estimate", actor="ai",
                                           reason="Проверка", work_event_id=corroborated["id"],
                                           sources=list(reversed(corroborated["sources"])), revision=rev)
        self.assertEqual(saved["readiness"]["workEventId"], corroborated["id"])
        after_state = state_store.read_state(self.root, "task", task["id"])
        self.assertEqual(after_state["linkedFacts"], before_state["linkedFacts"])
        self.assertEqual(after_state["ganttEntries"][corroborated["id"]]["sources"], before_state["ganttEntries"][corroborated["id"]]["sources"])
        # workEventId also works with actor="manual" and kind="fact".
        t2 = self.task()
        ev2 = self.event(t2, "2026-04-15. Выполнено 60%.")
        fact_saved = self.service.set_readiness(t2["id"], value=60, date=DAY, kind="fact", actor="manual",
                                                reason="Ручное подтверждение", work_event_id=ev2["id"],
                                                sources=ev2["sources"], revision=self.planning.task(t2["id"])["revision"])
        self.assertEqual((fact_saved["readiness"]["workEventId"], fact_saved["readiness"]["actor"]), (ev2["id"], "manual"))

    def test_same_value_requires_new_event_and_does_not_bypass_validation(self) -> None:
        task = self.task()
        a = self.event(task, "Проверили первый модуль.", DAY)
        b = self.event(task, "Проверили второй модуль.", DAY)
        saved = self.decide(task, a, 40)
        # Identical retry is idempotent.
        self.assertEqual(self.decide(task, a, 40), saved)
        # A new valid event on the same day with the SAME value=40 is recorded (not silently dropped).
        second = self.decide(task, b, 40, work_event_id=b["id"], sources=b["sources"])
        self.assertEqual(len(second["items"]), 2)
        self.assertEqual(second["readiness"]["workEventId"], b["id"])
        # A superseded event with the SAME value=40 MUST still be rejected (not silently accepted).
        self.decide(task, a, 40, work_event_id=a["id"], sources=a["sources"], reject=True)
        # Zero on a project card without allow_zero_without_data=True is rejected even with "К работе пока не приступали."
        other = self.task()
        other_ev = self.event(other, "К работе пока не приступали.")
        proj = self.call("plan_read", action="project_updates", id=other["project"])
        self.decide(other, other_ev, 0, source={"path": proj["path"], "line": proj["events"][0]["line"],
                                                "quote": other_ev["sources"][0]["quote"]}, reject=True)
        # While a task-linked Inbox work event with value=0 is accepted cleanly regardless of phrasing.
        self.assertEqual(self.decide(other, other_ev, 0)["readiness"]["value"], "0")

    def test_keep_partial_results_without_closing_the_work(self) -> None:
        task = self.task()
        for value, text in (
            (35, "Сверили три компонента, четвёртый ещё не проверили."),
            (50, "Выполнена часть проверки."),
            (100, "Испытания выполнены на 60%."),
        ):
            with self.subTest(text=text):
                saved = self.decide(task, self.event(task, text), value)
                self.assertEqual(saved["readiness"]["value"], str(value))
        self.assertIsNone(self.planning.task(task["id"])["completed"])

    def test_initial_zero_needs_explicit_policy_flag_and_the_tasks_own_project(self) -> None:
        for area, allow_flag, p_fields, permitted in (
            ("ИТ", True, ["event", "summary"], True),
            ("Дом", False, ["event", "summary"], False),
            ("Ароматы", None, None, False),
            ("Отдых", True, ["status"], False),
        ):
            with self.subTest(area=area):
                task = self.task(area)
                event = self.event(task, "Работа включена в план квартала.")
                project = self.call("plan_read", action="project_updates", id=task["project"])
                source = dict(path=project["path"], line=project["events"][0]["line"], quote=event["sources"][0]["quote"])
                if allow_flag is not None:
                    policy = Routing(self.root).save_rule(dict(
                        direction=task["direction"], instructions="Правило направления.",
                        project_fields=p_fields, allow_zero_without_data=allow_flag,
                    ))
                self.decide(task, event, 0, reject=True, source={**source, "quote": "Работа включена в план квартала."})
                result = self.decide(task, event, 0, reject=not permitted, source=source, reason="Без фактов о начале.")
                if permitted:
                    self.assertEqual(result["readiness"]["ruleRevision"], policy["revision"])
                    other = self.task()
                    self.decide(other, event, 0, reject=True, source=source)
                else:
                    self.assertIsNone(result["readiness"])
        with self.assertRaises(ValueError):
            Routing(self.root).save_rule(dict(direction=self.task()["direction"], instructions="Тест",
                                              allow_zero_without_data="yes"))

    def test_scale_does_not_override_a_result_when_the_percentage_is_still_empty(self) -> None:
        task = self.task()
        self.event(task, "Проверили первые два модуля.")
        event = self.event(task, "Работа включена в план квартала.", LATER)
        project = self.call("plan_read", action="project_updates", id=task["project"])
        entry = next(item for item in project["events"] if item["date"] == LATER)
        ref = dict(path=project["path"], line=entry["line"], quote=event["sources"][0]["quote"])
        Routing(self.root).save_rule(dict(direction=task["direction"],
                                          instructions="Без фактов о начале можно ставить 0%."))
        self.decide(task, event, 0, reject=True, source=ref)
