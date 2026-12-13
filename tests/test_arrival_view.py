"""Verify compact arrival evidence without revisiting the full list of materials."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.inbox.api import Batch, inbox_activity, record_arrival


class ArrivalViewTests(unittest.TestCase):
    def setUp(self) -> None:
        vault = TemporaryDirectory()
        self.addCleanup(vault.cleanup)
        self.root = storage.initialize(Path(vault.name))
        self.batch = Batch(self.root)

    def add(
        self, name: str, day: int | None, stamp: str | None = "2026-03-03T11:00:00+01:00",
    ) -> str:
        title = f"Транскрипция записи «{name}»" + (f" {day} МАРТА 2026 г." if day else "")
        body = f"\n## {title}\n".encode()
        digest = hashlib.sha256(body).hexdigest()
        path = f"Inbox/{name}.md"
        (self.root / path).write_bytes(body)
        instant = datetime.fromisoformat(stamp or "2026-03-05T00:00:00+00:00")
        record_arrival(self.root, path, digest, received_at=instant)
        self.batch.apply({"path": path, "revision": digest, "actions": [{"kind": "context", "quote": title, "line": 2}]})
        if stamp is None:
            (self.root / "Sources/Arrivals" / f"{digest}.md").unlink()
        return digest

    def read(self, view: str, **kwargs: object) -> dict:
        return inbox_activity(self.root, arrival_view=view, kind="meeting", materials=True, **kwargs)

    def test_table_only_uncertain_if_all_known_dates_fit(self) -> None:
        one = self.add("Подходит", 2)
        two = self.add("Нет даты встречи", None)
        three = self.add("Нет даты поступления", 3, None)
        four = self.add("Без двух дат", None, None)
        self.add("Встреча за границей отбора", 4, None)
        self.add("Поступление за границей отбора", None, "2026-03-04T00:00:00+03:00")
        query = dict(meeting_to="2026-03-03", received_from="2026-03-03", received_to="2026-03-03")
        legacy = inbox_activity(self.root, materials=True, kind="meeting", **query)
        page = self.read("table", as_of="2026-03-03T10:00:00Z", **query)
        self.assertEqual(page["selection"], legacy["selection"])
        self.assertEqual(page["coverage"], legacy["coverage"])
        self.assertFalse(page["truncated"])
        self.assertEqual(page["selection"]["total"], 1)
        self.assertEqual(page["selection"]["unknownCount"], 3)
        item, = page["items"]
        self.assertEqual(item["sourceId"], one)
        self.assertTrue(item["receivedByCutoff"])
        self.assertEqual(item["meetingDateLine"], 2)
        self.assertEqual(item["meetingDateQuote"], "2 МАРТА 2026")
        original = (self.root / item["originalPath"]).read_text()
        self.assertIn(item["meetingDateQuote"], original.splitlines()[item["meetingDateLine"] - 1])
        self.assertTrue((self.root / page["receiptPath"].format(**item)).is_file())
        self.assertNotIn("meetingDateQuote", legacy["items"][0])
        unknown = {x["sourceId"]: x for x in page["unknownItems"]}
        self.assertEqual(set(unknown), {two, three, four})
        self.assertEqual(unknown[two]["missing"], ["meetingDate"])
        self.assertEqual(unknown[three]["missing"], ["receivedAt"])
        self.assertIsNone(unknown[three]["receivedByCutoff"])
        self.assertEqual(set(unknown[four]["missing"]), {"meetingDate", "receivedAt"})
        undated = self.read("table", day="undated")
        self.assertEqual(undated["selection"]["total"], 3)
        self.assertFalse(undated["unknownItems"])
        narrowed = self.read("table", received_from="2026-03-10", meeting_from="2026-03-10")
        self.assertFalse(narrowed["items"])
        self.assertEqual([x["sourceId"] for x in narrowed["unknownItems"]], [four])

    def test_boundary_deduplicates_maxima_and_omissions_and_preserves_cutoff(self) -> None:
        first = self.add("Общий максимум", 8, "2026-03-09T01:00:00+03:00")
        second = self.add("Позднее поступление", None, "2026-03-08T17:00:00-05:00")
        third = self.add("Поздняя встреча", 8, None)
        fourth = self.add("Только пропуск", 4, None)
        self.add("Другой день", 3)
        page = self.read("boundary", as_of="2026-03-08T21:59:59Z")
        self.assertEqual(page["coverage"]["count"], 5)
        self.assertEqual((page["latestMeetingsTotal"], page["latestArrivalsTotal"]), (2, 2))
        self.assertEqual(page["total"], 4)
        self.assertEqual(page["meetingCalendar"]["gaps"], [["2026-03-05", "2026-03-07"]])
        self.assertEqual(page["resume"]["ifComplete"], "2026-03-09")
        self.assertTrue(page["resume"]["earlierGapsPossible"])
        items = {x["sourceId"]: x for x in page["items"]}
        self.assertEqual(set(items), {first, second, third, fourth})
        self.assertTrue(items[first]["latestMeeting"] and items[first]["latestArrival"])
        self.assertFalse(items[first]["receivedByCutoff"])
        self.assertTrue(items[second]["latestArrival"])
        self.assertEqual(items[second]["missing"], ["meetingDate"])
        self.assertTrue(items[third]["latestMeeting"])
        self.assertEqual(items[fourth]["missing"], ["receivedAt"])
        self.assertIn(page["resume"]["sourceId"], {first, third})

    def test_empty_and_changed_original_never_invent_dates(self) -> None:
        page = self.read("boundary")
        self.assertFalse(page["items"])
        self.assertIsNone(page["resume"]["ifUnverified"])
        digest = self.add("Протокол встречи", 1)
        (self.root / "Sources/Originals" / f"{digest}.md").write_text("Транскрипция записи 8 марта 2026")
        page = self.read("boundary")
        self.assertTrue(page["resume"]["earlierGapsPossible"])
        self.assertIsNone(page["resume"]["ifComplete"])
        item, = page["items"]
        self.assertFalse(item["sourceAvailable"])
        self.assertNotIn("originalPath", item)
        self.assertNotIn("meetingDateQuote", item)
        self.assertEqual(item["missing"], ["meetingDate"])

    def test_calendar_flags_partial_ranges_and_preserves_every_date_in_table(self) -> None:
        days = range(1, 21, 2)
        for day in days:
            self.add(f"Событие {day}", day)
        calendar = self.read("boundary")["meetingCalendar"]
        self.assertEqual(calendar["dayCount"], len(days))
        self.assertEqual(calendar["gapCount"], len(days) - 1)
        self.assertTrue(calendar["gapsTruncated"])
        self.assertLess(len(calendar["gaps"]), calendar["gapCount"])
        table = self.read("table")
        self.assertFalse(table["truncated"])
        self.assertEqual({row["meetingDate"] for row in table["items"]}, {f"2026-03-{d:02d}" for d in days})

    def test_combined_cursor_never_loses_ids_or_reasons_at_utf8_boundary(self) -> None:
        ids = {self.add(f"Проверка {'Я' * 40} {i}", 1 if i < 10 else None) for i in range(23)}
        for view, query in (("table", {"meeting_from": "2026-03-01"}), ("boundary", {})):
            expected = []
            for limit in (1, 7, 100):
                found = []
                budget = False
                while True:
                    page = self.read(view, limit=limit, offset=len(found), **query)
                    size = len(json.dumps(page, separators=(",", ":"), ensure_ascii=False).encode())
                    self.assertLessEqual(size, 8500)
                    budget |= page.get("budgetTruncated", False)
                    rows = page["items"] + page.get("unknownItems", [])
                    self.assertTrue(rows)
                    self.assertLessEqual(len(rows), limit)
                    found.extend(rows)
                    if not page["truncated"]:
                        break
                    self.assertEqual(page["nextOffset"], len(found))
                self.assertEqual(len(found), len(ids))
                self.assertEqual({row["sourceId"] for row in found}, ids)
                self.assertEqual(sum(bool(x.get("missing")) for x in found), 13)
                if limit == 100:
                    self.assertTrue(budget)
                if expected:
                    self.assertEqual(found, expected)
                expected = found

    def test_reject_incompatible_view_parameters_before_reading(self) -> None:
        with patch.object(storage, "vault_lock", side_effect=AssertionError("unexpected read")):
            for extra in (
                {"arrival_view": ""}, {"arrival_view": "other"}, {"materials": False},
                {"day": "undated"}, {"received_to": "2026-03-01"}, {"meeting_to": "2026-03-01"},
                {"kind": "thread"}, {"kind": None}, {"arrival_view": "table", "resume": True},
            ):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    inbox_activity(self.root, **{"materials": True, "kind": "meeting", "arrival_view": "boundary", **extra})
