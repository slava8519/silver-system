"""Loopback HTTP contract for reviewed Inbox material and correction receipts."""

from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.inbox.api import Batch
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.project_records.api import read_updates


class IntakeHistoryWebTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Vault")
        direction = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))
        self.card_id = direction["id"]
        batch = Batch(self.root)
        quote = "2026-10-12. Формулу утвердили."
        (self.root / "Inbox/Протокол.md").write_text(quote, encoding="utf-8")
        item, = batch.pending()
        self.source = item["revision"]
        batch.apply({"path": item["path"], "revision": self.source, "actions": [
            {"line": 1, "kind": "direction_event", "quote": quote, "rule_revision": None,
             "expected_revision": direction["revision"], "direction": self.card_id},
        ]})
        self.http, thread = start_background(self.root)
        self.addCleanup(stop_background, self.http, thread)

    def request(self, suffix="", *, data=None, expected=200):
        client = HTTPConnection("127.0.0.1", self.http.server_port, timeout=10)
        try:
            headers = {"Content-Type": "application/json", "X-Brain-Vault": self.http.vault_binding,
                       "Origin": f"http://127.0.0.1:{self.http.server_port}"}
            client.request("GET" if data is None else "POST", "/api/inbox/history" + suffix,
                           None if data is None else json.dumps(data), headers)
            reply = client.getresponse()
            result = json.load(reply)
            self.assertEqual(reply.status, expected, result)
            self.assertEqual(reply.headers.get("Cache-Control"), "no-store")
            return result
        finally:
            client.close()

    def test_inbox_sources_are_paged_and_get_cannot_trigger_a_write(self):
        row, = self.request("?action=history_sources")["items"]
        self.assertEqual((row["sourceId"], row["events"]), (self.source, 1))
        self.assertEqual(row["path"], "Inbox/Протокол.md")
        page = self.request("?source_id=" + self.source + "&limit=1")
        self.assertEqual((len(page["items"]), page["nextOffset"]), (1, 1))
        second = self.request("?source_id=" + self.source + "&limit=1&offset=1")
        self.assertEqual({page["items"][0]["kind"], second["items"][0]["kind"]}, {"direction_event", "sync"})
        self.request("?action=history_undo&request_id=test", expected=400)
        self.request("?action=history_sources&limit=-1", expected=400)
        self.request("?action=history_receipt&request_id=missing", expected=404)

    def test_preview_apply_read_and_undo_share_the_receipt_and_event_id(self):
        before, = read_updates(self.root, self.card_id)["events"]
        self.assertIsNone(before["date"])
        actions = [{"kind": "date", "card_id": self.card_id, "entry_id": before["entryId"],
                    "date": "2026-10-12", "reason": "Дата прямо указана в строке протокола."}]
        preview = self.request(data={"action": "history_preview", "actions": actions})
        self.assertTrue(preview["applicable"], preview)
        self.assertEqual(read_updates(self.root, self.card_id)["events"], [before])
        applied = self.request(data={"action": "history_apply", "actions": actions, "request_id": "fix-1",
                                     "revision": preview["revision"]})
        receipt = self.request("?action=history_receipt&request_id=fix-1")
        self.assertEqual(receipt, applied)
        self.assertNotIn("images", receipt)
        event, = read_updates(self.root, self.card_id)["events"]
        self.assertEqual((event["entryId"], event["date"], event["author"]), (before["entryId"], "2026-10-12", "ai"))
        undone = self.request(data={"action": "history_undo", "request_id": "fix-1", "revision": receipt["revision"]})
        self.assertEqual(undone["status"], "undone")
        self.assertEqual(self.request("?action=history_receipt&request_id=fix-1"), undone)
        self.assertEqual(read_updates(self.root, self.card_id)["events"], [before])
