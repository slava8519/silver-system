"""Re-review mixed Inbox lines through the same MCP preview, apply and undo as other history changes."""

from __future__ import annotations

from second_brain.core import storage
from second_brain.inbox.api import Routing
from second_brain.mcp_server import SecondBrainMCPServer

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class ReviewedFragmentTests(MCPServerFixture):
    header = "Итоги 08 декабря 2026"
    day = "2026-12-08"
    it_quote = "Выкатили обновление."
    perfume_quote = "Отложили поставку масел."
    home_quote = "Проверили дом."
    reason = "Отдельный пункт сверили с протоколом."

    def setUp(self):
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.it, self.home, self.perfume = [storage.read_record(storage.create(self.root, "direction", name))["id"]
                                           for name in ("ИТ-проекты", "Личная жизнь", "Парфюмерия")]
        self.n = 0

    def card(self, direction):
        return self.call("project_updates", dict(action="read", id=direction, compact=False))

    def capture(self, direction, quote, mixed=True, *, extra=(), rule=None, options=None):
        self.n += 1
        line = f"{quote} {self.perfume_quote} {self.home_quote}" if mixed else quote
        heading = self.header if mixed else "Повестка"
        item = self.call("inbox_manage", dict(action="capture_text", title=f"Материал {self.n}",
                                              text=f"{heading}\n{line}\nЗапись {self.n}"))
        event = dict(kind="direction_event", line=2, quote=quote, direction=direction, rule_revision=rule,
                     expected_revision=self.card(direction)["revision"], **(options or {}))
        return self.call("inbox_manage", dict(action="apply", path=item["path"], revision=item["revision"], actions=[
            dict(kind="context", line=1, quote=heading), event, *extra,
            dict(kind="context", line=3, quote=f"Запись {self.n}"),
        ]))

    def original(self, **kw):
        result = self.capture(self.it, self.it_quote, **kw)
        self.assertIn("direction_event", [v["kind"] for v in result["applied"]], result)
        return result["source"]["id"]

    def fragment(self, source):
        return dict(kind="fragment", source_id=source, direction=self.perfume, line=2, quote=self.perfume_quote,
                    reason=self.reason, targets=[dict(kind="direction", id=self.perfume)],
                    sources=[dict(line=1, quote=self.header)], reported_on=self.day)

    def correction(self, source, direction, quote):
        self.capture(direction, "Новый пункт повестки.", mixed=False)
        event, = self.card(direction)["events"]
        witness = dict(source_id=source, line=2, quote=quote, reviewed_fragment=True, review_reason=self.reason)
        header = dict(source_id=source, line=1, quote="08 декабря 2026")
        return dict(kind="date", card_id=direction, entry_id=event["entryId"], date=self.day,
                    date_basis=dict(source=2, expression=header["quote"]), sources=[witness, header], reason=self.reason)

    def preview(self, *actions):
        return self.call("inbox_read", dict(action="history_preview", actions=list(actions)))

    def apply_checked(self, *actions):
        pre = self.preview(*actions)
        self.assertTrue(pre["applicable"], pre)
        payload = dict(action="history_apply", revision=pre["revision"], actions=list(actions), request_id="fragment")
        self.call("inbox_manage", dict(payload, revision="stale"), expect_error=True)
        result = self.call("inbox_manage", payload)
        self.assertEqual(self.call("inbox_manage", payload), result)
        self.assertEqual(self.call("inbox_read", dict(action="history_receipt", request_id="fragment")), result)
        replay = self.preview(*actions)
        self.assertTrue(replay["applicable"], replay)
        self.assertFalse(replay["changed"], replay)
        return result

    def undo(self, saved):
        self.call("inbox_manage", dict(action="history_undo", request_id="fragment", revision=saved["revision"]))

    def evidence(self, source):
        return self.call("inbox_read", dict(action="history_sources", source_id=source))["items"]

    def test_fragment_creates_one_new_fact_in_another_direction_and_undo_restores_receipt(self):
        source = self.original()
        old, before, journal = self.card(self.it), self.card(self.perfume), self.evidence(source)
        item = self.fragment(source)
        saved = self.apply_checked(item)
        self.assertEqual(self.card(self.it), old)
        event, = self.card(self.perfume)["events"]
        self.assertEqual((event["text"], event["date"], event["reportedOn"]), (self.perfume_quote, None, self.day))
        self.assertEqual(event["reportedEvidence"], dict(source=1, expression="08 декабря 2026"))
        self.assertEqual([r["quote"] for r in event["sources"]], [self.perfume_quote, self.header])
        rows = self.evidence(source)
        self.assertEqual(rows[:-1], journal)
        self.assertEqual((rows[-1]["kind"], rows[-1]["direction"]), ("fragment", self.perfume))
        for change in (dict(quote="поставку масел."), dict(text="Другое решение"), dict(fact_key="дубль"),
                       dict(reason="Подмена обоснования."),
                       dict(direction=self.home, targets=[dict(kind="direction", id=self.home)])):
            self.assertFalse(self.preview(dict(item, **change))["applicable"], change)
        self.undo(saved)
        self.assertEqual(self.card(self.perfume), before)
        self.assertEqual(self.evidence(source), journal)

    def test_independent_witnesses_allow_only_the_selected_header_in_this_correction(self):
        source = self.original()
        one = self.correction(source, self.perfume, self.perfume_quote)
        two = self.correction(source, self.home, self.home_quote)
        before = self.card(self.it), self.card(self.perfume), self.card(self.home)
        witness, header = one["sources"]
        bare = {k: witness[k] for k in ("source_id", "line", "quote")}
        for ref in (bare, dict(witness, quote=self.it_quote), dict(witness, review_reason=""),
                    dict(witness, reviewed_fragment=1), dict(witness, path="Inbox/другой.md"),
                    dict(witness, source_id=before[1]["events"][0]["sources"][0]["id"])):
            self.assertFalse(self.preview(dict(one, sources=[ref, header]))["applicable"], ref)
        broad = dict(one, sources=[witness, dict(header, quote=self.header)])
        self.assertFalse(self.preview(broad)["applicable"])
        saved = self.apply_checked(one, two)
        self.assertEqual(self.card(self.it), before[0])
        for i, (direction, quote) in enumerate(((self.perfume, self.perfume_quote), (self.home, self.home_quote)), 1):
            event, = self.card(direction)["events"]
            self.assertEqual(event["entryId"], before[i]["events"][0]["entryId"])
            self.assertEqual(event["date"], self.day)
            self.assertEqual([s["quote"] for s in event["sources"][1:]], [quote, header["quote"]])
        self.assertFalse(self.preview(dict(one, sources=[bare, header]))["applicable"])
        changed = dict(witness, review_reason="Другая причина.")
        self.assertFalse(self.preview(dict(one, sources=[changed, header]))["applicable"])
        self.assertFalse(self.preview(dict(two, sources=[witness, header]))["applicable"])
        self.assertFalse(self.preview(self.fragment(source))["applicable"])
        links = [row for row in self.evidence(source) if row["kind"] == "fragment_reference"]
        self.assertEqual({row["direction"] for row in links}, {self.perfume, self.home})
        self.undo(saved)
        self.assertFalse(any(row["kind"] == "fragment_reference" for row in self.evidence(source)))
        self.assertEqual((self.card(self.it), self.card(self.perfume), self.card(self.home)), before)

    def test_existing_decisions_and_target_permissions_are_not_overridden(self):
        source = self.original()
        item = self.fragment(source)
        for change in (dict(kind="context"), dict(quote=self.it_quote), dict(quote="масе"),
                       dict(quote="обновление. Отложили"), dict(quote="Выдумка"),
                       dict(line=1, quote=self.header), dict(line=3, quote="Запись 1"),
                       dict(visibility="personal"), dict(skip=True), dict(reason=""), dict(line=True),
                       dict(sources=item["sources"] + [dict(line=2, quote=self.it_quote)]),
                       dict(targets=[dict(kind="direction", id=self.home)]),
                       dict(reported_on="2026-12-09")):
            self.assertFalse(self.preview(dict(item, **change))["applicable"], change)
        fix = self.correction(source, self.perfume, self.perfume_quote)
        Routing(self.root).set_rule(self.perfume, "Сохранять только сводку.", direction_fields=[])
        for action in (fix, item):
            self.assertFalse(self.preview(action)["applicable"])
        self.assertIsNone(self.card(self.perfume)["events"][0]["date"])

    def test_hidden_and_deliberately_omitted_fragments_stay_unavailable(self):
        for flag in (dict(skip=True), dict(personal=True)):
            hidden = dict(kind="context", line=2, quote=self.perfume_quote, **flag)
            source = self.original(extra=[hidden])
            item = self.fragment(source)
            pre = self.preview(item)
            self.assertFalse(pre["applicable"], flag)
            self.assertNotIn(self.perfume_quote, str(pre))
            ref = dict(item, direction=self.home, targets=[dict(kind="direction", id=self.home)], quote=self.home_quote)
            self.assertTrue(self.preview(ref)["applicable"])

    def test_fragment_witness_cannot_set_another_documents_message_date_or_bypass_intake(self):
        source = self.original()
        fix = self.correction(source, self.perfume, self.perfume_quote)
        other = dict(fix, reported_on=self.day, reported_basis=fix["date_basis"])
        self.assertFalse(self.preview(other)["applicable"])
        fresh = self.capture(self.perfume, "Проверили позицию.", mixed=False, options={
            "date": self.day, "date_basis": fix["date_basis"], "sources": fix["sources"],
        })
        self.assertFalse(fresh["applied"])
        self.assertEqual(len(fresh["triage"]), 1)

    def test_pending_question_and_line_beyond_current_window_cannot_be_reprocessed(self):
        question = dict(kind="triage", line=2, quote=self.perfume_quote, reason="Какая поставка?")
        pending = self.fragment(self.original(extra=[question]))
        self.assertFalse(self.preview(pending)["applicable"])
        lines = [self.header, f"{self.it_quote} {self.perfume_quote}"] + [f"Строка {n}" for n in range(3, 11)]
        lines.append(f"{self.it_quote} {self.home_quote}")
        item = self.call("inbox_manage", dict(action="capture_text", title="Окно", text="\n".join(lines)))
        chunk = self.call("inbox_read", dict(action="prepare_chunk", path=item["path"], window_size=10, overlap=0))
        accepted = self.call("inbox_manage", dict(action="apply_chunk", chunk_id=chunk["chunkId"],
            default_context=True, actions=[dict(kind="direction_event", target=self.it, line=2, quote=self.it_quote)]))
        inside = self.fragment(accepted["source"]["id"])
        pre = self.preview(inside)
        self.assertTrue(pre["applicable"], pre)
        outside = dict(inside, line=11, quote=self.home_quote)
        self.assertFalse(self.preview(outside)["applicable"])
        extra = dict(inside, sources=inside["sources"] + [dict(line=11, quote=self.home_quote)])
        self.assertFalse(self.preview(extra)["applicable"])
