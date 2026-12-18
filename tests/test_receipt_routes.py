"""Verifying an already moved event must never copy it, even on refresh or replay."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import state_store, storage
from second_brain.inbox.api import Batch, link_existing_route, receipt_routes
from second_brain.projects.api import read_updates, refresh_projects, write_update
from second_brain.vault.api import history_operation, rotate

if __package__:
    from .state_test_helpers import delete_state
else:
    from state_test_helpers import delete_state


class ReceiptRoutesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Mixed")
        self.batch = Batch(self.root)
        self.cards = []
        for name in ("Работа", "Дом", "Парфюмерия"):
            direction = storage.read_record(storage.create(self.root, "direction", name))["id"]
            self.batch.routing.set_rule(direction, name, ["event"], [])
            note = storage.create(self.root, "project", f"Проект {name}", direction=direction)
            self.cards.append(storage.read_record(note))
        self.old, self.new, self.other = self.cards
        self.old_path = storage.find_record(self.root, self.old["id"])
        self.original = self.old_path.read_bytes()
        self.quote = "2024-01-19. Согласована витрина."
        self.text = "Согласована витрина на выставке."
        item = self.root / "Inbox" / "Письмо.md"
        item.write_text(self.quote + "\n" + self.quote, encoding="utf-8")
        pending, = self.batch.pending()
        self.plan = {"path": pending["path"], "revision": pending["revision"], "actions": [
            {"kind": "project_event", "line": 1, "quote": self.quote, "text": self.text,
             "project": self.old["id"], "direction": self.old["direction"],
             "rule_revision": next(r["revision"] for r in self.batch.routing.rules()
                                   if r["direction"] == self.old["direction"]),
             "expected_revision": self.old["revision"], "date": "2024-01-19", "fact_key": "decision"},
            {"kind": "context", "line": 2, "quote": self.quote},
        ]}
        self.result = self.batch.apply(self.plan)
        self.event = self.result["applied"][0]["eventId"]
        self.source = self.result["source"]["id"]
        self.receipt = self.root / self.result["processedPath"]
        self.reason = "Проверено исправление назначения существующей записи."

    def place(self, card, *, line=1, quote=None, text=None):
        target = read_updates(self.root, card["id"])
        source = {"path": self.result["source"]["path"], "line": line, "quote": quote or self.quote}
        current = write_update(self.root, card["id"], field="event", text=text or self.text,
                               date="2024-01-19", sources=[source], revision=target["revision"])
        return current["events"][0]["entryId"]

    def remove_old(self):
        # Simulate the original repair outside Inbox. No old marker remains to suppress refresh.
        self.old_path.write_bytes(self.original)
        delete_state(self.root, "project", self.old["id"])

    def refresh(self):
        with storage.write_lock(self.root):
            return refresh_projects(self.root)

    def test_move_link_is_idempotent_and_skips_first_assignment_on_refresh_and_replay(self):
        entry = self.place(self.new)
        request = (self.root, self.source, self.event, self.new["id"], entry, self.reason)
        with self.assertRaises(storage.ConflictError):
            link_existing_route(*request)
        self.remove_old()
        before = self.receipt.read_bytes()
        events = state_store.get_domain(self.root, "receipt", self.source, "events")
        cards = [read_updates(self.root, c["id"]) for c in self.cards]
        saved = link_existing_route(*request)
        self.assertTrue(saved["changed"])
        self.assertEqual(saved["before"]["cardId"], self.old["id"])
        current = state_store.read_bytes(self.root, "receipt", self.source)
        self.assertFalse(link_existing_route(*request)["changed"])
        self.assertEqual(state_store.read_bytes(self.root, "receipt", self.source), current)
        self.assertEqual(receipt_routes(self.root, self.source), {self.event: {
            "cardId": self.new["id"], "entryId": entry,
            "direction": self.new["direction"], "previousCardId": self.old["id"],
        }})
        self.assertEqual(state_store.get_domain(self.root, "receipt", self.source, "events"), events)
        self.assertEqual(before, self.receipt.read_bytes())
        self.assertEqual(self.batch.apply(self.plan)["applied"], self.result["applied"])
        for _ in range(2):
            counts = self.refresh()
            self.assertEqual((counts["eventsAdded"], counts["issues"]), (0, []))
        self.assertEqual([read_updates(self.root, c["id"]) for c in self.cards], cards)

    def test_second_original_confirms_the_moved_event_only_in_its_current_direction(self):
        self.remove_old()
        entry = self.place(self.new)
        link_existing_route(self.root, self.source, self.event, self.new["id"], entry, self.reason)
        for card in (self.old, self.new):
            quote = f"Повторное подтверждение {card['title']}."
            (self.root / "Inbox" / f"{card['id']}.md").write_text(quote, encoding="utf-8")
            pending, = self.batch.pending()
            action = {"kind": "context", "line": 1, "quote": quote,
                      "same_as": {"source_id": self.source, "event_id": self.event},
                      "direction": card["direction"],
                      "rule_revision": next(r["revision"] for r in self.batch.routing.rules()
                                            if r["direction"] == card["direction"]),
                      "expected_revision": read_updates(self.root, card["id"])["revision"]}
            result = self.batch.apply({"path": pending["path"], "revision": pending["revision"], "actions": [action]})
            self.assertEqual(result["sync"]["needsReview"], int(card is self.old), result)
            moved, = read_updates(self.root, self.new["id"])["events"]
            self.assertEqual(moved["entryId"], entry)
            self.assertEqual(len(moved["sources"]), 1 if card is self.old else 2)
            self.assertEqual(read_updates(self.root, self.old["id"])["events"], [])
        self.assertEqual(self.refresh()["eventsAdded"], 0)

    def test_route_requires_exact_event_entry_text_line_and_quote(self):
        self.remove_old()
        initial = state_store.read_bytes(self.root, "receipt", self.source)
        for kwargs in ({"line": 2}, {"quote": "2024-01-19. Согласована витрина"}, {"text": "Иной текст."}):
            entry = self.place(self.new, **kwargs)
            with self.assertRaises(storage.ConflictError):
                link_existing_route(self.root, self.source, self.event, self.new["id"], entry, self.reason)
        entry = self.place(self.other)
        for event, target in (("0" * 64, entry), (self.event, "e_invalid")):
            with self.assertRaises(storage.ConflictError):
                link_existing_route(self.root, self.source, event, self.other["id"], target, self.reason)
        self.assertEqual(state_store.read_bytes(self.root, "receipt", self.source), initial)
        self.assertEqual(receipt_routes(self.root, self.source), {})

    def test_archived_original_prevents_reassignment(self):
        entry = self.place(self.new)
        plan = rotate(self.root, self.old["id"], as_of="2026-03-01", min_kept=0)
        rotate(self.root, self.old["id"], as_of="2026-03-01", min_kept=0, apply=plan["revision"])
        self.assertTrue(read_updates(self.root, self.old["id"])["events"][0]["archiveId"])
        with self.assertRaises(storage.ConflictError):
            link_existing_route(self.root, self.source, self.event, self.new["id"], entry, self.reason)

    def test_stale_destination_neither_approves_a_new_route_nor_recreates_the_old_event(self):
        self.remove_old()
        entry = self.place(self.new)
        request = (self.root, self.source, self.event, self.new["id"], entry, self.reason)
        link_existing_route(*request)
        alternative = self.place(self.other)
        with self.assertRaises(storage.ConflictError):
            link_existing_route(self.root, self.source, self.event, self.other["id"], alternative, self.reason)
        path = storage.find_record(self.root, self.new["id"])
        path.write_text(path.read_text(encoding="utf-8").replace(self.text, "Ручная правка."), encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            link_existing_route(*request)
        counts = self.refresh()
        self.assertTrue(counts["issues"])
        self.assertEqual(read_updates(self.root, self.old["id"])["events"], [])
        self.assertEqual(read_updates(self.root, self.new["id"])["events"][0]["text"], "Ручная правка.")

    def test_preview_apply_and_undo_only_change_receipt_state(self):
        self.remove_old()
        entry = self.place(self.new)
        before = state_store.read_bytes(self.root, "receipt", self.source)
        actions = [{"kind": "route", "card_id": self.new["id"], "entry_id": entry, "source_id": self.source,
                    "event_id": self.event, "reason": self.reason}]
        preview = history_operation(self.root, {"action": "history_preview", "actions": actions})
        self.assertTrue(preview["applicable"], preview)
        self.assertEqual(preview["files"], [state_store.state_path(
            self.root, "receipt", self.source).relative_to(self.root).as_posix()])
        self.assertEqual(receipt_routes(self.root, self.source), {})
        result = history_operation(self.root, {"action": "history_apply", "actions": actions,
                                              "revision": preview["revision"], "request_id": "move"})
        self.assertEqual(receipt_routes(self.root, self.source)[self.event]["entryId"], entry)
        history = history_operation(self.root, {"action": "history_sources", "source_id": self.source})
        moved, = [item for item in history["items"] if item["kind"] == "project_event"]
        self.assertEqual((moved["cardId"], moved["entryId"], moved["previousCardId"], moved["direction"]),
                         (self.new["id"], entry, self.old["id"], self.new["direction"]))
        follow = history_operation(self.root, {"action": "history_preview", "actions": [{
            "kind": "fact", "source_id": self.source, "event_id": self.event, "reason": self.reason,
        }]})
        self.assertTrue(follow["applicable"], follow)
        self.assertFalse(follow["changed"])
        self.assertEqual(follow["items"][0]["entryId"], entry)
        history_operation(self.root, {"action": "history_undo", "revision": result["revision"], "request_id": "move"})
        self.assertEqual(state_store.read_bytes(self.root, "receipt", self.source), before)
