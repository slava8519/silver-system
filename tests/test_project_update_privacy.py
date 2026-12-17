"""Saved stream cards must consult current permissions on reads and write responses."""

from __future__ import annotations

from hashlib import sha256
from unittest.mock import patch

from second_brain.core import storage
from second_brain.inbox.api import Batch
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.people.api import People
from second_brain.planning.api import Cycles, Planning
from second_brain.project_records.api import read_updates, write_update
from second_brain.vault.api import Workspace

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class ProjectUpdatePrivacyTests(MCPServerFixture):
    day = "2026-03-10"
    quote = f"{day}. СкрытаяПартия принята."

    def setUp(self):
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.direction = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        self.project = storage.read_record(storage.create(self.root, "project", "Выпуск", direction=self.direction))["id"]
        self.raw = self.quote.encode()
        self.digest = sha256(self.raw).hexdigest()
        path = f"Sources/Originals/{self.digest}.txt"
        (self.root / path).write_bytes(self.raw)
        source = dict(path=path, line=1, quote=self.quote)
        row = read_updates(self.root, self.project)
        for field in ("brief", "desk", "event"):
            row = write_update(self.root, self.project, field=field, text=self.quote, sources=[source],
                               revision=row["revision"], date=self.day if field == "event" else None)
        self.assertIn(self.quote, str(row))
        self.revision = row["revision"]

    def check_hidden(self):
        record = self.call("record_get", dict(id=self.project))
        self.assertNotIn("СкрытаяПартия", str(record))
        self.assertTrue(record["restricted"])
        self.assertNotIn("СкрытаяПартия", str(self.call("record_get", dict(id=self.project, brief=True))))
        card = Workspace(self.root).get_record(self.project)
        self.assertNotIn("СкрытаяПартия", str(card))
        self.assertEqual(card["body"], record["body"])
        raw = (self.root / card["path"]).read_text()
        self.assertEqual(len(card["raw"].splitlines()), len(raw.splitlines()))
        self.assertEqual(len(card["body"].splitlines()), len(raw.splitlines()) - card["body_start"] + 1)
        for compact in (True, False):
            row = self.call("project_updates", dict(action="read", id=self.project, compact=compact))
            self.assertNotIn("СкрытаяПартия", str(row))
            self.assertEqual(row["revision"], self.revision)
            for item in (row["events"][0], row["brief"], row["desk"][0]):
                self.assertEqual(item["text"], "[…]")
                self.assertFalse(item["sources"][0]["available"])
                self.assertNotIn("quote", item["sources"][0])
        public = "Доставка согласована."
        note = storage.create(self.root, "note", "Склад", public, direction=self.direction)
        source = dict(path=note.relative_to(self.root).as_posix(), line=storage.read_record(note)["body_start"], quote=public)
        written = self.call("project_updates", dict(action="write", id=self.project, revision=self.revision,
                                                     field="event", text=public, sources=[source], compact=False))
        self.assertNotIn("СкрытаяПартия", str(written))
        self.assertIn(public, str(written))

    def test_new_private_fact_without_receipt(self):
        private = dict(visibility="personal", sourceId=self.digest, line=1, quote=self.quote)
        with patch.object(People, "fact_cards", return_value=[(None, {}, [private])]):
            self.check_hidden()
        self.assertIn(self.quote, str(read_updates(self.root, self.project)))

    def test_masked_form_roundtrip_does_not_replace_private_lines_or_hide_unrelated_notes(self):
        note = storage.read_record(storage.create(self.root, "note", "Справка", self.quote))
        private = dict(visibility="personal", sourceId=self.digest, line=1, quote=self.quote)
        with patch.object(People, "fact_cards", return_value=[(None, {}, [private])]):
            self.assertIn(self.quote, str(self.call("record_get", dict(id=note["id"]))))
            card = self.call("record_get", dict(id=self.project))
            path = self.root / card["path"]
            initial = path.read_bytes()
            edit = dict(action="edit", id=self.project, revision=self.revision)
            self.call("record_write", dict(edit, body=card["body"].replace("[…]", "замена", 1)), expect_error=True)
            self.assertEqual(path.read_bytes(), initial)
            self.call("record_write", dict(edit, body=card["body"], title="Другое название"))
            current = storage.read_record(path)
            self.assertEqual(current["title"], "Другое название")
            self.assertEqual(current["body"].count(self.quote), 3)
            self.assertNotIn("[…]", current["body"])
            web = Workspace(self.root)
            visible = web.get_record(self.project)
            changed = web.edit_record(dict(id=self.project, revision=visible["revision"],
                                           body=visible["body"] + "\n## Заметки\n\nНовая строка.\n"))
            self.assertNotIn("СкрытаяПартия", str(changed))
            self.assertIn("Новая строка.", changed["body"])
            self.assertEqual(storage.read_record(path)["body"].count(self.quote), 3)
        with self.assertRaises(storage.ConflictError):
            web.edit_record(dict(id=self.project, revision=changed["revision"], body=changed["body"]))
        self.assertEqual(storage.read_record(path)["body"].count(self.quote), 3)

    def test_other_brief_paragraph_keeps_only_its_own_text(self):
        path = storage.find_record(self.root, self.project)
        path.write_text(path.read_text().replace("## Коротко", "## Коротко\n\nНезависимый итог."))
        private = dict(visibility="personal", sourceId=self.digest, line=1, quote=self.quote)
        with patch.object(People, "fact_cards", return_value=[(None, {}, [private])]):
            card = Workspace(self.root).get_record(self.project)
            self.assertNotIn("СкрытаяПартия", str(card))
            self.assertIn("Независимый итог.", card["projectUpdates"]["brief"]["text"])

    def test_manual_close_must_not_copy_a_restricted_desk_text(self):
        desk, = read_updates(self.root, self.project)["desk"]
        request = dict(action="close_desk", id=self.project, revision=self.revision, actor="manual", entry_id=desk["entryId"])
        private = dict(visibility="personal", sourceId=self.digest, line=1, quote=self.quote)
        with patch.object(People, "fact_cards", return_value=[(None, {}, [private])]):
            error = self.call("project_updates", request, expect_error=True)
            self.assertNotIn("СкрытаяПартия", error)
            self.assertEqual(read_updates(self.root, self.project)["revision"], self.revision)
            closed = self.call("project_updates", dict(request, resolution="Решение владельца."))
            self.assertNotIn("СкрытаяПартия", str(closed))
            self.assertIn("Решение владельца.", str(closed))

    def test_receipt_restricted_after_closure(self):
        planning = Planning(self.root)
        plan = planning.create_plan("Поставка")["id"]
        task = planning.create_task("Получить", project=self.project)["id"]
        planning.add_task(plan, task)
        cycles = Cycles(self.root)
        cycles.close(plan, cycles.preview(plan)["revision"])
        weekly = dict(action="weekly_review", plan_id=plan, start=self.day, end=self.day, timezone="UTC")
        self.assertIn(self.quote, str(self.call("report_read", weekly)))
        incoming = "Inbox/Протокол.txt"
        (self.root / incoming).write_bytes(self.raw)
        Batch(self.root).apply(dict(path=incoming, revision=self.digest,
                                    actions=[dict(kind="context", line=1, quote=self.quote, personal=True)]))
        self.check_hidden()
        self.assertNotIn("СкрытаяПартия", str(self.call("report_read", weekly)))

    def test_secondary_private_source_hides_direction_suggestions_and_chunk_briefs(self):
        public = "Выбрали образец."
        note = storage.create(self.root, "note", "Склад", public, direction=self.direction)
        sources = [dict(path=note.relative_to(self.root).as_posix(), line=storage.read_record(note)["body_start"], quote=public),
                   dict(path=f"Sources/Originals/{self.digest}.txt", line=1, quote=self.quote)]
        for field in ("desk", "brief", "event"):
            write_update(self.root, self.direction, field=field, text="Пилот СкрытаяПартия.", sources=sources,
                         revision=read_updates(self.root, self.direction)["revision"],
                         date=self.day if field == "event" else None)
        capture = self.call("inbox_manage", dict(action="capture_text", title="Обзор", text="Парфюмерия. Выпуск."))
        requests = [("vault_overview", dict(mode="states", direction=self.direction)),
                    ("plan_read", dict(action="work_suggestions")),
                    ("inbox_read", dict(action="prepare_chunk", path=capture["path"]))]
        for tool, args in requests:
            self.assertIn("СкрытаяПартия", str(self.call(tool, args)), tool)
        private = dict(visibility="personal", sourceId=self.digest, line=1, quote=self.quote)
        with patch.object(People, "fact_cards", return_value=[(None, {}, [private])]):
            for tool, args in requests:
                self.assertNotIn("СкрытаяПартия", str(self.call(tool, args)), tool)
