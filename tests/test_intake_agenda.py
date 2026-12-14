"""Deterministic MCP data-path acceptance. The draft is scripted, no model is evaluated."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core.api import initialize
from second_brain.mcp_server import SecondBrainMCPServer


CASES = (
    ("ИТ", "Переключение сервиса", "Согласовать окно", "Окно подтверждено", "Стенд готов."),
    ("Дом", "Переезд", "Выбрать перевозчика", "Договор подписан", "Получены две сметы."),
    ("Парфюмерия", "Пробная партия", "Провести слепой тест", "Аромат принят", "Образцы разлиты."),
)


class IntakeAgendaTests(unittest.TestCase):
    def call(self, tool, action=None, **args):
        if action:
            args["action"] = action
        result = self.client.call_tool(tool, args)
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]

    def seed(self, area, project, pending, goal, fact):
        direction = self.call("record_write", "create", type="direction", title=area)["id"]
        task = self.call("task_manage", "create", direction=direction, title=pending)
        kr = self.call("okr_manage", "create_kr", direction=direction, title=goal, objective=project,
                       task_ids=[task["id"]])
        decision = f"2026-04-08. {pending}. Ожидаемый результат — {goal}."
        note = self.call("record_write", "create", type="note", direction=direction, title=area, body=decision)
        lines = self.call("read_lines", path=note["path"], start=1, end=20)["text"].splitlines()
        number = next(int(row.partition(":")[0]) for row in lines if decision in row)
        template = self.call("report_manage", "templates", title=f"Встречи • {area}", audience="Команда",
                             guidance="Сохранить открытые вопросы.", body="## Обсудить")
        old = self.call("report_manage", "save", title=f"Повестка • {area} • 8 апреля",
                        template_id=template["id"], template_version=template["version"],
                        body=f"## Обсудить\n{pending}", sources=[dict(path=note["path"], line=number, quote=decision)])
        old = self.call("report_read", "show", id=old["id"])
        incoming = self.call("inbox_manage", "capture_text", title=project, text="Синк 15.04\n" + fact)
        state = self.call("project_updates", "read", id=direction)
        receipt = self.call("inbox_manage", "apply", path=incoming["path"], revision=incoming["revision"], actions=[
            dict(kind="context", line=1, quote="Синк 15.04"),
            dict(kind="direction_event", line=2, quote=fact, direction=direction, rule_revision=None,
                 expected_revision=state["revision"], targets=[dict(kind="task", id=task["id"], summary=fact),
                 dict(kind="key_result", id=kr["id"], summary=f"Подготовка • Сделано: {fact}")]),
        ])
        self.assertEqual(receipt["triage"], [])
        self.assertEqual(receipt["applied"][0]["dateReason"], "no_confirmed_date")
        state = self.call("project_updates", "read", id=direction)
        promote = dict(id=direction, title=project, summary=fact, revision=state["revision"],
                       entry_ids=[state["events"][0]["entryId"]])
        self.assertTrue(self.call("record_lifecycle", "promote_to_project", **promote, dry_run=True)["dryRun"])
        result = self.call("record_lifecycle", "promote_to_project", **promote, dry_run=False)
        self.assertEqual(result["migratedEventCount"], 1)
        return old, receipt["source"]["path"]

    def draft(self, area, direction):
        # The new client starts with a direction, no project, report or source IDs.
        window = self.call("report_read", "period_events", direction=direction, include_directions=False,
                           start="2026-04-09", end="2026-04-15")
        self.assertEqual((window["total"], window["groups"]), (0, []))
        self.assertEqual(window["coverage"]["undatedEvents"], 1)
        missing, = window["undated"]["items"]
        project, = self.call("record_get", type="project", direction=direction)["items"]
        card = self.call("project_updates", "read", id=project["id"], compact=False)
        event, = card["events"]
        self.assertEqual((missing["recordId"], missing["entryId"]), (project["id"], event["entryId"]))
        self.assertIsNone(event["date"])
        self.assertEqual((card["brief"]["author"], card["brief"]["manual"], card["brief"]["protected"]),
                         ("ai", False, True))
        original = self.call("project_updates", "read", id=direction)["events"]
        self.assertEqual({row["author"] for row in original}, {"ai", "system"})
        origin = next(row for row in original if row["author"] == "ai")
        self.assertEqual(event["provenance"]["copiedFrom"]["entryId"], origin["entryId"])

        listed, = self.call("report_read", "list", match=f"Повестка • {area}", status="final")["items"]
        old = self.call("report_read", "show", id=listed["id"])
        previous = self.call("report_read", "source", id=old["id"], index=0)
        task, = self.call("plan_read", "task_list", direction=direction)["items"]
        self.assertIn(task["title"], old["body"])
        self.assertIsNone(task["completed"])
        detail = self.call("plan_read", "task_show", task_id=task["id"])
        self.assertEqual(detail["brief"]["text"], event["text"])
        self.assertEqual(detail["latestTotal"], 1)
        kr, = self.call("okr_read", "list", direction=direction)["items"]
        self.assertIsNone(kr["planId"])
        self.assertIsNone(kr["measurement"])
        linked, = self.call("okr_read", "show", id=kr["id"])["tasks"]
        self.assertEqual(linked["id"], task["id"])
        view = dict(kind="key_result", id=kr["id"])
        self.assertIn(event["text"], self.call("plan_read", "task_show", **view)["brief"]["text"])
        self.assertEqual(self.call("plan_read", "task_show", **view, work_events=True)["total"], 1)

        refs = [{key: item[key] for key in ("path", "line", "quote")} for item in (previous, event["sources"][0])]
        self.assertTrue(self.call("vault_inspect", "verify_citations", citations=refs)["allVerified"])
        body = (f"## Обсудить\n{task['title']}. Ожидаемый результат — {kr['title']}.\n"
                f"{event['text']} Дата события не подтверждена.")
        draft = self.call("report_manage", "save", title=f"Повестка • {area} • 16 апреля", draft=True,
                          template_id=old["templateId"], template_version=old["templateVersion"], body=body, sources=refs)
        self.assertEqual(draft["editorialStatus"], "draft")
        for index, expected in enumerate(refs):
            actual = self.call("report_read", "source", id=draft["id"], index=index)
            self.assertTrue(actual["available"])
            self.assertEqual({key: actual[key] for key in expected}, expected)
        return draft, self.call("report_read", "show", id=old["id"])

    def test_from_inbox_to_a_separate_draft_in_a_fresh_mcp_session(self):
        with TemporaryDirectory() as tmp:
            root = initialize(Path(tmp) / "Vault", language="ru")
            with closing(SecondBrainMCPServer(root)) as self.client:
                baseline = {case[0]: self.seed(*case) for case in CASES}
            with closing(SecondBrainMCPServer(root)) as self.client:
                areas = {row["title"]: row["id"] for row in self.call("record_get", type="direction")["items"]}
                for area, _, pending, goal, fact in reversed(CASES):
                    with self.subTest(direction=area):
                        draft, previous = self.draft(area, areas[area])
                        expected, original = baseline[area]
                        self.assertEqual(previous, expected)
                        self.assertNotEqual(draft["id"], previous["id"])
                        self.assertEqual((draft["sources"][1]["path"], draft["sources"][1]["line"]), (original, 2))
                        for text in (pending, goal, fact):
                            self.assertEqual(draft["body"].count(text), 1)
