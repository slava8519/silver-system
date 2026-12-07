"""Wave 3 tests: Pure-CommonMark editable feeds across Directions, Projects, Tasks/Gantt, and People."""

from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from second_brain.core import (
    state_store,
    storage,
)
from second_brain.vault import api as lifecycle
from second_brain.vault import api as vault_check
from second_brain.inbox.api import Inbox
from second_brain.people import api as people_api
from second_brain.people.api import People
from second_brain.planning.api import Gantt, Planning
from second_brain.projects import api as project_updates


class Wave3PureCommonMarkFeedsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = storage.initialize(Path(self.tmp.name))
        self.dir_it_path = storage.create(self.root, "direction", "ИТ-проекты")
        self.dir_it = storage.read_record(self.dir_it_path)["id"]
        self.dir_personal_path = storage.create(self.root, "direction", "Личное")
        self.dir_personal = storage.read_record(self.dir_personal_path)["id"]
        self.dir_perfume_path = storage.create(self.root, "direction", "Парфюмерия")
        self.dir_perfume = storage.read_record(self.dir_perfume_path)["id"]

    def _note_source(self, title: str, line_text: str, direction: str) -> tuple[Path, dict]:
        path = storage.create(self.root, "note", title, body=line_text + "\n", direction=direction)
        rec = storage.read_record(path)
        return path, {
            "path": path.relative_to(self.root).as_posix(),
            "line": rec["body_start"],
            "quote": line_text,
        }

    def test_zero_html_comments_across_three_directions_and_obsidian_pass2_manual_edits(self):
        # 1. Direction (Perfumery) & Project (IT): brief, desk, event -> zero HTML comments
        note_perf, src_perf = self._note_source("Заметки кедр", "2026-12-01 Согласовали формулу зимнего кедра.", self.dir_perfume)
        d_rec = state_store.apply_revision(self.root, storage.read_record(self.dir_perfume_path))
        u = project_updates.write_update(
            self.root, self.dir_perfume, field="brief", text="Готовим партию зимнего кедра.",
            sources=[src_perf], revision=d_rec["revision"],
        )
        u = project_updates.write_update(
            self.root, self.dir_perfume, field="desk", text="Согласовать формулу кедра.",
            date="2026-12-01", sources=[src_perf], revision=u["revision"],
        )
        u = project_updates.write_update(
            self.root, self.dir_perfume, field="event", text="Утвердили базовый состав кедра.",
            date="2026-12-01", sources=[src_perf], revision=u["revision"],
        )
        self.assertNotIn("<!--", self.dir_perfume_path.read_text(encoding="utf-8"))

        # Simulate Obsidian manual edit of desk bullet wording while keeping its source link (§9.5 #2).
        raw_dir = self.dir_perfume_path.read_text(encoding="utf-8")
        self.dir_perfume_path.write_text(
            raw_dir.replace("- Согласовать формулу кедра.", "- Уточнить концентрацию зимнего кедра вручную."),
            encoding="utf-8",
        )
        after_edit = project_updates.read_updates(self.root, self.dir_perfume)
        desk_item = after_edit["desk"][0]
        self.assertEqual(desk_item["text"], "Уточнить концентрацию зимнего кедра вручную.")
        self.assertTrue(desk_item["manual"])
        self.assertEqual(desk_item["author"], "manual")
        self.assertEqual(len(desk_item["sources"]), 1)
        self.assertTrue(desk_item["sources"][0]["available"])
        self.assertEqual(desk_item["sources"][0]["quote"], src_perf["quote"])

        # 2. IT Project + Task Gantt: brief & latest -> zero HTML comments + Pass 2 edit
        proj_path = storage.create(self.root, "project", "Биллинг", direction=self.dir_it)
        proj_id = storage.read_record(proj_path)["id"]
        note_it, src_it = self._note_source("Протокол релиза", "2026-12-02 Выкатили сборку на стенд.", self.dir_it)
        planning = Planning(self.root)
        task = planning.create_task("Проверить биллинг", project=proj_id)
        gantt = Gantt(self.root)
        detail = gantt.edit({
            "id": task["id"], "revision": task["revision"], "actor": "ai",
            "field": "brief", "text": "Проверка на стенде идёт по плану.", "sources": [src_it],
        })
        detail = gantt.edit({
            "id": task["id"], "revision": detail["revision"], "actor": "ai",
            "field": "latest", "text": "Сборка развёрнута на стенде.", "date": "2026-12-02", "sources": [src_it],
        })
        task_path = self.root / task["path"]
        self.assertNotIn("<!--", task_path.read_text(encoding="utf-8"))
        ev_id = detail["latest"][0]["id"]

        # Manual Obsidian edit of task latest event keeping its footer link -> Pass 2 preserves id & sources!
        task_path.write_text(
            task_path.read_text(encoding="utf-8").replace("Сборка развёрнута на стенде.", "Сборка проверена владельцем."),
            encoding="utf-8",
        )
        edited_task = gantt.detail(task["id"])
        self.assertEqual(edited_task["latest"][0]["id"], ev_id)
        self.assertTrue(edited_task["latest"][0]["manual"])
        self.assertEqual(len(edited_task["latest"][0]["sources"]), 1)

        # 3. Personal direction + People card: shared & personal facts -> zero HTML comments
        inbox = Inbox(self.root)
        raw_in = "Ольга ведёт расписание семьи.\nОльга предпочитает звонки утром.\n"
        (self.root / "Inbox/Семья.txt").write_text(raw_in, encoding="utf-8")
        p_res = inbox.process({
            "path": "Inbox/Семья.txt",
            "revision": hashlib.sha256(raw_in.encode("utf-8")).hexdigest(),
            "person": {"name": "Ольга", "new": True},
            "facts": [
                {"kind": "role", "direction": self.dir_personal, "visibility": "shared", "line": 1,
                 "text": "Ольга ведёт расписание семьи."},
                {"kind": "observation", "direction": self.dir_personal, "visibility": "personal", "line": 2,
                 "text": "Ольга предпочитает звонки утром."},
            ],
        })
        person_path = self.root / p_res["person"]["path"]
        self.assertNotIn("<!--", person_path.read_text(encoding="utf-8"))
        self.assertIn("## Общие факты", person_path.read_text(encoding="utf-8"))
        self.assertIn("## Личные наблюдения", person_path.read_text(encoding="utf-8"))

        # Obsidian edit on People card -> refresh_people records observed version in JSON without mutating .md!
        person_path.write_text(
            person_path.read_text(encoding="utf-8").replace("> Ольга ведёт расписание семьи.", "> Ольга координирует календарь."),
            encoding="utf-8",
        )
        before_refresh_md = person_path.read_bytes()
        with storage.write_lock(self.root):
            ref = people_api.refresh_people(self.root)
        self.assertEqual(ref["historyAdded"], 1)
        self.assertEqual(person_path.read_bytes(), before_refresh_md)
        self.assertNotIn("<!--", person_path.read_text(encoding="utf-8"))
        self.assertNotIn("Было", person_path.read_text(encoding="utf-8"))
        detail_p = People(self.root).detail(p_res["personId"])
        self.assertEqual(detail_p["facts"][0]["text"], "Ольга координирует календарь.")
        self.assertFalse(detail_p["facts"][0]["editedInFile"])
        self.assertEqual(detail_p["facts"][0]["history"], [{"action": "imported", "text": "Ольга ведёт расписание семьи."}])

        # 4. Renaming cited note keeps untouched AI entries on Pass 1 (manual stays False!)
        note_rec = storage.read_record(note_it)
        lifecycle.rename_record(self.root, note_rec["id"], note_rec["revision"], "Протокол релиза v2")
        re_read_task = gantt.detail(task["id"])
        self.assertFalse(re_read_task["brief"]["manual"])
        self.assertEqual(re_read_task["brief"]["author"], "ai")
        self.assertEqual(re_read_task["brief"]["sources"][0]["path"], "Notes/Протокол релиза v2.md")

        # 5. Full vault_check is clean!
        self.assertEqual(vault_check.check_vault(self.root)["status"], "ok")


if __name__ == "__main__":
    unittest.main()
