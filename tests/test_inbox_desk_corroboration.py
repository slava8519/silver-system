"""A second Inbox original can corroborate an existing direction desk item."""
from __future__ import annotations

from second_brain.core import storage
from second_brain.inbox.api import apply_chunk
from second_brain.mcp_server import SecondBrainMCPServer

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class DeskFixture(MCPServerFixture):
    text = "Проверить срок доставки флаконов."
    confirmation = "2026-12-17. Подтверждаю, срок доставки флаконов ещё нужно проверить."
    supporting: tuple[str, ...] = ()

    def setUp(self) -> None:
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.path = storage.create(self.root, "direction", "Парфюмерия")
        self.direction = storage.read_record(self.path)["id"]
        self.rule = self.call("inbox_manage", dict(action="save_rule", direction=self.direction,
                              instructions="Вносить открытые вопросы на стол.", direction_fields=["desk"],
                              revision=None))
        heading = "Письмо 2026-12-16"
        quote = "2026-12-15 решили уточнить срок доставки флаконов."
        self.original = [heading, quote, *self.supporting]
        first = self.capture("\n".join(self.original))
        refs = [dict(line=n, quote=line) for n, line in enumerate(self.original, 1) if n != 2]
        desk = dict(kind="direction_desk", line=2, quote=quote, text=self.text, direction=self.direction,
                    rule_revision=self.rule["revision"], expected_revision=self.card()["revision"],
                    date="2026-12-15", reported_on="2026-12-16", sources=refs)
        receipt = self.call("inbox_manage", dict(action="apply", path=first["path"], revision=first["revision"],
                            actions=[desk, *(dict(kind="context", **ref) for ref in refs)]))
        self.assertFalse(receipt["triage"], receipt)
        self.before = self.card()
        self.entry, = self.before["desk"]
        self.assertEqual((self.entry["date"], self.entry["reportedOn"]), ("2026-12-15", "2026-12-16"))
        self.second = self.capture(self.confirmation)
        self.confirm = dict(kind="context", line=1, direction=self.direction,
                            expected_revision=self.before["revision"],
                            same_as=dict(source_id=first["revision"], event_id=receipt["applied"][0]["eventId"]))

    def capture(self, text: str) -> dict:
        return self.call("inbox_manage", dict(action="capture_text", text=text))

    def card(self) -> dict:
        return self.call("project_updates", dict(action="read", id=self.direction, compact=False))

    def historical_action(self) -> dict:
        self.call("inbox_manage", dict(action="apply", path=self.second["path"], revision=self.second["revision"],
                                     actions=[dict(kind="context", line=1, quote=self.confirmation)]))
        return dict(self.confirm, source_id=self.second["revision"], quote=self.confirmation,
                    rule_revision=self.rule["revision"], reason="Письмо подтверждает тот же вопрос.")

    def assert_confirmed(self) -> None:
        card = self.card()
        self.assertEqual(card["events"], [])
        self.assertEqual(card["brief"], self.before["brief"])
        item, = card["desk"]
        for key in ("entryId", "text", "field", "author", "updated", "date", "reportedOn", "reportedEvidence"):
            self.assertEqual(item[key], self.entry[key], key)
        self.assertEqual(item["sources"][:-1], self.entry["sources"])
        added = item["sources"][-1]
        self.assertEqual((added["id"], added["line"], added["quote"]),
                         (self.second["revision"], 1, self.confirmation))
        self.assertTrue(added["available"])


