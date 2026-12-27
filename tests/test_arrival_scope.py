"""Scoped arrivals from synthetic Inbox reviews, including partial and lost evidence."""

from __future__ import annotations

from datetime import datetime
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from second_brain.core import state_store, storage
from second_brain.inbox.api import BATCH_MARKER, Batch, inbox_activity, record_arrival
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.people.api import format_marker
if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
    from .vault_test_helpers import create_card
else:
    from cli_test_helpers import run_cli, run_cli_json
    from vault_test_helpers import create_card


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
        return create_card(self.root, kind, title, direction=direction)

    def action(self, target, quote, *, line: int = 2):
        path = storage.find_record(self.root, target)
        card = state_store.apply_revision(self.root, storage.read_record(path))
        fields = {"line": line, "quote": quote, "rule_revision": None, "expected_revision": card["revision"]}
        if card["type"] == "direction":
            return {**fields, "kind": "direction_event", "direction": target}
        return {**fields, "kind": "project_event", "project": target, "direction": card["direction"]}

    def material(self, name: str, *targets: str, event: int = 6, stamp: str | None = "2026-05-08T10:00:00+03:00",
                 extra: str = "", window: list[int] | None = None, header: str | None = None,
                 kind: str | None = None) -> str:
        if header is None:
            header = f"Транскрипция записи «{name}» {event} мая 2026 г." if event else "Рецепт"
        quote = f"Согласован вариант {name}."
        prefix = f"---\nkind: {kind}\n---\n" if kind else ""
        offset = 3 if kind else 0
        body = f"{prefix}{header}\n{quote}{extra}".encode()
        digest = hashlib.sha256(body).hexdigest()
        path = "Inbox/" + name + ".md"
        (self.root / path).write_bytes(body)
        record_arrival(self.root, path, digest, received_at=datetime.fromisoformat(stamp or "2026-05-01T00:00:00+00:00"))
        actions = [{"kind": "context", "quote": f"kind: {kind}", "line": 2}] if kind else []
        actions.append({"kind": "context", "quote": header, "line": 1 + offset})
        actions.extend(self.action(t, quote, line=2 + offset) for t in targets)
        if not targets:
            actions.append({"kind": "context", "quote": quote, "line": 2 + offset})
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
        left = self.material("Запад", self.beacon, event=4, stamp="2026-05-08T23:15:00-04:00", kind="meeting")
        right = self.material("Восток", self.beacon, event=5, stamp="2026-05-09T06:15:00+03:00", kind="meeting")
        earlier = self.material("Утро", self.beacon, event=7, stamp="2026-05-09T10:00:00+09:00", kind="meeting")
        undated = self.material("Без поступления", self.beacon, event=7, stamp=None, kind="meeting")
        recipe = self.material("Рецепт", self.beacon, event=None, stamp="2026-05-10T09:00:00+00:00", kind="recipe")
        self.material("Вне проекта", self.other, event=14, stamp="2026-05-15T10:00:00+00:00", kind="meeting")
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
        valid = self.material("Исходник", self.beacon, kind="meeting")
        digest = self.material("Без подсказки о виде", self.beacon, event=15, kind="meeting")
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
                    original.write_text("---\nkind: recipe\n---\nРецепт")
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
        for flag in ("--project", "--project-id"):
            raw = run_cli_json(self.root, "overview", "--arrivals", flag, self.beacon, "--kind", "meeting",
                               "--direction", self.it, "--day", query["day"])
            self.assertEqual(raw, expected)
        for args in (["--project", self.beacon], ["--arrivals", "--direction", ""], ["--arrivals", "--project", ""]):
            self.assertNotEqual(run_cli(self.root, "overview", *args).returncode, 0)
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

    def test_materials_distinguish_receipt_event_and_historical_availability(self) -> None:
        # Receipt times tie across different local calendar days. Neither is latest by meeting date.
        west = self.material("Календарь", self.beacon, event=6, stamp="2026-05-08T23:15:00-04:00", kind="meeting")
        east = self.material("Показания", self.beacon, event=5, stamp="2026-05-09T06:15:00+03:00", kind="meeting")
        prior = self.material("Наблюдения", self.beacon, event=7, stamp="2026-05-09T10:00:00+09:00", kind="meeting")
        undated = self.material("Другое наблюдение", self.beacon, event=7, stamp=None, kind="meeting")
        other = self.material("Личная запись", self.home, event=8, stamp="2026-05-10T00:00:00+03:00", kind="meeting")
        query = {"materials": True, "as_of": "2026-05-09T03:14:59Z", "project_id": self.beacon}
        page = inbox_activity(self.root, **query)
        self.assertEqual((page["total"], page["undatedCount"], page["coverage"]["dayCount"]), (4, 1, 2))
        self.assertEqual(page["coverage"]["firstDay"], "2026-05-08")
        self.assertEqual(page["coverage"]["lastDay"], "2026-05-09")
        self.assertEqual(page["coverage"]["kinds"], {"meeting": 4})
        self.assertEqual([x["receivedByCutoff"] for x in page["items"]], [False, False, True, None])
        self.assertEqual([x["sourceId"] for x in page["items"][2:]], [prior, undated])
        self.assertEqual({x["sourceId"] for x in page["latestArrivals"]}, {west, east})
        self.assertEqual({x["sourceId"] for x in page["latestMeetings"]}, {prior, undated})
        self.assertNotIn(other, json.dumps(page))
        self.assertEqual(page["vaultArchive"]["originalIds"], 5)
        self.assertEqual(page["vaultArchive"]["withoutArrival"], 1)
        self.assertEqual(page["vaultArchive"]["withoutEitherRecord"], 0)
        for row in page["items"]:
            self.assertTrue(row["sourceAvailable"])
            self.assertEqual((row["meetingDateLine"], row["scopeLine"]), (4, 5))
            self.assertEqual(row["originalPath"], "Sources/Originals/" + row["sourceId"] + ".md")
            if row["sourceId"] != undated:
                self.assertEqual(row["dateSource"], "Sources/Arrivals/" + row["sourceId"] + ".md")
                self.assertEqual(row["dateBasis"], "capture")
        query["as_of"] = "2026-05-09T06:15:00+03:00"
        on_boundary = inbox_activity(self.root, day="2026-05-08", **query)
        self.assertTrue(on_boundary["items"][0]["receivedByCutoff"])
        self.assertEqual(on_boundary["total"], 1)
        self.assertEqual(on_boundary["coverage"], page["coverage"])
        self.assertEqual(on_boundary["latestArrivals"], page["latestArrivals"])
        empty_page = inbox_activity(self.root, offset=50, **query)
        self.assertEqual(empty_page["items"], [])
        self.assertFalse(empty_page["truncated"])
        self.assertEqual(empty_page["coverage"], page["coverage"])

    def test_receipt_rejects_invalid_offset_and_preserves_fractional_utc(self) -> None:
        digest = self.material("Календарь", self.beacon)
        path = self.root / "Sources/Arrivals" / (digest + ".md")
        original = path.read_text()
        query = {"materials": True, "as_of": "2026-05-08T10:00:00Z", "project_id": self.beacon}
        for before, after in (("+03:00", "+03:70"), ("08T10", "08Z10")):
            with self.subTest(after=after):
                path.write_text(original.replace(before, after))
                page = inbox_activity(self.root, **query)
                self.assertIsNone(page["items"][0]["receivedByCutoff"])
                self.assertIsNone(page["items"][0]["day"])
                self.assertEqual(page["undatedCount"], 1)
                ranged = inbox_activity(self.root, received_from="2026-05-08", **query)
                self.assertEqual((ranged["total"], ranged["selection"]["unknownCount"]), (0, 1))
        path.write_text(original.replace("+03:00", ".123456Z"))
        row = inbox_activity(self.root, **query)["items"][0]
        self.assertIs(row["receivedByCutoff"], False)
        self.assertEqual(row["receivedAt"], "2026-05-08T10:00:00.123456+00:00")

    def test_materials_follow_ids_across_three_directions_and_expose_queue_paths(self) -> None:
        targets = [(self.it, self.beacon), (self.home, self.home), (self.perfume, self.perfume)]
        for idx, (_, target) in enumerate(targets):
            self.material(f"Обзор {idx}", target, event=idx + 1, kind="meeting")
        for idx, (direction, _) in enumerate(targets):
            day = 10 + (idx + 1) % len(targets)
            latest = self.material(f"Обзор {idx}", targets[idx][1], event=day, kind="meeting")
            page = inbox_activity(self.root, materials=True, direction=direction)
            self.assertTrue(page["scope"]["complete"])
            self.assertEqual(page["coverage"]["count"], 2)
            self.assertEqual(page["latestMeeting"]["meetingDate"], f"2026-05-{day}")
            self.assertEqual(page["latestMeeting"]["sourceId"], latest)
        path = "Inbox/Письмо.txt"
        raw = b"---\nkind: thread\n---\nthread"
        (self.root / path).write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        record_arrival(self.root, path, digest, received_at=datetime.fromisoformat("2026-05-15T12:15:55+03:00"),
                       basis="folder")
        (self.root / "Inbox/Дубликат.md").write_bytes(raw)
        page = inbox_activity(self.root, materials=True)
        self.assertEqual(page["total"], 7)
        row = page["items"][0]
        self.assertEqual((row["path"], row["dateBasis"], row["sourceId"]), (path, "folder", digest))
        self.assertNotIn("receivedByCutoff", row)
        self.assertNotIn("originalPath", row)
        self.assertEqual(page["latestMeeting"]["meetingDate"], "2026-05-12")
        self.assertEqual(page["latestArrivals"][0]["sourceId"], digest)
        self.assertEqual(inbox_activity(self.root, materials=True, kind="thread")["items"], [row])

    def test_materials_distinguish_lost_original_and_unregistered_archive(self) -> None:
        digest = self.material("Запись", self.home, event=9)
        original = self.root / "Sources/Originals" / (digest + ".md")
        raw = original.read_bytes()
        orphan = self.material("Осиротевший", self.perfume, stamp=None)
        (self.root / "Sources/Processed" / (orphan + ".md")).unlink()
        archive = original.parent
        (archive / "Import").mkdir(exist_ok=True)
        (archive / "Import" / ("b" * 64 + ".md")).write_bytes(b"other")
        for fault in ("duplicate", "changed", "missing"):
            with self.subTest(fault=fault):
                if fault == "duplicate":
                    original.with_suffix(".txt").write_bytes(raw)
                elif fault == "changed":
                    original.with_suffix(".txt").unlink()
                    original.write_text("Транскрипция записи «Чужая» 20 мая 2026 г.")
                else:
                    original.unlink()
                page = inbox_activity(self.root, materials=True)
                self.assertEqual(page["vaultArchive"]["withoutEitherRecord"], 1)
                self.assertEqual(page["vaultArchive"]["originalIds"], 1 if fault == "missing" else 2)
                self.assertEqual(page["coverage"]["unavailableCount"], 1)
                self.assertIsNone(page["latestMeeting"])
                self.assertEqual(page["total"], 1)
                row = page["items"][0]
                self.assertEqual(row["sourceId"], digest)
                self.assertFalse(row["sourceAvailable"])
                self.assertNotIn("path", row)
                self.assertNotIn("originalPath", row)
                self.assertNotIn(orphan, json.dumps(page))
                scoped = inbox_activity(self.root, materials=True, direction=self.home)
                self.assertFalse(scoped["scope"]["complete"])
                self.assertEqual(scoped["total"], 0)

    def test_timeline_preserves_ids_and_maxima_across_budget_and_offsets(self) -> None:
        ids = {self.material(f"Высокая нагрузка на каталог {i}", self.other) for i in range(24)}
        seen = []
        offset = 0
        while True:
            page = inbox_activity(self.root, materials=True, project_id=self.other, limit=100, offset=offset)
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()), 8500)
            self.assertEqual((page["total"], page["latestArrivalsTotal"], page["latestMeetingsTotal"]), (24, 24, 24))
            self.assertTrue(page["latestMeetingsTruncated"])
            self.assertTrue(page["latestArrivalsTruncated"])
            seen.extend(x["sourceId"] for x in page["items"])
            if not page["truncated"]:
                break
            self.assertTrue(page["budgetTruncated"])
            self.assertGreater(page["nextOffset"], offset)
            offset = page["nextOffset"]
        self.assertCountEqual(seen, ids)
        self.assertEqual(inbox_activity(self.root, materials=True, limit=1)["nextOffset"], 1)

    def test_intersecting_ranges_refine_by_local_day_without_changing_population(self) -> None:
        west = self.material("К западному берегу", self.beacon, event=5, stamp="2026-05-08T23:15:00-04:00", kind="meeting")
        east = self.material("С востока", self.beacon, self.other, event=6, stamp="2026-05-09T06:15:00+03:00", kind="meeting")
        (self.root / "Inbox/повтор.md").write_bytes((self.root / "Sources/Originals" / (east + ".md")).read_bytes())
        self.material("Запоздалая запись", self.beacon, event=4, kind="meeting")
        self.material("Сосед", self.other, event=18, kind="meeting")
        self.material("Заметки", self.beacon, header="Переписка", kind="thread")
        self.material("Нет дня", self.beacon, event=5, stamp=None, kind="meeting")
        self.material("Нет события", self.beacon, header="Встреча", stamp="2026-05-09T18:00:00+03:00", kind="meeting")
        self.material("Без обеих дат", self.beacon, header="Транскрипция записи", stamp=None, kind="meeting")
        self.material("Вне интервала", self.beacon, event=7, stamp=None, kind="meeting")
        scope = {"direction": self.it, "project_id": self.beacon}
        query = {"kind": "meeting", **scope, "received_from": "2026-05-08", "received_to": "2026-05-09",
                 "meeting_from": "2026-05-05", "meeting_to": "2026-05-06"}
        first = inbox_activity(self.root, materials=True, as_of="2026-05-09T03:14:59Z", **query)
        self.assertEqual(first["selection"], {
            "filters": query, "total": 2, "unit": "sourceId", "kinds": {"meeting": 2}, "unknownCount": 3,
        })
        self.assertCountEqual([row["sourceId"] for row in first["items"]], [west, east])
        self.assertEqual([row["receivedByCutoff"] for row in first["items"]], [False, False])
        self.assertEqual(first["scope"]["matched"], 7)
        self.assertEqual(first["coverage"]["meetingsWithoutDate"], 2)
        self.assertEqual(first["latestMeeting"]["meetingDate"], "2026-05-07")
        refined = dict(first["selection"]["filters"], received_from="2026-05-09")
        second = inbox_activity(self.root, materials=True, **refined)
        self.assertEqual((second["total"], second["selection"]["unknownCount"]), (1, 3))
        self.assertEqual(second["items"][0]["sourceId"], east)
        for field in ("scope", "coverage", "vaultArchive", "latestArrivals", "latestMeetings"):
            self.assertEqual(first[field], second[field])
        mixed = inbox_activity(self.root, materials=True, received_to="2026-05-08", **scope)
        self.assertEqual(mixed["selection"]["kinds"], {"meeting": 2, "thread": 1})
        self.assertEqual(mixed["selection"]["unknownCount"], 3)
        undated = inbox_activity(self.root, materials=True, kind="meeting", day="undated", meeting_to="2026-05-06", **scope)
        self.assertEqual((undated["total"], undated["selection"]["unknownCount"]), (1, 1))

    def test_resume_uses_source_before_filters_and_never_assumes_full_day(self) -> None:
        query = {"materials": True, "project_id": self.beacon, "kind": "meeting", "resume": True}
        self.material("Соседний проект", self.other, header="Транскрипция записи 2 января 2027 г.",
                      stamp="2027-01-03T11:30:00+03:00", kind="meeting")
        empty = inbox_activity(self.root, **query)
        for key in ("ifComplete", "ifUnverified", "dayComplete", "sourceId", "meetingDateLine"):
            self.assertIsNone(empty["resume"][key])
        one = self.material("Первый", self.beacon, header="Транскрипция записи 31 мая 2026 г.",
                            stamp="2026-06-02T10:00:00+03:00", kind="meeting")
        single = inbox_activity(self.root, **query)
        self.assertTrue(single["scope"]["complete"])
        self.assertFalse(single["truncated"])
        self.assertEqual(single["resume"]["ifComplete"], "2026-06-01")
        self.assertIsNone(single["resume"]["dayComplete"])
        december = {self.material(f"Декабрь {i}", self.beacon, header="Транскрипция записи 31 декабря 2026 г.",
                                  stamp="2027-01-03T11:30:00+03:00", kind="meeting") for i in range(2)}
        page = inbox_activity(self.root, received_to="2026-01-01", **query)
        self.assertEqual((page["items"], page["total"], page["latestMeetingsTotal"]), ([], 0, 2))
        self.assertIn(page["resume"]["sourceId"], december)
        self.assertEqual(page["resume"]["sourceId"], page["latestMeeting"]["sourceId"])
        self.assertEqual(page["resume"]["meetingDateLine"], 4)
        self.assertEqual(page["resume"]["ifUnverified"], "2026-12-31")
        self.assertEqual(page["resume"]["ifComplete"], "2027-01-01")
        self.assertTrue(page["resume"]["checkDuplicates"])
        self.assertEqual(inbox_activity(self.root, **query)["nextOffset"], 1)
        for digest in december:
            (self.root / "Sources/Originals" / (digest + ".md")).unlink()
        partial = inbox_activity(self.root, **query)
        self.assertEqual(partial["scope"]["unknownCount"], 2)
        self.assertTrue(partial["resume"]["earlierGapsPossible"])
        self.assertEqual(partial["resume"]["sourceId"], one)
        (self.root / "Sources/Originals" / (one + ".md")).unlink()
        self.assertIsNone(inbox_activity(self.root, **query)["resume"]["ifUnverified"])

    def test_global_resume_warns_when_kind_filter_hides_a_lost_source(self) -> None:
        first = self.material("Альфа", self.beacon, event=2, kind="meeting")
        latest = self.material("Бета", self.beacon, event=6, kind="meeting")
        original = self.root / "Sources/Originals" / (first + ".md")
        query = {"materials": True, "kind": "meeting"}
        self.assertNotIn("earlierGapsPossible", inbox_activity(self.root, resume=True, **query)["resume"])
        for fault in ("changed", "missing"):
            with self.subTest(fault=fault):
                if fault == "changed":
                    original.write_text("---\nkind: recipe\n---\nРецепт")
                else:
                    original.unlink()
                page = inbox_activity(self.root, resume=True, **query)
                self.assertTrue(page["resume"]["earlierGapsPossible"])
                self.assertEqual(page["resume"]["sourceId"], latest)
                self.assertEqual(page["total"], 1)
                self.assertEqual(page["coverage"], inbox_activity(self.root, **query)["coverage"])

    def test_global_views_keep_classification_gaps_separate_from_missing_dates(self) -> None:
        ids = [self.material(title, self.beacon, kind="meeting") for title in ("Альфа", "Бета", "Гамма")]
        query = {"materials": True, "kind": "meeting"}
        full = inbox_activity(self.root, arrival_view="table", **query)
        self.assertNotIn("unclassifiedCount", full["coverage"])
        (self.root / "Sources/Originals" / (ids[0] + ".md")).unlink()
        (self.root / "Sources/Originals" / (ids[1] + ".md")).write_text("Другое")
        table = inbox_activity(self.root, arrival_view="table", **query)
        self.assertEqual((table["selection"]["total"], table["selection"]["unknownCount"]), (1, 0))
        for page in (table, inbox_activity(self.root, arrival_view="boundary", **query)):
            self.assertEqual(page["coverage"]["unclassifiedCount"], 2)
            self.assertEqual([row["sourceId"] for row in page["items"]], ids[2:])

    def test_selection_reaches_all_ties_under_utf8_budget(self) -> None:
        ids = {self.material(f"Оценка возможностей {n}", self.beacon, kind="meeting") for n in range(18)}
        filters = {"meeting_from": "2026-05-06", "kind": "meeting", "received_to": "2026-05-08",
                   "direction": self.it, "project_id": self.beacon}
        for limit in (1, 4, 100):
            reached = []
            while True:
                page = inbox_activity(self.root, materials=True, resume=True, limit=limit, offset=len(reached), **filters)
                self.assertLessEqual(len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()), 8500)
                self.assertEqual((page["total"], page["selection"]["total"], page["latestMeetingsTotal"]), (18, 18, 18))
                self.assertEqual(page["selection"]["filters"], filters)
                self.assertTrue(page["latestMeetingsTruncated"])
                self.assertIn("remove all date filters", page["latestTiesHint"])
                self.assertTrue(page["items"])
                reached.extend(r["sourceId"] for r in page["items"])
                if not page["truncated"]:
                    break
                self.assertEqual(page["nextOffset"], len(reached))
                if limit == 100:
                    self.assertTrue(page["budgetTruncated"])
            self.assertCountEqual(reached, ids)

    def test_range_validation_rejects_before_vault_access(self) -> None:
        with patch.object(storage, "vault_lock", side_effect=AssertionError("unexpected vault read")):
            for args in (
                {"received_from": "2026-05-03", "received_to": "2026-05-02"},
                {"meeting_from": "2026-05-03", "meeting_to": "2026-05-02"},
                {"meeting_from": "2026-05-03", "kind": "thread"}, {"meeting_to": "2026-05-03", "kind": None},
                {"day": "undated", "received_from": "2026-05-03"}, {"day": "2026-05-03", "received_to": "2026-05-03"},
                {"received_from": "2026-05-03", "materials": False}, {"received_to": "2026-02-29"},
                {"meeting_from": ""}, {"meeting_to": "20260503"}, {"resume": True, "kind": "thread"},
                {"resume": True, "materials": False}, {"resume": "yes"},
            ):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    inbox_activity(self.root, **{"materials": True, "kind": "meeting", **args})

    def test_materials_http_cli_and_mcp_cutoff_validation(self) -> None:
        self.material("Осмотр", self.home, kind="meeting")
        query = {"materials": True, "direction": self.home, "as_of": "2026-05-04T10:00:00+03:00"}
        expected = inbox_activity(self.root, **query)
        result = run_cli_json(self.root, "overview", "--arrivals", "--materials", "--direction", self.home,
                              "--as-of", query["as_of"])
        self.assertEqual(result, expected)
        for args in (["--materials"], ["--arrivals", "--as-of", query["as_of"]]):
            self.assertNotEqual(run_cli(self.root, "overview", *args).returncode, 0)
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

        def get(params: dict) -> tuple[int, dict]:
            conn.request("GET", "/api/inbox/arrivals?" + urlencode(params))
            response = conn.getresponse()
            return response.status, json.load(response)

        self.assertEqual(get({**query, "materials": "1"}), (200, expected))
        valid = mcp.call_tool("vault_overview", {"mode": "arrivals", **query})
        self.assertEqual(valid["structuredContent"], expected)
        self.assertTrue(mcp.call_tool("vault_overview", {"mode": "states", "materials": True})["isError"])
        for bad in ({"as_of": query["as_of"]}, {"materials": "yes"}, {"materials": None},
                    *({"materials": True, "as_of": t} for t in ("", "2026-05-03", "2026-05-03T11:00",
                                                                "2026-05-30T10:00+03:70", "2026-02-31T12:00Z"))):
            self.assertTrue(mcp.call_tool("vault_overview", {"mode": "arrivals", **bad})["isError"], bad)
            self.assertEqual(get({k: "true" if v is True else v for k, v in bad.items()})[0], 400, bad)

        ranges = dict(query, kind="meeting", resume=True, meeting_from="2026-05-06", meeting_to="2026-05-06",
                      received_from="2026-05-01", received_to="2026-05-08")
        flags = ["--arrivals", "--materials", "--resume", "--kind", "meeting", "--direction", self.home,
                 "--as-of", query["as_of"], "--meeting-from", "2026-05-06", "--meeting-to", "2026-05-06",
                 "--received-from", "2026-05-01", "--received-to", "2026-05-08"]
        limited = inbox_activity(self.root, **ranges)
        self.assertEqual(run_cli_json(self.root, "overview", *flags), limited)
        for bad_flags in (["--resume"], ["--meeting-to", "2026-05-08"], [*flags, "--day", "2026-05-08"]):
            self.assertNotEqual(run_cli(self.root, "overview", *bad_flags).returncode, 0)
        for lang in ("ru", "en"):
            client = SecondBrainMCPServer(self.root, lang=lang)
            self.addCleanup(client.close)
            params = {**ranges, "resume": "1", "materials": "true", "lang": lang}
            self.assertEqual(get(params), (200, limited))
            self.assertEqual(client.call_tool("vault_overview", {"mode": "arrivals", **ranges})["structuredContent"], limited)
            status, diagnostic = get({**params, "day": "undated"})
            self.assertEqual(status, 400)
            error = client.call_tool("vault_overview", {"mode": "arrivals", **ranges, "day": "undated"})
            self.assertTrue(error["isError"])
            self.assertIn(diagnostic["error"], error["content"][0]["text"])
            self.assertEqual(diagnostic["error"].isascii(), lang == "en")
        for option in ("meeting_from", "meeting_to", "received_from", "received_to", "resume"):
            self.assertTrue(mcp.call_tool("vault_overview", {"mode": "brief", option: ranges[option]})["isError"])
            self.assertTrue(mcp.call_tool("vault_overview", {"mode": "arrivals", **ranges, option: None})["isError"])
            self.assertEqual(get({**params, option: ""})[0], 400)

        self.material("Напрямую", self.home, stamp=None, kind="meeting")
        self.material("Вне направления", self.other, event=15, kind="meeting")
        for view in ("boundary", "table"):
            query = dict(materials=True, direction=self.home, kind="meeting", arrival_view=view)
            flags = ["--arrivals", "--materials", "--direction", self.home, "--kind", "meeting", "--arrival-view", view]
            if view == "table":
                query.update(received_from="2026-05-01")
                flags.extend(["--received-from", query["received_from"]])
            expected = inbox_activity(self.root, **query)
            self.assertEqual(expected["scope"]["matched"], 2)
            self.assertEqual(expected["items"][0]["scopeLine"], 5)
            self.assertEqual(run_cli_json(self.root, "overview", *flags), expected)
            for lang in ("ru", "en"):
                client = SecondBrainMCPServer(self.root, lang=lang)
                self.addCleanup(client.close)
                params = {**query, "materials": "true", "lang": lang}
                self.assertEqual(get(params), (200, expected))
                self.assertEqual(client.call_tool("vault_overview", {"mode": "arrivals", **query})["structuredContent"], expected)
                status, error = get({**params, "materials": "false"})
                self.assertEqual((status, error["error"].isascii()), (400, lang == "en"))
            for wrong in ({"mode": "brief", "arrival_view": view}, {"mode": "arrivals", **query, "arrival_view": None}):
                self.assertTrue(mcp.call_tool("vault_overview", wrong)["isError"])
