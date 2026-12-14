"""One reviewed group spanning several directions and both report calendars."""

from __future__ import annotations

from second_brain.mcp_server import SecondBrainMCPServer

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class MessagePeriodsTest(MCPServerFixture):
    day = "2027-01-02"
    occurrence = "2026-12-29"
    heading = "Протокол 02.01.2027"
    release = "29.12.2026 закрыли релиз."
    check = "Тесты прошли."
    visit = "Заехали к родителям."
    sample = "Согласовали образец."

    def setUp(self):
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.it, self.home, self.perfume = [
            self.call("record_write", dict(action="create", type="direction", title=t))["id"]
            for t in ("ИТ-проекты", "Личная жизнь", "Парфюмерия")
        ]

    def card(self, card):
        return self.call("project_updates", dict(action="read", id=card, compact=False))

    def prepare(self):
        both = f"{self.release} {self.check}"
        raw = f"{self.heading}\n{both} {self.visit} {self.sample}"
        item = self.call("inbox_manage", dict(action="capture_text", title="Протокол", text=raw))
        header = dict(line=1, quote=self.heading)
        event = dict(kind="direction_event", direction=self.it, line=2, quote=both,
                     expected_revision=self.card(self.it)["revision"], rule_revision=None)
        receipt = self.call("inbox_manage", dict(action="apply", path=item["path"], revision=item["revision"],
                                                actions=[dict(header, kind="context"), event]))
        parent, = self.card(self.it)["events"]
        origin = dict(card_id=self.it, entry_id=parent["entryId"])
        actions = [
            dict(origin, kind="date", reported_on=self.day, sources=[header], reason="Дата протокола."),
            dict(origin, kind="split", parts=[
                dict(fact_key="release", quote=self.release, text="Релиз закрыт.", date=self.occurrence),
                dict(fact_key="tests", quote=self.check, text="Тесты успешны."),
            ], reason="У тестов нет подтверждённого дня."),
        ]
        for direction, quote in ((self.home, self.visit), (self.perfume, self.sample)):
            actions.append(dict(kind="fragment", direction=direction, source_id=receipt["source"]["id"],
                                line=2, quote=quote, reported_on=self.day, sources=[header],
                                targets=[dict(kind="direction", id=direction)], reason="Независимый факт."))
        return parent["entryId"], actions

    def period(self, day, **args):
        return self.call("report_read", dict(action="period_events", start=day, end=day, **args))

    def test_batch_split_and_mixed_line_report_pages_replay_and_compensation(self):
        parent, actions = self.prepare()
        before = [self.card(i) for i in (self.it, self.home, self.perfume)]
        pre = self.call("inbox_read", dict(action="history_preview", actions=actions))
        self.assertTrue(pre["applicable"], pre)
        request = dict(action="history_apply", request_id="joint", revision=pre["revision"], actions=actions)
        saved = self.call("inbox_manage", request)
        self.assertEqual(self.call("inbox_manage", request), saved)
        replay = self.call("inbox_read", dict(action="history_preview", actions=actions))
        self.assertTrue(replay["applicable"], replay)
        self.assertFalse(replay["changed"])
        self.assertEqual(self.period(self.day)["total"], 0)
        occurred = self.period(self.occurrence)
        self.assertEqual(occurred["total"], 1)
        self.assertEqual(occurred["coverage"]["undatedEvents"], 3)
        self.assertEqual(self.period(self.occurrence, date_field="reported")["total"], 0)
        for compact in (True, False):
            ids = set()
            dates = []
            for offset in (0, 2):
                result = self.period(self.day, date_field="reported", compact=compact, limit=2, offset=offset)
                self.assertEqual(result["coverage"]["dateBasis"], "reported")
                self.assertEqual(result["coverage"]["undatedEvents"], 0)
                self.assertEqual(result["total"], 4)
                for group in result["groups"]:
                    for row in group["events"]:
                        ids.add(row["entryId"])
                        dates.append(row["date"])
                        self.assertEqual(row["reportedOn"], self.day)
                        self.assertIn("reportedEvidence", row)
            self.assertNotIn(parent, ids)
            self.assertEqual(len(ids), 4)
            self.assertCountEqual(dates, [None, None, None, self.occurrence])
        self.call("inbox_manage", dict(action="history_undo", request_id="joint", revision=saved["revision"]))
        self.assertEqual([self.card(i) for i in (self.it, self.home, self.perfume)], before)
        self.assertEqual(self.period(self.day, date_field="reported")["total"], 0)
