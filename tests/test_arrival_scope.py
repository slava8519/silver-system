"""Scoped arrivals from synthetic Inbox reviews, including partial and lost evidence."""

from __future__ import annotations

from datetime import datetime
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import urlencode

from second_brain.core import state_store, storage
from second_brain.inbox.api import BATCH_MARKER, Batch, inbox_activity, record_arrival
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.people.api import format_marker


class ScopedArrivalsTests(unittest.TestCase):
    def setUp(self):
        vault = TemporaryDirectory()
        self.addCleanup(vault.cleanup)
        self.root = storage.initialize(Path(vault.name))
        self.it, self.home, self.perfume = [
            self.card("direction", title) for title in ("ИТ-проекты", "Личное", "Парфюмерия")
        ]
        self.beacon = self.card("project", "Маяк", self.it)
        self.other = self.card("project", "Палитра", self.it)
        self.batch = Batch(self.root)

    def card(self, kind, title, direction=None):
        path = storage.create(self.root, kind, title, direction=direction)
        return storage.read_record(path)["id"]

    def action(self, target, quote):
        path = storage.find_record(self.root, target)
        card = state_store.apply_revision(self.root, storage.read_record(path))
        fields = {"line": 2, "quote": quote, "rule_revision": None, "expected_revision": card["revision"]}
        if card["type"] == "direction":
            return {**fields, "kind": "direction_event", "direction": target}
        return {**fields, "kind": "project_event", "project": target, "direction": card["direction"]}

    def material(self, name, *targets, event=6, stamp="2026-05-08T10:00:00+03:00", extra="", window=None):
        header = f"Транскрипция записи «{name}» {event} мая 2026 г." if event else "Рецепт"
        quote = f"Согласован вариант {name}."
        body = f"{header}\n{quote}{extra}".encode()
        digest = hashlib.sha256(body).hexdigest()
        path = "Inbox/" + name + ".md"
        (self.root / path).write_bytes(body)
        record_arrival(self.root, path, digest, received_at=datetime.fromisoformat(stamp or "2026-05-01T00:00:00+00:00"))
        actions = [{"kind": "context", "quote": header, "line": 1}]
        actions.extend(self.action(t, quote) for t in targets)
        if not targets:
            actions.append({"kind": "context", "quote": quote, "line": 2})
        result = self.batch.apply({"path": path, "revision": digest, "actions": actions, "window": window})
        self.assertEqual(len(result["applied"]), len(targets), result)
        if not stamp:
            (self.root / "Sources/Arrivals" / (digest + ".md")).unlink()
        return digest

    def state(self, digest):
        return state_store.state_path(self.root, "receipt", digest)

    def test_project_and_direction_intersection_uses_only_confirmed_links_once(self):
        shared = self.material("Общий", self.beacon, self.other, self.home)
        self.material("ИТ", self.other, event=9)
        self.material("Дома", self.home, event=10)
        self.material("Образцы", self.perfume, event=11)
        # Repeated bytes and alternative names never give another arrival or assignment.
        original = self.root / "Sources/Originals" / (shared + ".md")
        (self.root / "Inbox/тот же оригинал.md").write_bytes(original.read_bytes())
        for direction, count, event in ((self.it, 2, 9), (self.home, 2, 10), (self.perfume, 1, 11)):
            page = inbox_activity(self.root, direction=direction)
            self.assertTrue(page["scope"]["complete"])
            self.assertEqual(page["scope"]["matched"], count)
            self.assertEqual(page["latestMeeting"]["meetingDate"], f"2026-05-{event:02d}")
        scope = {"direction": self.it, "project_id": self.beacon}
        page = inbox_activity(self.root, **scope)
        self.assertEqual((page["scope"]["direction"], page["scope"]["projectId"]), (self.it, self.beacon))
        self.assertEqual(page["scope"]["matched"], 1)
        item = page["latestMeeting"]
        self.assertEqual((item["meetingDate"], item["day"]), ("2026-05-06", "2026-05-08"))
        self.assertEqual((item["sourceId"], item["href"]), (shared, "/original/" + shared))
        self.assertEqual(self.root / item["path"], original)
        self.assertEqual(item["path"], item["originalPath"])
        self.assertEqual((item["meetingDateLine"], item["scopeLine"]), (1, 2))
        self.assertIn("6 мая", original.read_text().splitlines()[item["meetingDateLine"] - 1])
        self.assertEqual(inbox_activity(self.root, project_id=self.beacon)["latestMeeting"], item)
        global_page = inbox_activity(self.root)
        self.assertEqual(global_page["latestMeeting"]["meetingDate"], "2026-05-11")
        self.assertEqual(set(global_page), {"latestMeeting", "items", "total", "truncated"})
        self.assertEqual(set(inbox_activity(self.root, day="2026-05-08")), {"items", "total", "truncated"})

    def test_maxima_use_instants_and_include_undated_meetings_before_paging(self):
        left = self.material("Запад", self.beacon, event=4, stamp="2026-05-08T23:15:00-04:00")
        right = self.material("Восток", self.beacon, event=5, stamp="2026-05-09T06:15:00+03:00")
        earlier = self.material("Утро", self.beacon, event=7, stamp="2026-05-09T10:00:00+09:00")
        undated = self.material("Без поступления", self.beacon, event=7, stamp=None)
        recipe = self.material("Рецепт", self.beacon, event=None, stamp="2026-05-10T09:00:00+00:00")
        self.material("Вне проекта", self.other, event=14, stamp="2026-05-15T10:00:00+00:00")
        scope = {"project_id": self.beacon, "kind": "meeting"}
        for query in ({}, {"day": "undated"}, {"day": "2026-05-08"}, {"offset": 1}, {"offset": 100}):
            page = inbox_activity(self.root, limit=1, **scope, **query)
            self.assertEqual(page["scope"]["matched"], 4)
            self.assertEqual(page["undatedCount"], 1)
            self.assertEqual({row["sourceId"] for row in page["latestArrivals"]}, {left, right})
            self.assertEqual({row["sourceId"] for row in page["latestMeetings"]}, {earlier, undated})
            self.assertEqual(page["latestMeeting"], page["latestMeetings"][0])
            self.assertFalse(page["latestArrivalsTruncated"])
            self.assertFalse(page["latestMeetingsTruncated"])
        day = inbox_activity(self.root, **scope, day="undated")
        self.assertEqual(day["items"][0]["sourceId"], undated)
        self.assertNotIn("receivedAt", day["items"][0])
        recipes = inbox_activity(self.root, project_id=self.beacon, kind="recipe")
        self.assertIsNone(recipes["latestMeeting"])
        self.assertEqual(recipes["latestArrivals"][0]["sourceId"], recipe)

    def test_coverage_includes_disputed_missing_steps_and_direction_only(self):
        self.material("Маяк в заголовке", event=15)
        self.material("Напрямую", self.it, event=13)
        self.material("Другое направление", self.home)
        self.material("Вопрос", self.beacon, extra="\nУточнить решение.")
        self.material("Окно", self.beacon, extra="\nЕщё строка.", window=[1, 2])
        (self.root / "Inbox/Маяк.md").write_text("Транскрипция записи «Маяк» 18 мая 2026 г.")
        digest = self.material("Прервано", self.beacon, event=20)
        state = json.loads(self.state(digest).read_bytes())
        state["events"] = state["events"][:1]  # Intent only, no successful step.
        self.state(digest).write_text(json.dumps(state))
        for query, matched, unknown in (
            ({"project_id": self.beacon}, 2, 6), ({"direction": self.it}, 3, 5),
            ({"direction": self.perfume}, 0, 5),
        ):
            page = inbox_activity(self.root, **query)
            self.assertEqual((page["scope"]["matched"], page["scope"]["unknownCount"]), (matched, unknown))
            self.assertFalse(page["scope"]["complete"])
        self.assertEqual(inbox_activity(self.root, project_id=self.beacon)["latestMeeting"]["meetingDate"], "2026-05-06")
        self.assertIsNone(page["latestMeeting"])
        self.assertEqual(page["latestArrivals"], [])

    def test_corrupt_mismatched_moved_and_orphaned_sources_are_never_confirmed(self):
        digest = self.material("Несовпадение ID", self.beacon)
        state = json.loads(self.state(digest).read_bytes())
        state["events"][-2]["result"]["project"] = self.other
        self.state(digest).write_text(json.dumps(state))
        damaged = self.material("Нет оригинала", self.beacon)
        original = self.root / "Sources/Originals" / (damaged + ".md")
        original.write_text("Транскрипция записи «Новая дата» 30 мая 2026 г.")
        broken = self.material("Повреждён журнал", self.beacon)
        self.state(broken).write_text("{")
        orphan = self.material("Утрачена квитанция", self.beacon, stamp=None)
        (self.root / "Sources/Processed" / (orphan + ".md")).unlink()
        self.material("Перемещение", self.other)
        target = storage.find_record(self.root, self.other)
        target.write_text(target.read_text().replace(self.it, self.home, 1))
        for query in ({"direction": self.home}, {"direction": self.it}, {"project_id": self.beacon},
                      {"project_id": self.other}):
            page = inbox_activity(self.root, **query)
            self.assertEqual((page["total"], page["scope"]["unknownCount"], page["scope"]["staleCount"]), (0, 5, 2))
            self.assertFalse(page["scope"]["complete"])
        original.unlink()
        self.assertEqual(inbox_activity(self.root, direction=self.it)["scope"]["unknownCount"], 5)

    def test_legacy_journal_and_disputed_step_do_not_erase_a_valid_link(self):
        digest = self.material("Общая", self.home, self.it)
        state = json.loads(self.state(digest).read_bytes())
        state["events"][-2]["result"]["direction"] = self.perfume
        legacy = self.root / "Sources/Processed" / (digest + ".md")
        with legacy.open("a", encoding="utf-8") as output:
            for event in state["events"]:
                output.write(format_marker(BATCH_MARKER, event) + "\n")
        self.state(digest).unlink()
        for direction, count in ((self.home, 1), (self.it, 0), (self.perfume, 0)):
            scope = inbox_activity(self.root, direction=direction)["scope"]
            self.assertEqual((scope["matched"], scope["unknownCount"], scope["staleCount"]), (count, 1, 1))

    def test_loss_before_kind_filter_cannot_be_hidden_by_a_changed_heading_or_active_copy(self):
        valid = self.material("Исходник", self.beacon)
        digest = self.material("Без подсказки о виде", self.beacon, event=15)
        original = self.root / "Sources/Originals" / (digest + ".md")
        copy = self.root / "Inbox/Рецепт.md"
        copy.write_bytes(original.read_bytes())
        duplicate = original.with_suffix(".txt")
        for fault in ("duplicate", "changed", "missing", "no active copy"):
            with self.subTest(fault=fault):
                if fault == "duplicate":
                    duplicate.write_bytes(original.read_bytes())
                elif fault == "changed":
                    duplicate.unlink()
                    original.write_text("Рецепт")
                elif fault == "missing":
                    original.unlink()
                else:
                    copy.unlink()
                page = inbox_activity(self.root, kind="meeting", project_id=self.beacon)
                self.assertEqual(page["latestMeeting"]["sourceId"], valid)
                scope = page["scope"]
                self.assertEqual((scope["matched"], scope["unknownCount"], scope["unknownKindCount"]), (1, 1, 1))
                self.assertFalse(scope["complete"])
                self.assertNotIn(digest, json.dumps(page))

    def test_bulk_ties_are_bounded_and_every_id_is_reachable(self):
        ids = {self.material(f"Выпуск {n}", self.beacon, stamp=None if n % 4 == 0 else "2026-05-08T20:00:00+03:00")
               for n in range(12)}
        scope = {"project_id": self.beacon, "limit": 1}
        first = inbox_activity(self.root, **scope)
        for group, total in (("latestMeetings", 12), ("latestArrivals", 9)):
            self.assertEqual(first[group + "Total"], total)
            self.assertTrue(first[group + "Truncated"])
            self.assertEqual(len(first[group]), 3)
        self.assertIn("undated", first["latestTiesHint"])
        self.assertLess(len(json.dumps(first, ensure_ascii=False).encode()), 8500)
        reached = []
        for offset in range(first["total"]):
            days = inbox_activity(self.root, **scope, offset=offset)
            day = days["items"][0]
            for i in range(day["count"]):
                page = inbox_activity(self.root, **scope, day=day["day"] or "undated", offset=i)
                reached.append(page["items"][0]["sourceId"])
                self.assertEqual(page["truncated"], i + 1 < day["count"])
        self.assertCountEqual(ids, reached)

    def test_invalid_missing_ambiguous_or_mismatched_scope_is_an_error(self):
        for query in ({"project_id": self.it}, {"direction": self.beacon}, {"direction": " "}, {"project_id": ""},
                      {"project_id": "missing"}, {"direction": "missing"},
                      {"direction": self.home, "project_id": self.beacon}):
            with self.assertRaises(ValueError):
                inbox_activity(self.root, **query)
        self.material("Встреча", self.beacon)
        card = storage.find_record(self.root, self.beacon)
        (card.parent / "Копия.md").write_bytes(card.read_bytes())
        with self.assertRaises(ValueError):
            inbox_activity(self.root, project_id=self.beacon)
        summary = inbox_activity(self.root, direction=self.it)["scope"]
        self.assertEqual((summary["matched"], summary["unknownCount"], summary["staleCount"]), (0, 1, 1))

    def test_cli_mcp_and_http_share_scope_and_reject_silent_widening(self):
        self.material("Протокол", self.beacon)
        self.material("Общий максимум", self.home, event=21)
        query = {"direction": self.it, "project_id": self.beacon, "kind": "meeting", "day": "2026-05-08"}
        expected = inbox_activity(self.root, **query)
        cli = [sys.executable, "-m", "second_brain", "--vault", str(self.root), "overview"]
        for flag in ("--project", "--project-id"):
            raw = subprocess.check_output(cli + ["--arrivals", flag, self.beacon, "--kind", "meeting",
                                                 "--direction", self.it, "--day", query["day"]])
            self.assertEqual(json.loads(raw), expected)
        for args in (["--project", self.beacon], ["--arrivals", "--direction", ""], ["--arrivals", "--project", ""]):
            self.assertNotEqual(subprocess.run(cli + args, capture_output=True).returncode, 0)
        mcp = SecondBrainMCPServer(self.root)
        self.addCleanup(mcp.close)
        http = server(self.root, 0, mode="work")
        thread = Thread(target=http.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        conn = HTTPConnection("127.0.0.1", http.server_port)
        self.addCleanup(conn.close)

        def get(params):
            conn.request("GET", "/api/inbox/arrivals?" + urlencode(params))
            response = conn.getresponse()
            return response.status, json.load(response)

        self.assertEqual(get(query), (200, expected))
        valid = mcp.call_tool("vault_overview", {"mode": "arrivals", **query})
        self.assertEqual(valid["structuredContent"], expected)
        for bad in ({"direction_id": self.it}, {"project": self.beacon}, {"projectId": self.beacon},
                    {"project_id": ""}, {"project_id": None}, {"direction": ""}, {"direction": None},
                    {"direction": self.home, "project_id": self.beacon}):
            self.assertEqual(get(bad)[0], 400, bad)
            reply = mcp.call_tool("vault_overview", {"mode": "arrivals", **bad})
            self.assertTrue(reply["isError"], bad)
        self.assertEqual(get([("project_id", self.other), ("project_id", self.beacon)])[0], 400)
        self.assertTrue(mcp.call_tool("vault_overview", {"mode": "states", "project_id": self.beacon})["isError"])
