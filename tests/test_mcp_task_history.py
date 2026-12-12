"""MCP date history is distinct from task notes and from the current date fields."""

import json
from unittest.mock import patch

from second_brain import mcp_server
from second_brain.core import evidence, state_store, storage
from second_brain.planning.api import Deadlines, Gantt, Planning, Schedule

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class MCPTaskHistoryTests(MCPServerFixture):
    def setUp(self):
        super().setUp()
        server = mcp_server.SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.planning = Planning(self.root)
        self.task = self.planning.create_task("Проверить фото", due="2020-04-04")
        self.identifier = self.task["id"]
        self.path = self.root / self.task["path"]

    def change(self, field, value, **options):
        if field == "due":
            dates = Deadlines(self.root)
            preview = dates.preview(self.identifier, value)
            saved = dates.apply(self.identifier, value, preview["revision"])
        else:
            dates = Schedule(self.root)
            preview = dates.preview(self.identifier, field, value, actor="manual", **options)
            saved = dates.apply(self.identifier, field, value, preview["revision"], actor="manual", **options)
        self.assertEqual(preview["revision"], saved["change"]["revision"])
        return preview["revision"]

    def read(self, action="task_history", *, expect_error=False, **args):
        params = {"action": action, "task_id": self.identifier, **args}
        return self.call("plan_read", params, expect_error=expect_error)

    def test_return_to_same_due_and_clear_have_exact_page_cursors_and_stable_revisions(self):
        changes = ["2020-04-05", "2020-04-04", None] * 4
        revisions = [self.change("due", value) for value in changes]
        self.assertEqual(len(revisions), len(set(revisions)))
        self.change("forecast", "2020-05-01")
        path = state_store.state_path(self.root, "task", self.identifier)
        before = self.path.read_bytes(), path.read_bytes()
        seen = []
        while True:
            page = self.read(offset=len(seen), limit=7, max_chars=1000)
            self.assertLessEqual(len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()), 1000)
            self.assertEqual((page["field"], page["current"], page["total"], page["totalMatching"]),
                             ("due", None, len(changes), len(changes)))
            self.assertEqual(page["pageSize"], len(page["items"]))
            self.assertTrue(page["items"])
            for event in page["items"]:
                self.assertEqual(self.root / event["path"], path)
                self.assertEqual(event["domain"], "dueHistory")
                self.assertNotIn("line", event)
            seen.extend(page["items"])
            if not page["truncated"]:
                self.assertNotIn("nextOffset", page)
                break
            self.assertTrue(page["budgetTruncated"])
            self.assertEqual(page["nextOffset"], len(seen))
        self.assertEqual([e["revision"] for e in seen], revisions[::-1])
        self.assertEqual([e["after"] for e in seen], changes[::-1])
        self.assertEqual([e["before"] for e in seen], (["2020-04-04"] + changes[:-1])[::-1])
        self.assertEqual(self.read(field="due", compact=False)["items"], seen[:10])
        past_end = self.read(offset=500)
        self.assertFalse(past_end["truncated"])
        self.assertEqual(past_end["items"], [])
        self.assertNotIn("nextOffset", past_end)
        self.assertEqual(before, (self.path.read_bytes(), path.read_bytes()))

    def test_legacy_markdown_citation_keeps_its_identity_after_migration(self):
        revision = "a" * 64
        text = f"- Срок: без срока → 2020-04-04 <!-- brain-due:{revision} -->"
        self.path.write_text(self.path.read_text() + "\n" + text + "\n")
        event, = self.read()["items"]
        self.assertEqual((event["path"], event["revision"]), (self.task["path"], revision))
        self.assertEqual(self.path.read_text().splitlines()[event["line"] - 1], text)
        self.change("due", "2020-04-05")
        migrated = self.read(offset=1)["items"][0]
        self.assertEqual(migrated["revision"], revision)
        self.assertEqual(migrated["domain"], "dueHistory")
        self.assertNotIn("line", migrated)

    def test_filter_before_paging_and_resolve_only_selected_sources(self):
        quote = "Проверка завершена 6 апреля 2020 года."
        note = storage.create(self.root, "note", "Сверка", body=quote)
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        first = self.change("forecast", "2020-04-08", sources=[source])
        done = self.change("completed", "2020-04-06", sources=[source])
        second = self.change("forecast", None, sources=[source])
        with patch("second_brain.planning.schedule.resolve_source", wraps=evidence.resolve_source) as resolve:
            page = self.read(field="forecast", limit=1, offset=1)
            self.assertEqual(resolve.call_count, 1)
        event, = page["items"]
        self.assertEqual((page["total"], event["revision"], event["domain"]), (2, first, "scheduleHistory"))
        self.assertNotIn("line", event)
        self.assertNotIn("requestHash", event)
        ref, = event["sources"]
        self.assertEqual((ref["path"], ref["line"], ref["quote"]), (source["path"], source["line"], quote))
        self.assertEqual(self.read(field="forecast", limit=1)["items"][0]["revision"], second)
        self.assertEqual(self.read(field="completed")["items"][0]["revision"], done)
        self.assertEqual(self.read()["items"], [])
        note.write_text(note.read_text().replace(quote, "Текст изменился."))
        unavailable, = self.read(field="completed")["items"][0]["sources"]
        self.assertTrue(unavailable["unavailable"])
        self.assertEqual(unavailable["quote"], quote)
        self.assertNotIn("href", unavailable)

    def test_task_show_counts_are_not_limited_to_previews_or_mixed_with_journal(self):
        initial = self.read("task_show")
        self.assertEqual((initial["dueHistoryTotal"], initial["scheduleHistoryTotal"]), (0, 0))
        Gantt(self.root).edit({"id": self.identifier, "revision": initial["revision"], "field": "brief",
                               "actor": "manual", "text": "Материалы для сверки собраны."})
        due = [self.change("due", f"2020-05-{day}") for day in range(10, 22)]
        forecast = [self.change("forecast", f"2020-06-{day}") for day in range(10, 20)]
        for compact, n in [(True, 5), (False, 8)]:
            detail = self.read("task_show", compact=compact, history=True)
            self.assertEqual((detail["dueHistoryTotal"], detail["scheduleHistoryTotal"]), (len(due), len(forecast)))
            self.assertEqual([e["revision"] for e in detail["dueHistory"]], due[::-1][:n])
            self.assertEqual([e["revision"] for e in detail["scheduleHistory"]], forecast[::-1][:n])
            for event in detail["dueHistory"] + detail["scheduleHistory"]:
                self.assertNotIn("line", event)
            hint = detail["historyHint"]
            self.assertEqual(self.call(hint["tool"], hint["arguments"])["total"], len(due))
            if not compact:
                self.assertEqual(detail["historyTotal"], 1)
                self.assertEqual(detail["history"][0]["field"], "brief")
        manual = self.read("task_show", manual=True, history=True, field="forecast")
        self.assertEqual(manual["historyHint"]["arguments"]["field"], "forecast")
        self.assertEqual(manual["dueHistoryTotal"], len(due))
        small = self.read("task_show", max_chars=1000)
        self.assertEqual((small["dueHistoryTotal"], small["scheduleHistoryTotal"]), (len(due), len(forecast)))

    def test_old_schedule_reader_keeps_combined_stream_and_source_paths(self):
        due = self.change("due", None)
        forecast = self.change("forecast", "2020-04-03")
        done = self.change("completed", "2020-04-06", reason="Сверка завершена.")
        for field in (None, "due", "forecast", "completed"):
            args = {"action": "schedule", "id": self.identifier, "history": True}
            if field:
                args["field"] = field
            page = self.call("task_manage", args)
            rows = page["items"]
            self.assertEqual([row["revision"] for row in rows], [due] if field == "due" else [done, forecast])
            self.assertTrue(all("line" not in row and row["path"].endswith(".json") for row in rows))

    def test_invalid_queries_and_oversize_event_never_write_or_drop_evidence(self):
        reason = ("Перенос заседания. " * 28).strip()
        self.change("forecast", "2020-05-04", reason=reason)
        state = state_store.state_path(self.root, "task", self.identifier)
        before = self.path.read_bytes(), state.read_bytes()
        for options in ({"field": "start"}, {"field": ""}, {"limit": 101}, {"limit": True},
                        {"offset": -1}, {"offset": "1"}, {"max_chars": 999}, {"max_chars": 40001},
                        {"value": None}, {"revision": "b" * 64}, {"id": "other"}):
            with self.subTest(options=options):
                self.read(expect_error=True, **options)
        error = self.read(field="forecast", max_chars=1000, expect_error=True)
        self.assertIn("max_chars", error)
        self.assertEqual(self.read(field="forecast", max_chars=5000)["items"][0]["reason"], reason)
        self.assertEqual(before, (self.path.read_bytes(), state.read_bytes()))

    def test_plan_view_page_size_and_matching_total_across_directions(self):
        plan = self.planning.create_plan("План недели")
        for title in ("ИТ-проекты", "Личное", "Парфюмерия"):
            direction = storage.read_record(storage.create(self.root, "direction", title))
            task = self.planning.create_task(title + " — сверить сроки", direction=direction["id"])
            self.planning.add_task(plan["id"], task["id"])
            self.identifier = task["id"]
            self.change("due", "2020-05-04")
            self.assertEqual(self.read()["total"], 1)
        for compact in (True, False):
            params = {"action": "view", "plan_id": plan["id"], "compact": compact, "limit": 2}
            page = self.call("plan_read", params)
            self.assertEqual((page["pageSize"], page["total"], page["itemsTotal"], page["totalMatching"]),
                             (2, 2, 3, 3))
            tail = self.call("plan_read", {**params, "offset": page["nextOffset"]})
            self.assertEqual((tail["pageSize"], tail["totalMatching"]), (1, 3))
