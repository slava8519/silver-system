"""Independent occurrence and message dates from original citations, via MCP."""

from __future__ import annotations

from second_brain.mcp_server import SecondBrainMCPServer

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class ReportedOnTests(MCPServerFixture):
    header = "Сообщение 01.01.27"
    fact = "Вчера согласовали объём."
    event_day = "2026-12-31"
    message_day = "2027-01-01"
    event_proof = dict(expression="вчера", source=0, anchor="01.01.27", anchor_source=1, relation="before")
    message_proof = dict(expression="01.01.27", source=1)

    def setUp(self):
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.directions = [self.call("record_write", dict(action="create", type="direction", title=t))["id"]
                           for t in ("ИТ-проекты", "Личная жизнь", "Парфюмерия")]
        self.direction = self.directions[0]
        self.task = self.call("task_manage", dict(action="create", direction=self.direction, title="Проверка"))["id"]
        self.target = dict(kind="task", id=self.task)
        self.i = 0

    def card(self, card=None, compact=False):
        return self.call("project_updates", dict(action="read", id=card or self.direction, compact=compact))

    def view(self, compact=False):
        return self.call("plan_read", dict(action="task_show", id=self.task, compact=compact))

    def incoming(self, *, heading=None, fact=None, chunk=False, project=None, **options):
        self.i += 1
        heading, fact = heading or self.header, fact or self.fact
        last = f"Материал {self.i}"
        item = self.call("inbox_manage", dict(action="capture_text", title=last, text=f"{heading}\n{fact}\n{last}"))
        action = dict(kind="project_event" if project else "direction_event", line=2,
                      sources=[dict(line=1, quote=heading)])
        action.update(options)
        if chunk:
            win = self.call("inbox_read", dict(action="prepare_chunk", path=item["path"]))
            action.update(target=project or self.direction, anchor=fact)
            return self.call("inbox_manage", dict(action="apply_chunk", chunk_id=win["chunkId"],
                                                  default_context=True, actions=[action]))
        action.update(quote=fact, direction=self.direction, rule_revision=None,
                      expected_revision=self.card(project)["revision"])
        if project:
            action["project"] = project
        payload = dict(action="apply", path=item["path"], revision=item["revision"], actions=[
            dict(kind="context", line=1, quote=heading), action, dict(kind="context", line=3, quote=last)])
        result = self.call("inbox_manage", payload)
        self.assertEqual(self.call("inbox_manage", payload), result)
        return result

    def assert_message(self, event, proof=None):
        self.assertEqual(event["reportedOn"], self.message_day)
        self.assertEqual(event["reportedEvidence"], proof or self.message_proof)

    def test_explicit_and_inferred_message_dates_in_both_modes_and_promoted_project(self):
        for i, direction in enumerate(self.directions):
            self.direction = direction
            heading = self.header if i != 2 else "Сообщение 01.01.2027"
            proof = self.message_proof if i != 2 else dict(expression="01.01.2027", source=1)
            options = dict(reported_basis=self.message_proof) if i != 2 else {}
            date_proof = self.event_proof if i != 2 else dict(expression="вчера", source=0, anchor="01.01.2027", anchor_source=1, relation="before")
            receipt = self.incoming(heading=heading, chunk=i == 1, date=self.event_day, date_basis=date_proof,
                                    reported_on=self.message_day, **options)
            if i != 1:
                self.assert_message(receipt["applied"][0], proof)
            for compact in (True, False):
                event, = self.card(compact=compact)["events"]
                self.assert_message(event, proof)
                self.assertEqual((event["date"], event["dateEvidence"]), (self.event_day, date_proof))
        result = self.call("record_lifecycle", dict(action="promote_to_project", id=self.direction,
                           title="Новый проект", summary=self.fact, revision=self.card()["revision"],
                           entry_ids=[event["entryId"]], dry_run=False))
        promoted, = self.card(result["project"]["id"])["events"]
        self.assert_message(promoted, proof)
        self.assertEqual(promoted["date"], self.event_day)

    def test_message_only_is_not_a_date_for_the_event_or_its_summary(self):
        result = self.incoming(reported_on=self.message_day, reported_basis=self.message_proof,
                               summary="Объём согласован.",
                               targets=[dict(self.target, summary="Проверяем объём.")])
        self.assertEqual(result["applied"][0]["dateReason"], "no_confirmed_date")
        for compact in (True, False):
            for card, field in ((self.card(compact=compact), "events"), (self.view(compact), "latest")):
                event, = card[field]
                self.assert_message(event)
                self.assertIsNone(event.get("date"))
                self.assertIsNone(card["brief"].get("date"))
                self.assertNotIn("reportedOn", card["brief"])
        args = dict(action="period_events", start=self.message_day, end=self.message_day)
        self.assertEqual(self.call("report_read", args)["total"], 0)
        reports = self.call("report_read", dict(args, date_field="reported"))
        self.assertEqual(reports["total"], 1)
        self.assert_message(reports["groups"][0]["events"][0])

    def test_unrelated_or_partial_evidence_cannot_be_a_message_day(self):
        receipt = self.incoming()
        for opts in (dict(reported_basis=self.message_proof),
                     dict(reported_on=self.event_day, reported_basis=self.event_proof),
                     dict(reported_on=self.message_day, reported_basis=dict(self.message_proof, source=0)),
                     dict(reported_on="2027-01-02"),
                     dict(reported_on=self.message_day, heading="Сообщение 01.01"),
                     dict(reported_on=self.message_day, sources=[
                         dict(line=1, quote=self.header, source_id=receipt["source"]["id"])])):
            rejected = self.incoming(**opts)
            self.assertFalse(rejected["applied"], opts)
            self.assertTrue(rejected["triage"])
        self.assertEqual(self.card()["total"], 1)

    def test_add_message_day_to_already_linked_event_without_duplicate_then_undo(self):
        receipt = self.incoming(date=self.event_day, date_basis=self.event_proof, targets=[self.target])
        card, view = self.card(), self.view()
        event, = card["events"]
        task, = view["latest"]
        fix = dict(kind="date", card_id=self.direction, entry_id=event["entryId"], reported_on=self.message_day,
                   reported_basis=self.message_proof, reason="В заголовке день сообщения.")
        link = dict(kind="fact", event_id=receipt["applied"][0]["eventId"], source_id=receipt["source"]["id"],
                    targets=[self.target], reason="Дополняем связанную запись.")
        args = dict(action="history_preview", actions=[fix, link])
        preview = self.call("inbox_read", args)
        self.assertTrue(preview["applicable"], preview)
        payload = dict(action="history_apply", revision=preview["revision"], actions=[fix, link], request_id="msg")
        saved = self.call("inbox_manage", payload)
        self.assertEqual(saved, self.call("inbox_manage", payload))
        self.assertFalse(self.call("inbox_read", args)["changed"])
        updated, = self.card()["events"]
        linked, = self.view()["latest"]
        self.assertEqual((updated["entryId"], linked["id"]), (event["entryId"], task["id"]))
        for row in (updated, linked):
            self.assert_message(row)
            self.assertEqual((row["date"], row["dateEvidence"]), (self.event_day, self.event_proof))
        self.call("inbox_manage", dict(action="history_undo", request_id="msg", revision=saved["revision"]))
        self.assertEqual(self.card(), card)
        self.assertEqual(self.view(), view)

    def test_project_and_related_key_result_keep_the_message_when_the_event_day_is_restored(self):
        project = self.call("record_write", dict(action="create", type="project", title="Выпуск",
                                                 direction=self.direction))["id"]
        kr = self.call("okr_manage", dict(action="create_kr", direction=self.directions[2], title="Проверен тираж",
                                          objective="Образцы"))
        self.call("okr_manage", dict(action="context_project", id=kr["id"], project_id=project, present=True,
                                     revision=kr["revision"]))
        target = dict(kind="key_result", id=kr["id"], summary="Материалы согласованы. • Сделано: согласовали объём.")
        receipt = self.incoming(project=project, reported_on=self.message_day,
                                reported_basis=self.message_proof, targets=[target])
        self.assertEqual(receipt["sync"]["needsReview"], 0, receipt)
        args = dict(action="task_show", kind="key_result", id=kr["id"], compact=False)
        old, = self.call("plan_read", args)["latest"]
        self.assert_message(old)
        self.assertIsNone(old["date"])
        event, = self.card(project)["events"]
        fix = dict(kind="date", card_id=project, entry_id=event["entryId"], date=self.event_day,
                   date_basis=self.event_proof, reason="Согласовали накануне.")
        link = dict(kind="fact", event_id=receipt["applied"][0]["eventId"], source_id=receipt["source"]["id"],
                    targets=[target], reason="Дополняем связанную запись.")
        preview = self.call("inbox_read", dict(action="history_preview", actions=[fix, link]))
        self.assertTrue(preview["applicable"], preview)
        self.call("inbox_manage", dict(action="history_apply", revision=preview["revision"],
                                       actions=[fix, link], request_id="msg-kr"))
        current, = self.call("plan_read", args)["latest"]
        self.assertEqual(current["id"], old["id"])
        for row in (current, self.card(project)["events"][0]):
            self.assert_message(row)
            self.assertEqual((row["date"], row["dateEvidence"]), (self.event_day, self.event_proof))

    def test_evidence_keeps_its_source_when_linked_card_has_another_source_first(self):
        self.incoming(fact="Подтверждена проверка.", heading="Встреча 02.01.27")
        other = self.card()["events"][0]["sources"][0]
        receipt = self.incoming(reported_on=self.message_day, reported_basis=self.message_proof)
        primary = next(e["sources"][0] for e in self.card()["events"] if e.get("reportedOn"))
        refs = [{k: ref[k] for k in ("path", "line", "quote")} for ref in (other, primary)]
        self.call("task_manage", dict(action="gantt_edit", id=self.task, field="latest", text=self.fact,
                                      sources=refs, revision=self.view()["revision"]))
        previous, = self.view()["latest"]
        self.assertNotIn("reportedOn", previous)
        link = dict(kind="fact", event_id=receipt["applied"][0]["eventId"], source_id=receipt["source"]["id"],
                    targets=[self.target], reason="Сверяем сообщение при нескольких источниках.")
        args = dict(action="history_preview", actions=[link])
        preview = self.call("inbox_read", args)
        self.assertTrue(preview["applicable"], preview)
        self.call("inbox_manage", dict(action="history_apply", revision=preview["revision"],
                                       actions=[link], request_id="msg-remap"))
        row, = self.view()["latest"]
        self.assertEqual(row["id"], previous["id"])
        self.assert_message(row, dict(self.message_proof, source=2))
        self.assertEqual([s["id"] for s in row["sources"]], [other["id"], primary["id"], primary["id"]])
        self.assertFalse(self.call("inbox_read", args)["changed"])

    def test_summary_order_follows_the_event_not_the_later_message(self):
        for heading, fact, day, sent in (
            ("Письмо 2027-01-05", "2027-01-01. Начали.", "2027-01-01", "2027-01-05"),
            ("Письмо 2027-01-04", "2027-01-02. Завершили.", "2027-01-02", "2027-01-04"),
        ):
            receipt = self.incoming(heading=heading, fact=fact, date=day, reported_on=sent, summary=fact,
                                    targets=[dict(self.target, summary=fact)])
            self.assertEqual(receipt["sync"]["needsReview"], 0, receipt)
        for card in (self.card(), self.view()):
            self.assertEqual(card["brief"]["text"], fact)
            self.assertNotIn("reportedOn", card["brief"])

    def test_confirmation_does_not_replace_the_initial_message(self):
        first = self.incoming(reported_on=self.message_day, reported_basis=self.message_proof, targets=[self.target])
        second = "02.01.27. Подтверждаю."
        item = self.call("inbox_manage", dict(action="capture_text", title="Подтверждение", text=second))
        confirm = dict(kind="context", line=1, quote=second, direction=self.direction,
                       rule_revision=None, expected_revision=self.card()["revision"], targets=[self.target],
                       same_as=dict(source_id=first["source"]["id"], event_id=first["applied"][0]["eventId"]))
        args = dict(action="apply", path=item["path"], revision=item["revision"])
        error = self.call("inbox_manage", dict(args, actions=[dict(confirm, reported_on="2027-01-02")]),
                          expect_error=True)
        self.assertIn("same_as", error)
        result = self.call("inbox_manage", dict(args, actions=[confirm]))
        self.assertEqual(result["sync"]["needsReview"], 0, result)
        for row in (self.card()["events"][0], self.view()["latest"][0]):
            self.assert_message(row)
            self.assertEqual(len(row["sources"]), 3)

    def test_desk_reports_keep_their_own_date_in_receipt_and_promotion(self):
        result = self.incoming(kind="direction_desk", reported_on=self.message_day, reported_basis=self.message_proof)
        rows = self.call("inbox_read", dict(action="history_sources", source_id=result["source"]["id"]))
        saved, = [r for r in rows["items"] if r["kind"] == "direction_desk"]
        self.assert_message(saved)
        self.assertEqual(saved["initialReportedOn"], self.message_day)
        self.assertIsNone(saved["initialDate"])
        item, = self.card()["desk"]
        self.assert_message(item)
        child = self.call("record_lifecycle", dict(action="promote_to_project", id=self.direction,
                          title="Новый проект", summary=self.fact, revision=self.card()["revision"],
                          entry_ids=[item["entryId"]], dry_run=False))
        moved, = self.card(child["project"]["id"])["desk"]
        self.assert_message(moved)
        self.assertIsNone(moved["date"])

    def test_new_citation_does_not_replace_a_confirmed_message_day(self):
        self.incoming(reported_on=self.message_day, reported_basis=self.message_proof, fact="Утвердили план 02.01.27.")
        event, = self.card()["events"]
        change = dict(kind="date", card_id=self.direction, entry_id=event["entryId"], reported_on="2027-01-02",
                      reason="Проверка конфликта.")
        preview = self.call("inbox_read", dict(action="history_preview", actions=[change]))
        self.assertFalse(preview["applicable"])
        self.assertEqual(self.card()["events"], [event])

    def test_task_edit_keeps_both_proofs_when_sources_are_reordered(self):
        self.incoming(date=self.event_day, date_basis=self.event_proof, reported_on=self.message_day,
                      reported_basis=self.message_proof, targets=[self.target])
        task = self.view()
        event, = task["latest"]
        refs = [{k: ref[k] for k in ("path", "line", "quote")} for ref in event["sources"]]
        args = dict(action="gantt_edit", id=self.task, field="latest", text=self.fact, sources=refs,
                    date=self.event_day, revision=task["revision"])
        self.call("task_manage", args)
        self.assertEqual(self.view()["latest"], [event])
        self.call("task_manage", dict(args, entry_id=event["id"], text="Объём согласован.",
                                     sources=refs[::-1], revision=self.view()["revision"]))
        updated, = self.view()["latest"]
        self.assertEqual(updated["id"], event["id"])
        self.assert_message(updated, dict(self.message_proof, source=0))
        self.assertEqual(updated["date"], self.event_day)
        self.assertEqual(updated["dateEvidence"], dict(self.event_proof, source=1, anchor_source=0))
