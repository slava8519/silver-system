"""Calendar proof at the Inbox MCP boundary, through linked cards, replay and undo."""

from __future__ import annotations

from second_brain.core import storage
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Planning

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class InboxCalendarTests(MCPServerFixture):
    header = "Встреча 01.01.27"
    fact = "Вчера согласовали объём."
    basis = dict(expression="вчера", source=0, anchor="01.01.27", anchor_source=1, relation="before")
    day = "2026-12-31"

    def setUp(self):
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.directions = [storage.read_record(storage.create(self.root, "direction", name))["id"]
                           for name in ("ИТ-проекты", "Личная жизнь", "Парфюмерия")]
        self.direction = self.directions[0]
        self.task = Planning(self.root).create_task("Сверить", direction=self.direction)["id"]
        self.target = dict(id=self.task, kind="task", summary="Согласовали объём.")
        self.n = 0

    def card(self, compact=False):
        return self.call("project_updates", dict(action="read", id=self.direction, compact=compact))

    def view(self):
        return self.call("plan_read", dict(action="task_show", id=self.task, compact=False))

    def incoming(self, heading=None, fact=None, *, header_options=None, chunk=False, **fields):
        self.n += 1
        heading, fact = heading or self.header, fact or self.fact
        item = self.call("inbox_manage", dict(action="capture_text", title=f"Материал {self.n}",
                                              text=f"{heading}\n{fact}\nМатериал {self.n}"))
        action = dict(kind="direction_event", line=2, **fields)
        if chunk:
            win = self.call("inbox_read", dict(action="prepare_chunk", path=item["path"]))
            action.update(target=self.direction, anchor=fact)
            return self.call("inbox_manage", dict(action="apply_chunk", chunk_id=win["chunkId"],
                                                  default_context=True, actions=[action]))
        action.update(quote=fact, direction=self.direction, rule_revision=None, expected_revision=self.card()["revision"])
        plan = dict(action="apply", path=item["path"], revision=item["revision"], actions=[
            dict(kind="context", line=1, quote=heading, **(header_options or {})), action,
            dict(kind="context", line=3, quote=f"Материал {self.n}"),
        ])
        result = self.call("inbox_manage", plan)
        self.assertEqual(self.call("inbox_manage", plan), result)
        return result

    def preview(self, *actions):
        return self.call("inbox_read", dict(action="history_preview", actions=list(actions)))

    def test_calendar_evidence_for_three_directions_and_both_intake_modes(self):
        for i, (heading, fact, day, basis) in enumerate((
            (self.header, self.fact, self.day, self.basis),
            ("Встреча 01.01.27", "В пятницу приняли решение.", "2026-12-25",
             dict(self.basis, expression="в пятницу")),
            ("Встреча 31.12.26", "Выбран образец.", self.day, dict(expression="31.12.26", source=1)),
        )):
            self.direction = self.directions[i]
            options = {"date_basis": basis} if basis else {}
            result = self.incoming(heading, fact, chunk=i == 1, date=day, sources=[dict(line=1, quote=heading)], **options)
            self.assertEqual(result["applied"][0]["dateBasis"], "derived")
            expected = basis
            for compact in (True, False):
                event, = self.card(compact)["events"]
                self.assertEqual((event["date"], event["dateEvidence"]), (day, expected))
        # A 4-digit year date in an additional source works without explicit date_basis.
        four_digit = self.incoming("Встреча 31.12.2026", "Подтверждён выпуск.", date=self.day,
                                   sources=[dict(line=1, quote="Встреча 31.12.2026")])
        self.assertEqual(four_digit["applied"][0]["dateBasis"], "additional")
        rows = self.call("report_read", dict(action="period_events", start="2026-12-25", end=self.day))
        self.assertEqual(sum("dateEvidence" in r for g in rows["groups"] for r in g["events"]), 3)

    def test_bad_source_indices_wrong_date_and_clipped_fragments_are_not_dates(self):
        # Natural-language negation "Не" is no longer blocked when literal date_basis is given,
        # while software-version prefixes ("Версия ...") remain excluded.
        negated = self.incoming("Не 31.12.26", self.fact, date=self.day,
                                sources=[dict(line=1, quote="31.12.26")],
                                date_basis=dict(expression="31.12.26", source=1))
        self.assertEqual(len(negated["applied"]), 1)
        for heading, fact, basis, day in (
            (self.header, self.fact, dict(self.basis, source=False), self.day),
            (self.header, self.fact, dict(self.basis, anchor_source=3), self.day),
            (self.header, self.fact, dict(self.basis, anchor="31.12.26"), self.day),
            (self.header, self.fact, self.basis, "2026-12-30"),
            (self.header, self.fact, dict(self.basis, extra="нет"), self.day),
            (self.header, self.fact, dict(expression="вчера", source=0), self.day),
            ("Версия 31.12.26", self.fact, dict(expression="31.12.26", source=1), self.day),
            ("31.12.2600", self.fact, dict(expression="31.12.26", source=1), self.day),
            ("31.12.26 и 30.12.26", self.fact, None, self.day),
            ("31.12", self.fact, dict(expression="31.12", source=1), self.day),
            (self.header, "Позавчера проверили", self.basis, self.day),
        ):
            quote = "31.12.26" if heading.startswith(("Версия", "31.12.2600")) else heading
            result = self.incoming(heading, fact, date=day, sources=[dict(line=1, quote=quote)], date_basis=basis)
            self.assertFalse(result["applied"], (heading, result))
            self.assertTrue(result["triage"][0]["retryable"])
        self.assertEqual(self.card()["total"], 1)

    def test_recover_date_in_place_on_already_linked_task_and_undo(self):
        original = self.incoming(targets=[dict(kind="task", id=self.task)])
        card, view = self.card(), self.view()
        event, = card["events"]
        task, = view["latest"]
        self.assertIsNone(task["date"])
        fix = dict(kind="date", card_id=self.direction, entry_id=event["entryId"], date=self.day,
                   date_basis=self.basis, sources=[dict(line=1, quote=self.header)], reason="Накануне встречи.")
        link = dict(kind="fact", event_id=original["applied"][0]["eventId"], source_id=original["source"]["id"],
                    targets=[self.target], reason="Изменение работы.")
        self.assertFalse(self.preview(dict(fix, date="2026-12-29"), link)["applicable"])
        self.assertEqual(self.view(), view)
        pre = self.preview(fix, link)
        self.assertTrue(pre["applicable"], pre)
        payload = dict(action="history_apply", revision=pre["revision"], actions=[fix, link], request_id="calendar")
        self.call("inbox_manage", dict(payload, revision="stale"), expect_error=True)
        self.assertEqual(self.card(), card)
        saved = self.call("inbox_manage", payload)
        self.assertEqual(saved, self.call("inbox_manage", payload))
        self.assertEqual(saved, self.call("inbox_read", dict(action="history_receipt", request_id="calendar")))
        self.assertFalse(self.preview(fix, link)["changed"])
        self.assertFalse(self.preview(dict(fix, date_basis=dict(self.basis, relation="on")))["applicable"])
        current, = self.card()["events"]
        self.assertEqual(current["entryId"], event["entryId"])
        row, = self.view()["latest"]
        self.assertEqual((row["id"], row["date"], row["dateEvidence"]), (task["id"], self.day, self.basis))
        self.assertEqual(self.view()["brief"]["text"], self.target["summary"])
        self.call("inbox_manage", dict(action="history_undo", request_id="calendar", revision=saved["revision"]))
        self.assertEqual(self.card(), card)
        self.assertEqual(self.view(), view)

    def test_report_without_year_needs_previously_shared_witness_from_dated_material(self):
        proof = self.incoming(fact="Накануне утвердили объём.")
        source = proof["source"]["id"]
        witness = dict(source_id=source, line=2, quote="Накануне утвердили объём.")
        anchor = dict(source_id=source, line=1, quote="01.01.27")
        heading = dict(line=1, quote="Отчёт 31.12")
        basis = dict(expression="31.12", source=1, anchor="01.01.27", anchor_source=3, relation="before")
        for idx, (direction, refs, selected) in enumerate((
            (0, [heading, anchor], dict(basis, anchor_source=2)),
            (0, [heading, witness, dict(anchor, quote=self.header)], basis),
            (0, [heading, witness, anchor], dict(basis, source=0, expression="Вчера")),
            (0, [heading, witness, anchor], dict(basis, anchor_source=2)),
            (1, [heading, witness, anchor], basis),
        )):
            self.direction = self.directions[direction]
            result = self.incoming(heading["quote"], date=self.day, date_basis=selected, sources=refs)
            self.assertFalse(result["applied"], idx)
        self.direction = self.directions[0]
        result = self.incoming(heading["quote"], date=self.day, date_basis=basis, sources=[heading, witness, anchor],
                               targets=[self.target])
        self.assertEqual(result["triage"], [])
        row, = self.view()["latest"]
        self.assertEqual((row["date"], row["dateEvidence"]), (self.day, basis))
        self.assertEqual([s["line"] for s in row["sources"]], [2, 1, 2, 1])

    def test_hidden_header_never_unlocks_another_document(self):
        for opt in (dict(personal=True), dict(skip=True)):
            proof = self.incoming(header_options=opt)
            source = proof["source"]["id"]
            refs = [dict(line=1, quote="31.12"), dict(line=2, quote=self.fact, source_id=source),
                    dict(line=1, quote="01.01.27", source_id=source)]
            result = self.incoming("Отчёт 31.12", sources=refs, date=self.day,
                                   date_basis=dict(self.basis, expression="31.12", source=1, anchor_source=3))
            self.assertEqual(result["applied"], [])
            self.assertNotIn(self.header, str(result["triage"]))
