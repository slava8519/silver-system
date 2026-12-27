from datetime import datetime, timedelta, timezone
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.inbox import inbox_activity as activity
from second_brain.inbox.api import Batch, Capture
from second_brain.interfaces.web.webserver import server

if __package__:
    from .cli_test_helpers import run_cli_json
else:
    from cli_test_helpers import run_cli_json


class InboxActivityTests(unittest.TestCase):
    def setUp(self):
        vault = TemporaryDirectory()
        self.addCleanup(vault.cleanup)
        self.root = storage.initialize(Path(vault.name))
        self.stamp = datetime(2026, 5, 3, 0, 10, tzinfo=timezone(timedelta(hours=3)))
        self.lookup = patch.object(activity, "_folder_dates", return_value={}).start()
        self.addCleanup(patch.stopall)

    def write(self, name, body, *, stamp=None):
        target = self.root / "Inbox" / name
        target.write_bytes(body)
        digest = hashlib.sha256(body).hexdigest()
        if stamp:
            activity.record_arrival(self.root, "Inbox/" + name, digest, received_at=stamp)
        return target, digest

    def test_transcript_title_keeps_its_date_with_a_markdown_heading(self):
        for n, heading in enumerate(("Транскрипция записи «А» 10 ноября 2026 г.",
                                     "# Транскрипция записи «Б» 12 ноября 2026 г.")):
            self.write(str(n) + ".md", heading.encode(), stamp=self.stamp)
        page = activity.inbox_activity(self.root)
        # Without explicit frontmatter kind, .md files default to 'other', yet meetingDate is still extracted.
        self.assertEqual(page["items"][0]["kinds"], {"other": 2})
        self.assertEqual(page["latestMeeting"]["meetingDate"], "2026-11-12")
        latest = self.root / "Inbox/1.md"
        latest.write_bytes(latest.read_bytes().removeprefix(b"# "))
        self.assertEqual(activity.inbox_activity(self.root)["latestMeeting"]["meetingDate"], "2026-11-12")
        # Explicit frontmatter kind: meeting classifies as 'meeting' while preserving meetingDate.
        self.write("2.md", "---\nkind: meeting\n---\n# Без ключевых слов 15 ноября 2026 г.\n".encode(), stamp=self.stamp)
        updated = activity.inbox_activity(self.root)
        self.assertEqual(updated["items"][0]["kinds"], {"other": 2, "meeting": 1})
        self.assertEqual(updated["latestMeeting"]["meetingDate"], "2026-11-15")

    def test_arrivals_in_one_second_preserve_order_and_exact_cutoff(self):
        first, _ = self.write("A.txt", b"first", stamp=self.stamp)
        later = self.stamp + timedelta(microseconds=123456)
        last, _ = self.write("B.txt", b"second", stamp=later)
        page = activity.inbox_activity(self.root, materials=True, as_of=self.stamp.isoformat())
        self.assertEqual([(item["title"], item["receivedByCutoff"]) for item in page["items"]],
                         [(last.name, False), (first.name, True)])
        self.assertEqual(page["latestArrivalsTotal"], 1)
        self.assertEqual(page["latestArrivals"][0]["receivedAt"], later.isoformat())
        day = activity.inbox_activity(self.root, day="2026-05-03")
        self.assertEqual({row["receivedAt"] for row in day["items"]}, {self.stamp.isoformat(), later.isoformat()})

    def test_day_kind_examples_and_source_dates_are_independent(self):
        name = "Экспорт.md"
        body = "---\nkind: meeting\n---\n" + 'Транскрипция записи 29 апреля 2026 г. "Тесты за 3 марта 2026"\nДата новой задачи 1 декабря 2026 года.'
        meeting, _ = self.write(name, body.encode(), stamp=self.stamp)
        self.write("Рецепт жасмина.txt", "---\nkind: recipe\n---\nrecipe".encode(), stamp=self.stamp - timedelta(days=1))
        self.write("Тред о встрече.md", "---\nkind: thread\n---\nthread".encode(), stamp=self.stamp)
        self.write("Отчёт.pdf", b"report", stamp=self.stamp)
        self.write("скрин.png", b"image", stamp=self.stamp)
        self.write("Идеи.txt", "2 марта 2026 г.".encode())
        self.write("Запасной файл.pdf", b"attachment")
        self.write("Ещё копия.txt", body.encode())  # one capture under a different name
        self.write("Расшифровка.txt", "---\nkind: meeting\n---\nТранскрипция записи 31 апреля 2026 г.".encode())
        page = activity.inbox_activity(self.root, limit=2)
        self.assertEqual(([i["day"] for i in page["items"]], page["truncated"]), (["2026-05-03", "2026-05-02"], True))
        self.assertEqual(page["items"][0]["kinds"], {"meeting": 1, "thread": 1, "attachment": 1, "image": 1})
        latest = page["latestMeeting"]
        self.assertEqual([latest[k] for k in ("day", "meetingDate", "path", "dateBasis")],
                         ["2026-05-03", "2026-04-29", meeting.relative_to(self.root).as_posix(), "capture"])
        self.assertTrue(latest["href"].startswith("#inbox?path="))
        unknown = activity.inbox_activity(self.root, offset=2)["items"][0]
        self.assertEqual((unknown["day"], unknown["kinds"]), (None, {"other": 1, "attachment": 1, "meeting": 1}))
        self.assertEqual(activity.inbox_activity(self.root, kind="thread", day="2026-05-03")["total"], 1)
        self.assertEqual(activity.inbox_activity(self.root, day="undated", limit=1)["total"], 3)
        self.assertEqual(next(r["meetingDate"] for r in activity.inbox_activity(self.root, day="undated", materials=True)["items"]
                              if r["title"] == "Идеи.txt"), "2026-03-02")

    def test_historical_receipt_after_move_carries_proven_folder_date_and_stable_original_link(self):
        target, digest = self.write("Протокол встречи.txt", b"Summary")
        self.lookup.return_value = {target: self.stamp}
        initial = activity.inbox_activity(self.root, day="2026-05-03")["items"][0]
        self.assertEqual((initial["dateBasis"], initial["dateSource"]), ("folder", "Inbox/" + target.name))
        result = Batch(self.root).apply({"path": initial["path"], "revision": digest,
                                         "actions": [{"kind": "context", "line": 1, "quote": "Summary"}]})
        self.assertFalse(target.exists())
        self.lookup.return_value.clear()
        current = activity.inbox_activity(self.root, day="2026-05-03")["items"][0]
        self.assertEqual((current["path"], current["href"], current["dateBasis"]),
                         (result["source"]["path"], "/original/" + digest, "folder"))
        # Previously archived materials need no filesystem estimates after moving machines.
        self.assertEqual(current["dateSource"], "Sources/Arrivals/" + digest + ".md")
        self.assertTrue(Capture(self.root).save_file("новое имя.txt", b"Summary")["alreadyProcessed"])
        self.assertEqual(activity.inbox_activity(self.root)["items"][0]["count"], 1)

    def test_calendar_only_hashes_archived_binary_files_with_visible_links(self):
        originals = []
        for i in range(5):
            file, digest = self.write(f"Document-{i}.pdf", f"original {i}".encode(), stamp=self.stamp)
            originals.append(file.rename(self.root / "Sources/Originals" / (digest + ".pdf")))
        originals[1].write_bytes(b"edited")
        with patch.object(activity, "file_digest", wraps=activity.file_digest) as hashed:
            self.assertEqual(activity.inbox_activity(self.root)["items"][0]["count"], 5)
            self.assertEqual(activity.inbox_activity(self.root, day="2026-05-04")["total"], 0)
            hashed.assert_not_called()
            page = activity.inbox_activity(self.root, day="2026-05-03", offset=1, limit=2)
            self.assertEqual([call.args[0] for call in hashed.call_args_list], originals[1:3])
        first, second = page["items"]
        for key in ("path", "originalPath", "href"):
            self.assertNotIn(key, first)
        self.assertEqual(second["href"], "/attachment/" + originals[2].stem)

    def test_registered_original_with_no_review_agrees_across_arrival_views(self):
        body = "Транскрипция записи 29 апреля 2026 г.".encode()
        target, digest = self.write("Экспорт.md", body, stamp=self.stamp)
        original = self.root / "Sources/Originals" / (digest + ".md")
        target.rename(original)
        for materials in (False, True):
            with self.subTest(materials=materials):
                meeting = activity.inbox_activity(self.root, materials=materials)["latestMeeting"]
                self.assertEqual(meeting["meetingDate"], "2026-04-29")
                self.assertEqual(meeting["originalPath"], original.relative_to(self.root).as_posix())

    def test_changed_original_cannot_supply_a_new_meeting_date_or_link_in_overview(self):
        target, digest = self.write("Экспорт.md", b"Work", stamp=self.stamp)
        result = Batch(self.root).apply({"path": "Inbox/" + target.name, "revision": digest,
                                         "actions": [{"kind": "context", "line": 1, "quote": "Work"}]})
        original = self.root / result["source"]["path"]
        original.write_text("Транскрипция записи 1 декабря 2026 г.")
        for materials in (False, True):
            with self.subTest(materials=materials):
                overview = activity.inbox_activity(self.root, materials=materials)
                self.assertIsNone(overview["latestMeeting"])
                self.assertEqual(activity.inbox_activity(self.root, kind="meeting", materials=materials)["total"], 0)
                item, = activity.inbox_activity(self.root, day="2026-05-03", materials=materials)["items"]
                self.assertEqual((item["title"], item["day"]), (target.name, "2026-05-03"))
                for field in ("href", "path", "originalPath", "meetingDate"):
                    self.assertNotIn(field, item)

    def test_old_receipt_ignores_date_of_later_duplicate(self):
        target, digest = self.write("Первое сообщение.txt", b"Work")
        result = Batch(self.root).apply({"path": "Inbox/" + target.name, "revision": digest,
                                        "actions": [{"kind": "context", "line": 1, "quote": "Work"}]})
        self.assertFalse((self.root / "Sources/Arrivals" / (digest + ".md")).exists())
        copy, _ = self.write("Переименованный повтор.txt", b"Work")
        self.lookup.return_value = {copy: self.stamp}
        row = activity.inbox_activity(self.root, day="undated")["items"][0]
        self.assertEqual((row["title"], row["path"]), (target.name, result["source"]["path"]))
        activity.remember_inbox_date(self.root, copy, digest)
        self.assertFalse((self.root / "Sources/Arrivals" / (digest + ".md")).exists())
        copy.rename(target)
        self.lookup.return_value = {target: datetime.now().astimezone() + timedelta(days=1)}
        self.assertEqual(activity.inbox_activity(self.root, day="undated")["total"], 1)

    def test_http_cli_and_capture_share_dates_paging_and_validation(self):
        captured = Capture(self.root).save_file("Рецепт нарцисса.txt", b"---\nkind: recipe\n---\nnew")
        date_path = self.root / "Sources/Arrivals" / (captured["revision"] + ".md")
        before = date_path.read_bytes()
        Capture(self.root).save_file("Повтор рецепта.txt", b"---\nkind: recipe\n---\nnew")
        self.assertEqual(before, date_path.read_bytes())
        http = server(self.root, 0, mode="work")
        thread = Thread(target=http.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        conn = HTTPConnection("127.0.0.1", http.server_port)
        self.addCleanup(conn.close)
        conn.request("GET", "/api/inbox/arrivals?kind=recipe&limit=1")
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        page = json.load(response)
        cli = run_cli_json(self.root, "overview", "--arrivals", "--kind", "recipe", "--limit", "1")
        self.assertEqual(cli, page)
        self.assertEqual(page["items"][0]["kinds"], {"recipe": 1})
        conn.request("GET", "/api/inbox/arrivals?day=2026-99-01")
        response = conn.getresponse()
        self.assertEqual(response.status, 400)
        response.read()
