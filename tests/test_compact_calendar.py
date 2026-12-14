"""MCP compact reads must keep the original citation indices in dateEvidence."""

from __future__ import annotations

from second_brain.interfaces.mcp.mcp_compact import compact_project_updates
from second_brain.mcp_server import SecondBrainMCPServer

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class CompactCalendarTests(MCPServerFixture):
    def test_two_excerpts_from_one_line_retain_both_indices(self) -> None:
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        call = self._call_helper(server)
        day = "2026-12-31"
        header = "Встреча 01.01.27"
        evidence = dict(source=0, expression="Вчера", anchor_source=1, anchor="01.01.27")
        for title in ("ИТ-проекты", "Личная жизнь", "Парфюмерия"):
            direction = call("record_write", dict(action="create", type="direction", title=title))["id"]
            project = call("record_write", dict(action="create", type="project", title="Тест " + title,
                                                 direction=direction))["id"]
            task = call("task_manage", dict(action="create", project=project, title="Проверка " + title))["id"]
            fact = f"Вчера согласованы условия испытаний по направлению «{title}»."
            item = call("inbox_manage", dict(action="capture_text", title=title, text=header + " " + fact))
            rev = call("project_updates", dict(action="read", id=project))["revision"]
            event = dict(kind="project_event", direction=direction, project=project, rule_revision=None,
                         expected_revision=rev, line=1, quote=fact, sources=[dict(line=1, quote=header)],
                         date=day, date_basis=evidence, targets=[dict(kind="task", id=task)])
            args = dict(action="apply", path=item["path"], revision=item["revision"], actions=[event])
            receipt = call("inbox_manage", args)
            self.assertEqual(receipt["triage"], [])
            self.assertEqual(call("inbox_manage", args), receipt)
            for compact in (True, False):
                updates = call("project_updates", dict(action="read", id=project, compact=compact))
                detail = call("plan_read", dict(action="task_show", task_id=task, compact=compact))
                period = call("report_read", dict(action="period_events", direction=direction,
                                                  start=day, end=day, compact=compact))
                for reader, rows in (("project_updates", updates["events"]), ("task_show", detail["latest"]),
                                     ("period_events", period["groups"][0]["events"])):
                    with self.subTest(direction=title, reader=reader, compact=compact):
                        row, = rows
                        self.assertEqual(row["date"], day)
                        self.assertEqual(row["dateEvidence"], evidence)
                        primary, anchor = row["sources"]
                        self.assertEqual(primary["path"], anchor["path"])
                        self.assertEqual((primary["line"], anchor["line"]), (1, 1))
                        if compact:
                            self.assertNotIn("quote", primary)
                            self.assertNotIn("quote", anchor)
                        else:
                            self.assertEqual((primary["quote"], anchor["quote"]), (fact, header))

    def test_unindexed_citations_still_deduplicate(self) -> None:
        ref = dict(path="Notes/record.md", line=3)
        event = dict(field="event", sources=[dict(ref, quote="one"), dict(ref, quote="two")])
        self.assertEqual(compact_project_updates({"events": [event]})["events"][0]["sources"], [ref])