class DeskCorroborationTests(DeskFixture):
    def test_history_preview_apply_replay_and_undo_only_append_evidence(self) -> None:
        actions = [self.historical_action()]
        preview = self.call("inbox_read", dict(action="history_preview", actions=actions))
        self.assertTrue(preview["applicable"], preview)
        self.assertTrue(preview["changed"], preview)
        self.assertEqual(self.card(), self.before)
        request = dict(action="history_apply", actions=actions, revision=preview["revision"], request_id="desk")
        receipt = self.call("inbox_manage", request)
        self.assertEqual(self.call("inbox_manage", request), receipt)
        self.assert_confirmed()
        repeat = self.call("inbox_read", dict(action="history_preview", actions=actions))
        self.assertTrue(repeat["applicable"], repeat)
        self.assertFalse(repeat["changed"], repeat)
        undo = self.call("inbox_manage", dict(action="history_undo", request_id="desk", revision=receipt["revision"]))
        self.assertEqual(undo["status"], "undone")
        self.assertEqual(self.card(), self.before)

    def test_apply_chunk_under_desk_only_rule_reuses_the_original_item(self) -> None:
        window = self.call("inbox_read", dict(action="prepare_chunk", path=self.second["path"]))
        request = dict(action="apply_chunk", chunk_id=window["chunkId"], actions=[self.confirm])
        receipt = self.call("inbox_manage", request)
        self.assertEqual(receipt["sync"]["needsReview"], 0, receipt)
        item, = receipt["sync"]["items"][0]["items"]
        self.assertEqual((item["history"], item["entry_id"], item["sources_added"]),
                         ("existing", self.entry["entryId"], 1))
        self.assertEqual(self.call("inbox_manage", request), receipt)
        self.assert_confirmed()

    def test_same_as_on_a_new_desk_write_is_rejected_before_application(self) -> None:
        window = self.call("inbox_read", dict(action="prepare_chunk", path=self.second["path"]))
        action = dict(self.confirm, kind="direction_desk", target=self.direction, text=self.text)
        with self.assertRaisesRegex(ValueError, "same_as"):
            apply_chunk(self.root, chunk_id=window["chunkId"], actions=[action])
        self.assertEqual(self.card(), self.before)
        pending, = self.call("inbox_read", dict(action="new"))["items"]
        self.assertEqual((pending["path"], pending["status"]), (self.second["path"], "new"))

    def assert_blocked(self, action: dict) -> None:
        before = self.card()
        actions = [dict(action, expected_revision=before["revision"])]
        preview = self.call("inbox_read", dict(action="history_preview", actions=actions))
        self.assertFalse(preview["applicable"], preview)
        self.call("inbox_manage", dict(action="history_apply", actions=actions, revision=preview["revision"],
                                       request_id="blocked"), expect_error=True)
        self.assertEqual(self.card(), before)

    def test_closed_item_is_not_recreated_as_event_or_desk(self) -> None:
        action = self.historical_action()
        self.call("project_updates", dict(action="close_desk", id=self.direction, entry_id=self.entry["entryId"],
                                          actor="manual", revision=self.before["revision"], record_event=False))
        self.assertFalse(self.card()["desk"])
        self.assert_blocked(action)

    def test_manual_edit_is_preserved_even_with_current_revision(self) -> None:
        action = self.historical_action()
        raw = self.path.read_text(encoding="utf-8")
        self.path.write_text(raw.replace(self.text, "Проверить остаток флаконов."), encoding="utf-8")
        self.assertTrue(self.card()["desk"][0]["manual"])
        self.assert_blocked(action)

    def test_event_permission_does_not_authorize_a_desk_confirmation(self) -> None:
        action = self.historical_action()
        rule = self.call("inbox_manage", dict(action="save_rule", direction=self.direction,
                         instructions="Только события.", direction_fields=["event"], revision=self.rule["revision"]))
        self.assert_blocked(dict(action, rule_revision=rule["revision"]))


class DeskCitationLimitTests(DeskFixture):
    supporting = tuple(f"Партия {n} ожидает проверки срока." for n in range(1, 7))

    def test_ninth_citation_keeps_the_first_eight_quotes_and_desk_identity(self) -> None:
        primary = self.confirm["same_as"]
        refs = self.entry["sources"]
        self.assertEqual(len(refs), 8)
        self.assertEqual(sorted((r["line"], r["quote"]) for r in refs), list(enumerate(self.original, 1)))
        self.assertTrue(all(r["id"] == primary["source_id"] and r["available"] for r in refs))
        actions = [self.historical_action()]
        preview = self.call("inbox_read", dict(action="history_preview", actions=actions))
        self.assertTrue(preview["applicable"], preview)
        receipt = self.call("inbox_manage", dict(action="history_apply", actions=actions,
                            request_id="ninth", revision=preview["revision"]))
        self.assertTrue(receipt["changed"], receipt)
        self.assert_confirmed()
        history = self.call("inbox_read", dict(action="history_sources", source_id=primary["source_id"]))
        item, = [r for r in history["items"] if r["kind"] == "direction_desk"]
        self.assertEqual((item["eventId"], item["entryId"]), (primary["event_id"], self.entry["entryId"]))
        original = self.call("inbox_read", dict(action="original", source_id=primary["source_id"]))
        self.assertEqual(original["revision"], primary["source_id"])
        self.assertEqual([r["text"] for r in original["lines"]], self.original)
        repeat = self.call("inbox_read", dict(action="history_preview", actions=actions))
        self.assertTrue(repeat["applicable"], repeat)
        self.assertFalse(repeat["changed"], repeat)
        checked = self.call("vault_inspect", dict(action="check", links=True))
        self.assertEqual(checked["status"], "ok", checked)
        current = self.card()
        closed = self.call("project_updates", dict(action="close_desk", id=self.direction,
                           entry_id=self.entry["entryId"], revision=current["revision"]))
        self.assertEqual(closed["deskTotal"], 0)
        event, = self.card()["events"]
        self.assertEqual(event["sources"], current["desk"][0]["sources"])
        checked = self.call("vault_inspect", dict(action="check", links=True))
        self.assertEqual(checked["status"], "ok", checked)
