import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from second_brain.core import storage
from second_brain.vault import api as history_archive
from second_brain.planning import api as cycles
from second_brain.planning import api as planning
from second_brain.inbox.api import Inbox
from second_brain.okr import api as okr
from second_brain.people.api import People, Teams
from second_brain.reports import api as reports, weekly_report
from second_brain.search import api as search, search_index


class UnifiedSearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize((Path(tmp.name) / "UnifiedVault").resolve())

    def _dir(self, title):
        return storage.read_record(storage.create(self.root, "direction", title))

    def test_all_scopes_indexed_and_filterable_across_three_directions(self):
        it_dir = self._dir("Управление ИТ-проектами")
        life_dir = self._dir("Личное")
        perf_dir = self._dir("Парфюмерия")

        # Managed project + note
        project_path = storage.create(
            self.root, "project", "Портал авторизации",
            "Внедряем вход по passkey без SMS.\n## История статусов\nРаньше планировали пароль-токен.",
            aliases=["Портал"], direction=it_dir["id"], status="active",
        )
        project = storage.read_record(project_path)
        note_path = storage.create(
            self.root, "note", "Формула кедра",
            "Кедровый аккорд держится шесть часов на блоттере.",
            direction=perf_dir["id"],
        )
        note = storage.read_record(note_path)

        # Unmanaged .md files in Directions/, Notes/, Projects/
        unmanaged_note = self.root / "Notes" / "Поездка в Карелию.md"
        unmanaged_note.write_text(
            "---\ntags: [travel]\ntype: trip\n---\n"
            "<!-- скрытый комментарий: секретныйкод -->\n"
            "~~~txt\nневидимыйблок\n~~~\n"
            "Взять термос с байховым чаем на перевал.\n",
            encoding="utf-8",
        )
        unmanaged_dir = self.root / "Directions" / "Памятка.md"
        unmanaged_dir.write_text("# Справочник направлений\nСодержит быстрые ссылки.\n", encoding="utf-8")
        unmanaged_proj = self.root / "Projects" / "Черновик сметы.md"
        unmanaged_proj.write_text("Предварительная смета на латунную фурнитуру.\n", encoding="utf-8")

        # Tasks (project-linked task inheriting direction + direct milestone)
        plan_svc = planning.Planning(self.root)
        task = plan_svc.create_task(
            "Проверить кластер passkey", project=project["id"], due="2026-12-10",
        )
        task_path = self.root / task["path"]
        task_path.write_text(
            task_path.read_text(encoding="utf-8")
            + "\n## Коротко\nСтенд с биометрическим токеном настроен.\n",
            encoding="utf-8",
        )
        milestone = plan_svc.create_task(
            "Вылет в Петрозаводск", direction=life_dir["id"], due="2026-12-20", kind="milestone",
        )

        # Plans, Objectives, OKR Key Results
        plan = plan_svc.create_plan("План на декабрь", )
        plan_svc.add_task(plan["id"], task["id"])
        plan_path = self.root / plan["path"]
        plan_path.write_text(
            plan_path.read_text(encoding="utf-8")
            + "\nФокус месяца: безотказный релиз и логистика.\n",
            encoding="utf-8",
        )
        kr_svc = okr.KeyResults(self.root)
        objective = kr_svc.create_objective("Ускорить логин пользователей", plan_id=plan["id"], direction=it_dir["id"])
        kr = kr_svc.create(
            "Доля успешных входов по passkey",
            unit="%", target="95", objective_id=objective["id"], task_ids=[task["id"]],
        )
        evidence_note = storage.create(
            self.root, "note", "Метрика логина",
            "2026-11-28. Зафиксирована доля успешных входов 92 % по логам.",
            direction=it_dir["id"],
        )
        ev_rec = storage.read_record(evidence_note)
        kr_svc.measure(
            kr["id"], value="92", date="2026-11-28", revision=kr["revision"],
            source={"path": evidence_note.relative_to(self.root).as_posix(),
                    "line": ev_rec["body_start"], "quote": ev_rec["body"]},
        )

        # Reports: report_issue + weekly_review
        issue = reports.save_issue(
            self.root, title="Итоги стенда авторизации", template_id="free-report", template_version=1,
            body="На стенде подтверждена задержка ответа 140 миллисекунд.",
        )
        closed_plan = plan_svc.create_plan("Закрытая неделя")
        plan_svc.add_task(closed_plan["id"], milestone["id"])
        preview = cycles.Cycles(self.root).preview(closed_plan["id"])
        cycles.Cycles(self.root).close(closed_plan["id"], preview["revision"])
        review = weekly_report.weekly_review(self.root, closed_plan["id"], save=True)

        # Inbox (.txt and .md) and Sources/Originals (.md and .txt)
        inbox_txt = self.root / "Inbox" / "01 — Синк команды.txt"
        inbox_txt.write_text("Обсудили миграцию квантового балансировщика на вторник.\n", encoding="utf-8")
        inbox_md = self.root / "Inbox" / "Sub" / "Рецепт амбры.md"
        inbox_md.parent.mkdir(parents=True, exist_ok=True)
        inbox_md.write_text("Добавить лабданум в концентрации три процента.\n", encoding="utf-8")

        orig_md = self.root / "Inbox" / "02 — Протокол.md"
        orig_md.write_text("Мария Соколова координирует выездную лабораторию.\n", encoding="utf-8")
        inbox_svc = Inbox(self.root)
        prev = inbox_svc.preview("Inbox/02 — Протокол.md")
        processed = inbox_svc.process({
            "path": "Inbox/02 — Протокол.md",
            "revision": prev["revision"],
            "person": {"name": "Мария Соколова", "new": True},
            "facts": [{
                "kind": "role",
                "direction": perf_dir["id"],
                "visibility": "shared",
                "line": 1,
                "text": "Мария Соколова координирует выездную лабораторию.",
            }],
        })
        orig_txt = self.root / "Sources" / "Originals" / "Import" / "aa" / "заметка_оригинал.txt"
        orig_txt.parent.mkdir(parents=True, exist_ok=True)
        orig_txt.write_text("Архивная выписка: редкий бергамот из Калабрии.\n", encoding="utf-8")

        # Quarterly project history
        hist_proj = storage.read_record(storage.create(
            self.root, "project", "Старый склад",
            "## Журнал\n- 2025-11-01 Принят архивный эвдиалит.\n",
            direction=life_dir["id"],
        ))
        rot_prev = history_archive.rotate(self.root, hist_proj["id"], as_of="2026-11-28", keep_days=60, min_kept=0)
        history_archive.rotate(self.root, hist_proj["id"], apply=rot_prev["revision"], as_of="2026-11-28", keep_days=60, min_kept=0)

        # Verify each scope explicitly
        checks = [
            ("direction", "Парфюмерия", "direction", perf_dir["id"], None),
            ("project", "passkey", "project", project["id"], it_dir["id"]),
            ("note", "блоттере", "note", note["id"], perf_dir["id"]),
            ("unmanaged", "байховым", "unmanaged", None, None),
            ("unmanaged", "латунную", "unmanaged", None, None),
            ("unmanaged", "Справочник направлений", "unmanaged", None, None),
            ("person", "выездную лабораторию", "person", processed["personId"], perf_dir["id"]),
            ("task", "биометрическим токеном", "task", task["id"], it_dir["id"]),
            ("task", "milestone", "task", milestone["id"], life_dir["id"]),
            ("plan", "безотказный релиз", "plan", plan["id"], None),
            ("objective", "Ускорить логин", "objective", objective["id"], it_dir["id"]),
            ("okr", "успешных входов", "key_result", kr["id"], it_dir["id"]),
            ("report", "140 миллисекунд", "report_issue", issue["id"], None),
            ("report", "Петрозаводск", "weekly_review", review["id"], None),
            ("inbox", "квантового балансировщика", "inbox", None, None),
            ("inbox", "лабданум", "inbox", None, None),
            ("original", "выездную лабораторию", "original", None, None),
            ("original", "бергамот", "original", None, None),
        ]
        for scope, query, expected_type, expected_id, expected_dir in checks:
            with self.subTest(scope=scope, query=query):
                hits = search.unified_search(self.root, query, scopes=[scope])
                self.assertTrue(hits, f"Expected hits for scope={scope}, query={query}")
                hit = hits[0]
                self.assertEqual(set(hit.keys()),
                                 {"path", "id", "type", "title", "direction", "start", "end", "text", "score"})
                self.assertEqual(hit["type"], expected_type)
                self.assertEqual(hit["id"], expected_id)
                self.assertEqual(hit["direction"], expected_dir)
                self.assertIsInstance(hit["start"], int)
                self.assertEqual(hit["start"], hit["end"])
                self.assertIsInstance(hit["score"], float)
                self.assertGreater(hit["score"], 0.0)

        # Hidden comments and fenced blocks in unmanaged markdown are excluded
        self.assertEqual(search.unified_search(self.root, "секретныйкод"), [])
        self.assertEqual(search.unified_search(self.root, "невидимыйблок"), [])

        # Unmanaged markdown title is filename stem
        by_stem = search.unified_search(self.root, "Карелию", scopes=("unmanaged",))
        self.assertEqual(by_stem[0]["title"], "Поездка в Карелию")
        self.assertEqual(by_stem[0]["path"], "Notes/Поездка в Карелию.md")

        # History semantics
        self.assertEqual(search.unified_search(self.root, "пароль"), [])
        self.assertEqual(search.unified_search(self.root, "эвдиалит"), [])
        self.assertEqual(search.unified_search(self.root, "пароль", history=True)[0]["id"], project["id"])
        self.assertEqual(search.unified_search(self.root, "эвдиалит", history=True)[0]["type"], "project_history")
        self.assertEqual(search.unified_search(self.root, "эвдиалит", scopes=["project_history"])[0]["type"], "project_history")

        # Direction filtering includes direction card, project, note, task (via project), objective, kr, person-fact
        it_hits = search.unified_search(self.root, "passkey", direction=it_dir["id"])
        self.assertEqual({h["type"] for h in it_hits}, {"project", "task", "key_result"})
        dir_self = search.unified_search(self.root, "Парфюмерия", direction=perf_dir["id"], scopes=["direction"])
        self.assertEqual(len(dir_self), 1)
        self.assertEqual(dir_self[0]["id"], perf_dir["id"])
        self.assertIsNone(dir_self[0]["direction"])

        # Empty scopes / stop-word query / validation
        self.assertEqual(search.unified_search(self.root, "passkey", scopes=[]), [])
        self.assertEqual(search.unified_search(self.root, "the and"), [])
        for bad_kwargs in (
            {"scopes": "note"},
            {"scopes": ["unknown_scope"]},
            {"limit": 0},
            {"limit": 101},
            {"limit": True},
            {"history": "yes"},
            {"direction": ""},
        ):
            with self.subTest(bad_kwargs=bad_kwargs), self.assertRaises(ValueError):
                search.unified_search(self.root, "passkey", **bad_kwargs)

    def test_legacy_search_remains_scoped_to_cards_and_unified_supports_multi_directions(self):
        direction = self._dir("Разработка")
        other = self._dir("Инфраструктура")
        note = storage.read_record(storage.create(
            self.root, "note", "Базовая заметка", "Основной протокол работает.", direction=direction["id"]
        ))
        note2 = storage.read_record(storage.create(
            self.root, "note", "Резервная заметка", "Основной протокол продублирован.", direction=other["id"]
        ))
        unmanaged = self.root / "Notes" / "Черновик.md"
        unmanaged.write_text("Уникальноесловобезкарточки в свободной заметке.\n", encoding="utf-8")
        planning.Planning(self.root).create_task("Уникальноесловозадачи", direction=direction["id"])
        (self.root / "Inbox" / "входящее.txt").write_text("Уникальноеслововходящего\n", encoding="utf-8")

        self.assertEqual(search.search(self.root, "Уникальноесловобезкарточки"), [])
        self.assertEqual(search.search(self.root, "Уникальноесловозадачи"), [])
        self.assertEqual(search.search(self.root, "Уникальноеслововходящего"), [])
        self.assertEqual(search.search(self.root, "протокол")[0]["id"], note["id"])
        both = search.unified_search(self.root, "протокол", directions=[direction["id"], other["id"]])
        self.assertEqual({h["id"] for h in both}, {note["id"], note2["id"]})
        with self.assertRaises(ValueError):
            search.unified_search(self.root, "протокол", direction=direction["id"], directions=[other["id"]])
        with self.assertRaises(ValueError):
            search.unified_search(self.root, "протокол", directions=[])

    def test_privacy_and_exclusion_boundaries(self):
        direction = self._dir("Личное")
        inbox_svc = Inbox(self.root)
        incoming = self.root / "Inbox" / "встреча.md"
        incoming.write_text(
            "Елена Крылова отвечает за открытый релиз.\n"
            "Личная тайна: Елена Крылова хранит дневник под синим замком.\n",
            encoding="utf-8",
        )
        prev = inbox_svc.preview("Inbox/встреча.md")
        res = inbox_svc.process({
            "path": "Inbox/встреча.md",
            "revision": prev["revision"],
            "person": {"name": "Елена Крылова", "new": True},
            "facts": [
                {"kind": "role", "direction": direction["id"], "visibility": "shared",
                 "line": 1, "text": "Елена Крылова отвечает за открытый релиз."},
                {"kind": "fact", "direction": direction["id"], "visibility": "personal",
                 "line": 2, "text": "Личная тайна: Елена Крылова хранит дневник под синим замком."},
            ],
        })
        person_path = self.root / res["person"]["path"]
        # Add unconfirmed private prose and a team card in People/Groups/
        person_path.write_text(
            person_path.read_text(encoding="utf-8") + "\nЛичная заметка от руки: секретныйтриггер.\n",
            encoding="utf-8",
        )
        teams = Teams(self.root)
        team = teams.create("Закрытый круг", request_id="team-1")
        teams.member(team["id"], res["personId"], present=True, revision=team["revision"])

        # Personal facts in People/ must NEVER appear in person scope
        self.assertEqual(search.unified_search(self.root, "дневник", scopes=["person"]), [])
        self.assertEqual(search.unified_search(self.root, "секретныйтриггер"), [])
        self.assertEqual(search.unified_search(self.root, "Закрытый круг", scopes=["person"]), [])
        # Shared fact IS searchable
        shared_hits = search.unified_search(self.root, "открытый релиз", scopes=["person"])
        self.assertEqual(len(shared_hits), 1)
        self.assertEqual(shared_hits[0]["id"], res["personId"])

        # Dotfiles, .runtime, .obsidian, .second-brain, symlinks never indexed
        for hidden_rel in (
            ".runtime/secret.md",
            ".obsidian/workspace.md",
            ".second-brain/temp.md",
            "Notes/.hidden.md",
            "Notes/.sub/inside.md",
            "Inbox/.DS_Store.txt",
            "Tasks/.draft_task.md",
        ):
            target = self.root / hidden_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("секретскрытойпапки\n", encoding="utf-8")
        self.assertEqual(search.unified_search(self.root, "секретскрытойпапки"), [])

        outside_dir = self.root.parent / "outside_dir"
        outside_dir.mkdir(exist_ok=True)
        outside_file = outside_dir / "leak.md"
        outside_file.write_text("внешняяутечка\n", encoding="utf-8")
        (self.root / "Notes" / "symlinked.md").symlink_to(outside_file)
        (self.root / "Inbox" / "symlinked_dir").symlink_to(outside_dir)
        self.assertEqual(search.unified_search(self.root, "внешняяутечка"), [])

        # Binary and oversized files in Inbox / Originals / unmanaged are safely skipped
        (self.root / "Inbox" / "photo.png").write_bytes(b"\x89PNG\r\n\x1a\nbinarydata")
        (self.root / "Inbox" / "corrupt.txt").write_bytes(b"bad\x00bytes\xff\xfe")
        (self.root / "Sources" / "Originals" / "bad.md").write_bytes(b"\xff\xfe\x00\x00")
        (self.root / "Inbox" / "valid.txt").write_text("валидноеслововходящего\n", encoding="utf-8")

        oversized = "гигантскийтекст".encode().ljust(search_index.MAX_PLAIN_BYTES + 1)
        (self.root / "Inbox" / "huge.txt").write_bytes(oversized)
        search.rebuild(self.root)
        self.assertEqual(search.unified_search(self.root, "гигантскийтекст"), [])
        self.assertEqual(len(search.unified_search(self.root, "валидноеслововходящего")), 1)

        # Moving a shared fact out of ## Общие факты into ## Личные наблюдения wipes it from FTS and sqlite bytes
        person_path.write_text(
            person_path.read_text(encoding="utf-8").replace("## Общие факты\n", "## Личные наблюдения\n", 1),
            encoding="utf-8",
        )
        self.assertEqual(search.unified_search(self.root, "открытый релиз", scopes=["person"]), [])
        self.assertEqual(search.search(self.root, "открытый релиз"), [])
        self.assertNotIn("открытый релиз".encode("utf-8"), (self.root / ".second-brain" / "search.sqlite3").read_bytes())
        self.assertFalse((self.root / ".second-brain" / "unified.sqlite3").exists())

    def test_incremental_sync_after_edits_deletes_conversions_and_cache_upgrade(self):
        it_dir = self._dir("ИТ")
        other_dir = self._dir("Другое")
        project_path = storage.create(self.root, "project", "Маяк", direction=it_dir["id"])
        project = storage.read_record(project_path)
        task = planning.Planning(self.root).create_task("Задача маяка", project=project["id"])
        task_path = self.root / task["path"]

        note = self.root / "Notes" / "Эволюция.md"
        note.write_text("Первичная заметка без метаданных про гранит.\n", encoding="utf-8")
        inbox_file = self.root / "Inbox" / "поток.txt"
        inbox_file.write_text("Исходный поток данных с кварцем.\n", encoding="utf-8")

        search.rebuild(self.root)
        self.assertEqual(search.unified_search(self.root, "гранит")[0]["type"], "unmanaged")
        self.assertEqual(search.unified_search(self.root, "кварцем")[0]["type"], "inbox")
        self.assertEqual(search.unified_search(self.root, "Задача маяка", direction=it_dir["id"])[0]["id"], task["id"])

        # Incremental edit of unmanaged & inbox
        note.write_text("Обновлённая заметка про мрамор.\n", encoding="utf-8")
        inbox_file.write_text("Поток обновлён на топаз.\n", encoding="utf-8")
        with patch.object(storage, "read_record", wraps=storage.read_record) as reads:
            self.assertEqual(search.unified_search(self.root, "гранит"), [])
        self.assertEqual([call.args[0] for call in reads.call_args_list], [note])
        self.assertEqual(search.unified_search(self.root, "мрамор")[0]["type"], "unmanaged")
        self.assertEqual(search.unified_search(self.root, "кварцем"), [])
        self.assertEqual(search.unified_search(self.root, "топаз")[0]["type"], "inbox")

        # Task inherits new direction when project direction changes
        storage.edit(self.root, project["id"], project["revision"], {"direction": other_dir["id"]})
        self.assertEqual(search.unified_search(self.root, "Задача маяка", direction=it_dir["id"]), [])
        self.assertEqual(search.unified_search(self.root, "Задача маяка", direction=other_dir["id"])[0]["id"], task["id"])

        # Unmanaged converted to managed note -> gains id and type="note"
        note.unlink()
        managed = storage.create(self.root, "note", "Эволюция", "Теперь управляемая заметка про мрамор.", direction=it_dir["id"])
        managed_id = storage.read_record(managed)["id"]
        hit, = search.unified_search(self.root, "мрамор")
        self.assertEqual((hit["type"], hit["id"], hit["direction"]), ("note", managed_id, it_dir["id"]))

        # Deletions remove files from index
        inbox_file.unlink()
        task_path.unlink()
        self.assertEqual(search.unified_search(self.root, "топаз"), [])
        self.assertEqual(search.unified_search(self.root, "Задача маяка", scopes=["task"]), [])

        # Old version DB upgrades cleanly, cleans up legacy unified.sqlite3, and rebuilds corrupted FTS table
        db_path = self.root / ".second-brain" / "search.sqlite3"
        legacy_db = self.root / ".second-brain" / "unified.sqlite3"
        legacy_db.write_bytes(b"legacy-cache")
        search.rebuild(self.root)
        self.assertFalse(legacy_db.exists())
        with closing(sqlite3.connect(db_path)) as db:
            db.execute("PRAGMA user_version=13")
            db.commit()
        self.assertEqual(search.unified_search(self.root, "мрамор")[0]["id"], managed_id)
        with closing(sqlite3.connect(db_path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], search_index._VERSION)
            db.execute("DROP TABLE fragments")
            db.commit()
        self.assertEqual(search.unified_search(self.root, "мрамор")[0]["id"], managed_id)

    def test_read_lines_allowed_paths_clamping_and_security_rejections(self):
        direction = self._dir("Работа")
        note_path = storage.create(self.root, "note", "Журнал", "Строка 1\nСтрока 2\nСтрока 3", direction=direction["id"])
        note_rel = note_path.relative_to(self.root).as_posix()

        # Exact slice + clamping to totalLines up to 120 lines
        res = search.read_lines(self.root, note_rel, 1, 120)
        self.assertEqual(res["path"], note_rel)
        self.assertEqual(res["start"], 1)
        self.assertEqual(res["end"], res["totalLines"])
        self.assertIn("Строка 3", res["text"])

        # 200 lines succeeds, 201 fails
        long_file = self.root / "Inbox" / "длинный.txt"
        long_file.write_text("\n".join(f"строка {i}" for i in range(1, 231)) + "\n", encoding="utf-8")
        r200 = search.read_lines(self.root, "Inbox/длинный.txt", 11, 210)
        self.assertEqual((r200["start"], r200["end"], r200["totalLines"]), (11, 210, 230))
        self.assertEqual(r200["text"].splitlines()[0], "строка 11")
        self.assertEqual(r200["text"].splitlines()[-1], "строка 210")
        with self.assertRaises(ValueError):
            search.read_lines(self.root, "Inbox/длинный.txt", 11, 211)

        # Tasks, Plans, Reports, Sources/Originals, Archive/ProjectHistory
        task = planning.Planning(self.root).create_task("Задача чтения", direction=direction["id"])
        self.assertEqual(search.read_lines(self.root, task["path"], 1, 2)["start"], 1)
        plan = planning.Planning(self.root).create_plan("План чтения")
        self.assertEqual(search.read_lines(self.root, plan["path"], 1, 2)["start"], 1)
        issue = reports.save_issue(self.root, title="Отчёт", template_id="free-report",
                                   template_version=1, body="Текст отчёта.")
        issue_slice = search.read_lines(self.root, issue["path"], 1, 120)
        self.assertEqual(issue_slice["end"], issue_slice["totalLines"])
        self.assertIn("Текст отчёта.", issue_slice["text"])

        orig = self.root / "Sources" / "Originals" / "sample.md"
        orig.write_text("Первая\nВторая\n", encoding="utf-8")
        self.assertEqual(search.read_lines(self.root, "Sources/Originals/sample.md", 1, 2),
                         {"path": "Sources/Originals/sample.md", "start": 1, "end": 2,
                          "totalLines": 2, "text": "Первая\nВторая"})

        proj = storage.read_record(storage.create(
            self.root, "project", "Архивный", "## Журнал\n- 2025-11-01 Запись архива.\n", direction=direction["id"]
        ))
        rot = history_archive.rotate(self.root, proj["id"], as_of="2026-11-28", keep_days=60, min_kept=0)
        arch = history_archive.rotate(self.root, proj["id"], apply=rot["revision"], as_of="2026-11-28", keep_days=60, min_kept=0)
        arch_rel = arch["archives"][0]["path"]
        self.assertIn("Запись архива.", search.read_lines(self.root, arch_rel, 1, 10)["text"])

        # People shared facts vs personal facts, Teams, Settings/Owner.md
        inbox_svc = Inbox(self.root)
        p_in = self.root / "Inbox" / "people_in.md"
        p_in.write_text("Открытая роль Бориса.\nЛичная тайна Бориса.\n", encoding="utf-8")
        p_prev = inbox_svc.preview("Inbox/people_in.md")
        p_res = inbox_svc.process({
            "path": "Inbox/people_in.md",
            "revision": p_prev["revision"],
            "person": {"name": "Борис Ионов", "new": True},
            "facts": [
                {"kind": "role", "direction": direction["id"], "visibility": "shared",
                 "line": 1, "text": "Открытая роль Бориса."},
                {"kind": "fact", "direction": direction["id"], "visibility": "personal",
                 "line": 2, "text": "Личная тайна Бориса."},
            ],
        })
        p_rel = p_res["person"]["path"]
        facts_map = {f["visibility"]: f for f in People(self.root).detail(p_res["personId"], personal=True)["facts"]}
        shared_line = facts_map["shared"]["cardLine"]
        personal_line = facts_map["personal"]["cardLine"]
        permitted = search.read_lines(self.root, p_rel, shared_line, shared_line)
        self.assertEqual(permitted["text"], "Открытая роль Бориса.")
        self.assertNotIn("totalLines", permitted)
        with self.assertRaises(ValueError):
            search.read_lines(self.root, p_rel, personal_line, personal_line)
        with self.assertRaises(ValueError):
            search.read_lines(self.root, p_rel, shared_line - 1, shared_line + 1)

        teams = Teams(self.root)
        group = teams.create("Команда", request_id="g1")
        group = teams.member(group["id"], p_res["personId"], present=True, revision=group["revision"])
        owner_ctx = teams.set_context(revision=teams.context()["revision"], owner=p_res["personId"], team=group["id"])
        owner_file = self.root / "Settings" / "Owner.md"
        owner_file.write_bytes(b"<!-- private -->\nPrivate owner line\n" + owner_file.read_bytes())
        refreshed_ctx = teams.context()
        for protected in (p_rel, "Settings/Owner.md"):
            with self.assertRaises(ValueError) as error:
                search.read_lines(self.root, protected, 99999, 99999)
            self.assertNotIn("В файле только", str(error.exception))
        self.assertIn("[Борис Ионов]", search.read_lines(
            self.root, "Settings/Owner.md", refreshed_ctx["ownerLine"], refreshed_ctx["ownerLine"]
        )["text"])
        with self.assertRaises(ValueError):
            search.read_lines(self.root, "Settings/Owner.md", 2, 2)
        with self.assertRaises(ValueError):
            search.read_lines(self.root, "Settings/Owner.md", 1, 5)
        self.assertIn("[Борис Ионов]", search.read_lines(
            self.root, group["path"], refreshed_ctx["members"][0]["line"], refreshed_ctx["members"][0]["line"]
        )["text"])

        # Security and bounds rejections
        (self.root / "Notes" / ".hidden.md").write_text("hidden\n", encoding="utf-8")
        (self.root / ".runtime").mkdir(exist_ok=True)
        (self.root / ".runtime" / "code.py").write_text("print(1)\n", encoding="utf-8")
        (self.root / "Inbox" / "bin.txt").write_bytes(b"a\x00b")
        (self.root / "Inbox" / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        outside = self.root.parent / "secret.txt"
        outside.write_text("outside\n", encoding="utf-8")
        (self.root / "Inbox" / "link.txt").symlink_to(outside)
        (self.root / "Inbox" / "dangling.txt").symlink_to(self.root.parent / "nonexistent.txt")

        for bad_path in (
            "../secret.txt",
            "Notes/../Inbox/длинный.txt",
            str(outside),
            "Notes/.hidden.md",
            ".runtime/code.py",
            ".obsidian/app.json",
            ".second-brain/search.sqlite3",
            "Home.md",
            "Sources/Processed/" + "a" * 64 + ".md",
            "Inbox/bin.txt",
            "Inbox/img.png",
            "Inbox/link.txt",
            "Inbox/dangling.txt",
            "Notes\\Журнал.md",
            "",
        ):
            with self.subTest(bad_path=bad_path), self.assertRaises(ValueError):
                search.read_lines(self.root, bad_path, 1, 1)

        with self.assertRaises(FileNotFoundError):
            search.read_lines(self.root, "Notes/Несуществующий.md", 1, 1)
        for bad_start, bad_end in ((0, 1), (2, 1), (999, 999), (True, 1), (1, False)):
            with self.subTest(bad_start=bad_start, bad_end=bad_end), self.assertRaises(ValueError):
                search.read_lines(self.root, note_rel, bad_start, bad_end)

    def test_section_heading_context_verb_stemming_and_catalogue_lookup(self):
        direction = self._dir("Дом")
        kitchen = storage.read_record(storage.create(
            self.root,
            "note",
            "Ремонт квартиры",
            "## Кухня\n### Вытяжка\nРешили поставить тихий канальный вентилятор.\n",
            direction=direction["id"],
        ))
        noise = storage.read_record(storage.create(
            self.root,
            "note",
            "Шумная заметка",
            "Обсуждали канальный вариант для другой комнаты без решения.\n",
            direction=direction["id"],
        ))
        # Query spans parent section heading ("Вытяжка") + body ("вентилятор") + Russian verb inflection ("решить" vs "Решили").
        hits = search.unified_search(self.root, "решить вытяжка вентилятор")
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], kitchen["id"])
        self.assertIn("тихий канальный вентилятор", hits[0]["text"])
        # AND-first ranking places full heading+body match strictly above partial match.
        hits2 = search.unified_search(self.root, "вытяжка канальный")
        self.assertEqual(hits2[0]["id"], kitchen["id"])
        self.assertGreater(hits2[0]["score"], hits2[1]["score"] if len(hits2) > 1 else 0)

        # Warm SQLite catalogue accelerates single-task lookup without scanning unrelated task files.
        svc = planning.Planning(self.root)
        target_task = svc.create_task("Проверить клапан", direction=direction["id"])
        for i in range(5):
            svc.create_task(f"Посторонняя работа {i}", direction=direction["id"])
        search.rebuild(self.root)
        with patch.object(storage, "iter_markdown_paths", wraps=storage.iter_markdown_paths) as walks:
            loaded = svc.task(target_task["id"])
        self.assertEqual(loaded["title"], "Проверить клапан")
        # iter_markdown_paths was NOT called for Tasks/ (only record_headers for direction if needed).
        task_walks = [call for call in walks.call_args_list if call.kwargs.get("folders") == ("Tasks",)]
        self.assertEqual(task_walks, [])


if __name__ == "__main__":
    unittest.main()
