import json
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.vault import api as history_archive
from second_brain.projects import project_updates
from second_brain.search import api as search, search_index
from second_brain.search.api import WorkspaceQuery


class HistorySearchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.reader = WorkspaceQuery(self.root)

    def cli(self, *args):
        command = [sys.executable, "-m", "second_brain", "--vault", str(self.root), *args]
        return json.loads(subprocess.check_output(command, text=True))

    def test_current_and_historical_status_use_separate_sources_even_without_index(self):
        for title, area in (("Релиз", "Работа"), ("Переезд", "Личное"), ("Формула", "Парфюмерия")):
            direction = storage.read_record(storage.create(self.root, "direction", area))["id"]
            file = storage.create(self.root, "project", title, direction=direction, status="утверждён",
                                  body="## История статусов\n### Снимок\nНоситель — прежний сапфир.\n\n"
                                       "## Текущий статус\nНоситель — новый янтарь.\n"
                                       "```md\n## История статусов\n```\nМатериал обсидиан.\n"
                                       "## Журнал\n- Отправлен берилл.\n")
            identifier = storage.read_record(file)["id"]
            for archived, wanted in ((False, "янтарь"), (True, "сапфир")):
                for idx in (False, True):
                    if idx:
                        search.rebuild(self.root)
                    item, = search.unified_search(self.root, "носитель", direction=direction, history=archived, limit=1)
                    self.assertIn(wanted, item["text"])
                    self.assertEqual(file.read_text().splitlines()[item["start"] - 1], item["text"])
                    from second_brain.core.citations import line_ref
                    self.assertEqual(self.reader.open_citation({"id": identifier, "line": item["start"],
                                                               "ref": line_ref(item["text"])})[1]["start"], item["start"])
                self.assertIn(wanted, search.search(self.root, "носитель", record_id=identifier, history=archived)[0]["text"])
            self.assertEqual(search.search(self.root, "берилл", record_id=identifier), [])
            self.assertTrue(search.search(self.root, "обсидиан", record_id=identifier))
            self.assertEqual(search.search(self.root, "обсидиан", record_id=identifier, history=True), [])
            self.assertIn("утверждён", search.search(self.root, "утверждён", record_id=identifier)[0]["text"])
        self.assertFalse(self.cli("search", "сапфир"))
        self.assertTrue(self.cli("search", "сапфир", "--history"))
        self.assertTrue(self.cli("search", "сапфир", "--history", "--brief")["items"])
        note = storage.create(self.root, "note", "Учебник", body="## История парфюмерии\nРецептура помандера.")
        self.assertEqual(search.search(self.root, "помандер")[0]["path"], note.relative_to(self.root).as_posix())

    def test_old_summary_is_citable_only_as_history_and_cache_upgrades(self):
        from second_brain.core import state_store
        from second_brain.core.citations import line_ref
        path = storage.create(self.root, "project", "Склад")
        card = storage.read_record(path)
        first = project_updates.write_update(self.root, card["id"], field="brief", text="Выбран циркон.",
                                             revision=card["revision"], actor="manual")
        search.rebuild(self.root)
        with closing(sqlite3.connect(self.root / ".second-brain/search.sqlite3")) as db:
            db.execute("PRAGMA user_version=6")
        project_updates.write_update(self.root, card["id"], field="brief", text="Выбран опал.",
                                     revision=first["revision"], actor="manual")
        self.assertFalse(search.search(self.root, "циркон"))
        self.assertNotIn("## История сводки проекта", path.read_text(encoding="utf-8"))
        saved_hist = state_store.read_state(self.root, "project", card["id"])["briefHistory"]
        self.assertEqual(saved_hist[-1]["before"]["text"], "Выбран циркон.")
        self.assertEqual(saved_hist[-1]["after"], "Выбран опал.")
        # Legacy Markdown brief-change comments remain searchable only as history and citable.
        legacy_change = {"before": {"text": "Выбран агат.", "author": "manual", "sources": [], "date": None},
                         "after": "Выбран опал.", "actor": "manual", "updated": "2026-11-20T10:00:00+00:00"}
        path.write_text(
            path.read_text(encoding="utf-8")
            + "\n## История сводки проекта\n"
            + project_updates.HISTORY_MARKER + storage.comment_json(legacy_change) + " -->\n",
            encoding="utf-8",
        )
        self.assertFalse(search.search(self.root, "агат"))
        hit, = search.search(self.root, "агат", history=True)
        self.assertEqual(hit["text"], "Выбран агат.")
        raw_line = search.fragment(self.root, hit["path"], hit["start"], hit["end"])
        self.assertIn(hit["text"], raw_line)
        _, opened = self.reader.open_citation({"id": card["id"], "line": hit["start"], "ref": line_ref(raw_line)})
        self.assertEqual(opened["start"], hit["start"])
        with closing(sqlite3.connect(self.root / ".second-brain/search.sqlite3")) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], search_index._VERSION)

    def test_setext_sections_and_fenced_or_commented_examples(self):
        path = storage.create(self.root, "note", "Рецепт",
                              body="Архив\n-----\nЗаменён малахит.\n\n"
                                   "Решения\n=======\nУтверждён селенит.\n\n"
                                   "<!--\n## История статусов\n-->\nДобавлен авантюрин.\n\n"
                                   "```\n## Архив\n```\nНайден нефрит.")
        for word, archived in (("малахит", True), ("селенит", False), ("авантюрин", False), ("нефрит", False)):
            with self.subTest(word=word):
                self.assertEqual(len(search.search(self.root, word, history=archived)), 1)
                self.assertEqual(search.search(self.root, word, history=not archived), [])
                item, = search.unified_search(self.root, word, history=archived)
                self.assertIn(word, path.read_text().splitlines()[item["start"] - 1])

    def test_setext_heading_excludes_table_bodies_and_list_continuations(self):
        from second_brain.core.markdown_sections import headings

        lines = ["| Поле | Проба |", "| --- | --- |", "| `1|2` | [[Тема|Итог]] |", "---", "",
                 "- Задание", "  продолжение", "  ---", "", "```", "Пример", "===", "```", "",
                 "Итог", "проверки", "---", "## Следующий шаг"]
        self.assertEqual(headings(lines), {14: (2, "Итог проверки", 17), 17: (2, "Следующий шаг", 18)})

    def test_quarterly_archive_is_searchable_only_while_owned_and_tracks_edits(self):
        area = storage.read_record(storage.create(self.root, "direction", "Лаборатория"))["id"]
        path = storage.create(self.root, "project", "Пуск", body="## Журнал\n- 2025-12-01 Осмотрен кианит.\n",
                              direction=area)
        card = storage.read_record(path)
        search.rebuild(self.root)
        options = {"as_of": "2026-11-28", "keep_days": 60, "min_kept": 0}
        preview = history_archive.rotate(self.root, card["id"], **options)
        applied = history_archive.rotate(self.root, card["id"], apply=preview["revision"], **options)
        archived = applied["archives"][0]["path"]
        self.assertFalse(search.search(self.root, "кианит"))
        hit, = search.search(self.root, "кианит", history=True, record_id=card["id"])
        self.assertEqual(hit["path"], archived)
        self.assertEqual(search.fragment(self.root, archived, hit["start"], hit["end"]), hit["text"])
        with patch.object(storage, "read_record", wraps=storage.read_record) as reads:
            self.assertTrue(search.search(self.root, "кианит", history=True))
            self.assertFalse(reads.called)
        path.write_text(path.read_text() + "\n## Текущая работа\nУтверждён формат.\n")
        with patch("second_brain.core.archive_reader.read_path", side_effect=AssertionError("cold part reindexed")):
            self.assertTrue(search.search(self.root, "формат"))
            self.assertEqual(search.search(self.root, "кианит", history=True), [hit])
        scoped_hit, = search.unified_search(self.root, "кианит", direction=area, history=True)
        self.assertEqual(scoped_hit["path"], archived)
        self.assertEqual(scoped_hit["id"], hit["id"])
        (self.root / ".second-brain/search.sqlite3").unlink()
        rebuilt_hit, = search.unified_search(self.root, "кианит", direction=area, history=True)
        self.assertEqual((rebuilt_hit["path"], rebuilt_hit["start"]), (archived, hit["start"]))
        search.rebuild(self.root)
        current = storage.read_record(path)
        storage.edit(self.root, card["id"], current["revision"], {"title": "Картотека", "aliases": ["Нувоит"]})
        self.assertTrue(any(row["path"] == archived for row in search.search(self.root, "нувоит", history=True)))
        state_store.write_domain(self.root, "project", card["id"], "historyArchives", [])
        self.assertFalse(search.search(self.root, "кианит", history=True))
