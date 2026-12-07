"""Tests for unified search improvements (v17 index, history modes, ranking, numbered read_lines, Archive/Inbox dedup)."""

from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import closing

from second_brain import mcp_server
from second_brain.interfaces.web import web_language
from second_brain.interfaces.mcp import mcp_schemas
from second_brain.core import (
    state_store,
    storage,
)
from second_brain.vault import api as history_archive
from second_brain.vault import api as vault_check
from second_brain.inbox import api as inbox_archive
from second_brain.inbox.api import Batch
from second_brain.planning import api as gantt_groups
from second_brain.planning import api as planning
from second_brain.reports import api as reports
from second_brain.search import api as search


class SearchV2AndArchiveDedupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize((Path(tmp.name) / "V2Vault").resolve())
        self.it_dir = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))
        self.life_dir = storage.read_record(storage.create(self.root, "direction", "Личное"))
        self.perf_dir = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))

    def test_history_include_mode_match_mode_all_and_original_demotion(self):
        # Working note + identical copy in Sources/Originals/ + archived project history across 3 directions.
        note_path = storage.create(
            self.root,
            "note",
            "Контекст среды",
            "«Чёрный июль» — крупное падение при переезде брокера.\n---\nОбычная строка.\n",
            direction=self.it_dir["id"],
        )
        note_rel = note_path.relative_to(self.root).as_posix()

        # Identical copy inside Sources/Originals/
        orig_copy = self.root / "Sources" / "Originals" / "Import" / "aa" / "00 — Контекст среды.md"
        orig_copy.parent.mkdir(parents=True, exist_ok=True)
        orig_copy.write_text(
            "«Чёрный июль» — крупное падение при переезде брокера.\n",
            encoding="utf-8",
        )

        # Unique raw transcript in Sources/Originals/
        raw_transcript = self.root / "Sources" / "Originals" / "Import" / "bb" / "встреча_04_08.md"
        raw_transcript.parent.mkdir(parents=True, exist_ok=True)
        raw_transcript.write_text(
            "00:31:42 Спикер: Входит в нашу серию чёрного июля, делаем оркестрацию.\n",
            encoding="utf-8",
        )

        # Archived project history containing "чёрный июль" (l.history = 1)
        proj = storage.read_record(storage.create(
            self.root,
            "project",
            "Тестирование брокера",
            "## Журнал\n- 2025-09-03 Расшифрован «чёрный июль» как падение при миграции.\n",
            direction=self.it_dir["id"],
        ))
        rot = history_archive.rotate(self.root, proj["id"], as_of="2026-11-28", keep_days=60, min_kept=0)
        arch = history_archive.rotate(self.root, proj["id"], apply=rot["revision"], as_of="2026-11-28", keep_days=60, min_kept=0)
        arch_rel = arch["archives"][0]["path"]

        # Unrelated June note in Personal direction + noisy heading with "черновик" in Perfumery direction.
        storage.create(
            self.root,
            "note",
            "Отпуск в июне",
            "В июне купили билеты в горы.\n",
            direction=self.life_dir["id"],
        )
        warn_path = storage.create(
            self.root,
            "note",
            "Очередь проверок (черновик)",
            "## История\n### W-1 · Старый публикационный черновик\n- **Статус:** awaiting\n---\n",
            direction=self.perf_dir["id"],
        )
        warn_rel = warn_path.relative_to(self.root).as_posix()

        # 1. history="include" returns BOTH current note/originals AND archived project_history in one call.
        #    Working note and project_history rank ABOVE Sources/Originals copies.
        hits = search.unified_search(self.root, "черный июль", history="include", limit=10)
        paths = [h["path"] for h in hits]
        self.assertIn(note_rel, paths)
        self.assertIn(arch_rel, paths)
        self.assertIn("Sources/Originals/Import/aa/00 — Контекст среды.md", paths)
        self.assertIn("Sources/Originals/Import/bb/встреча_04_08.md", paths)
        # Working records outrank originals with identical match quality.
        self.assertLess(paths.index(note_rel), paths.index("Sources/Originals/Import/aa/00 — Контекст среды.md"))
        self.assertLess(paths.index(arch_rel), paths.index("Sources/Originals/Import/bb/встреча_04_08.md"))

        # 2. ё/е normalization yields identical results for "черный" and "чёрный".
        hits_yo = search.unified_search(self.root, "чёрный июль", history="include", limit=10)
        self.assertEqual([h["path"] for h in hits_yo], paths)

        # 3. Heading-only match with loose prefix ("черновик") must NOT pick "- **Статус:** awaiting" or "---",
        #    and must rank strictly below real "чёрный" matches!
        single = search.unified_search(self.root, "черный", history="include", limit=10)
        self.assertEqual(single[0]["path"], note_rel)
        warn_hits = [h for h in single if h["path"] == warn_rel]
        if warn_hits:
            self.assertNotIn("awaiting", warn_hits[0]["text"])
            self.assertNotEqual(warn_hits[0]["text"].strip(), "---")
            self.assertGreater(single[0]["score"], warn_hits[0]["score"])

        # 4. match_mode="all" eliminates single-term OR noise for negative checks ("черный июнь").
        strict_june = search.unified_search(self.root, "черный июнь", history="include", match_mode="all", limit=10)
        self.assertEqual(strict_june, [])
        loose_june = search.unified_search(self.root, "черный июнь", history="include", match_mode="any", limit=10)
        self.assertTrue(loose_june)

        # 5. history="only" stays strictly historical; history="exclude" stays strictly current.
        only_hits = search.unified_search(self.root, "черный июль", history="only", match_mode="all", limit=10)
        self.assertEqual([h["path"] for h in only_hits], [arch_rel])
        excl_hits = search.unified_search(self.root, "черный июль", history="exclude", match_mode="all", limit=10)
        self.assertNotIn(arch_rel, [h["path"] for h in excl_hits])
        self.assertIn(note_rel, [h["path"] for h in excl_hits])

        # 6. Validation guards.
        for bad in ({"history": "sometimes"}, {"history": 1}, {"match_mode": "fuzzy"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                search.unified_search(self.root, "июль", **bad)

    def test_reports_unmanaged_fallback_gantt_groups_and_archive_tasks_indexed(self):
        # 1. Free-form unmanaged report in Reports/Collections/ (e.g. legacy type: full_status)
        legacy_report = self.root / "Reports" / "Collections" / "FULL_Status_July.md"
        legacy_report.parent.mkdir(parents=True, exist_ok=True)
        legacy_report.write_text(
            "---\ntype: full_status\nschema_version: 1\n---\n# FULL Status\nПодтверждён уникальныйфуллстатус.\n",
            encoding="utf-8",
        )
        # Corrupted managed report_issue remains type IS NULL (not silently coerced to unmanaged)
        broken_report = self.root / "Reports" / "Broken.md"
        broken_report.write_text(
            "---\ntype: report_issue\nid: broken-rep\nschema_version: 99\n---\nСломанныйотчёт.\n",
            encoding="utf-8",
        )

        # 2. Gantt group card under Plans/Groups/
        plan_svc = planning.Planning(self.root)
        proj = storage.read_record(storage.create(self.root, "project", "Релиз API", direction=self.it_dir["id"]))
        task = plan_svc.create_task("Собрать профиль нагрузки", project=proj["id"], due="2026-12-10")
        plan = plan_svc.create_plan("План Q4")
        plan_svc.add_task(plan["id"], task["id"])
        from second_brain.okr import api as okr_mod
        kr_svc = okr_mod.KeyResults(self.root)
        obj = kr_svc.create_objective("Устойчивый API", plan_id=plan["id"], direction=self.it_dir["id"])
        kr_svc.create("Время отклика", unit="ms", target="100", objective_id=obj["id"])
        grp_svc = gantt_groups.GanttGroups(self.root)
        grp_show = grp_svc.detail(plan["id"], "group", "outside")
        grp_svc.edit(
            plan["id"],
            "group",
            "outside",
            {"field": "brief", "text": "Группа содержит уникальныйгантитог для плана.", "revision": grp_show["revision"], "actor": "manual"},
        )

        # 3. Archived task under Archive/Tasks/ (with Archive/State/tasks/ JSON)
        arch_task_id = "arch-task-q1"
        arch_task = self.root / "Archive" / "Tasks" / "Q1" / "Архивная задача.md"
        arch_task.parent.mkdir(parents=True, exist_ok=True)
        arch_task.write_text(
            f'---\ntype: task\nschema_version: 1\nid: "{arch_task_id}"\ntitle: "Миграция кластера Q1"\n'
            f'project: "{proj["id"]}"\nstatus: done\n---\n# Миграция кластера Q1\n\n'
            "## Коротко\nЗавершён уникальныйархивзадачи в марте.\n",
            encoding="utf-8",
        )
        arc_state_path, _, arc_state_bytes = state_store.prepare_archive_state(
            self.root, "task", arch_task_id, {"ganttEntries": []},
        )
        arc_state_path.parent.mkdir(parents=True, exist_ok=True)
        arc_state_path.write_bytes(arc_state_bytes)

        # Verify unmanaged report indexed, broken managed report stays type IS NULL
        rep_hits = search.unified_search(self.root, "уникальныйфуллстатус", scopes=["unmanaged"])
        self.assertEqual(len(rep_hits), 1)
        self.assertEqual(rep_hits[0]["path"], "Reports/Collections/FULL_Status_July.md")
        self.assertEqual(search.unified_search(self.root, "Сломанныйотчёт"), [])
        with closing(sqlite3.connect(self.root / ".second-brain" / "search.sqlite3")) as db:
            row = db.execute("SELECT type FROM documents WHERE path='Reports/Broken.md'").fetchone()
            self.assertIsNotNone(row)
            self.assertIsNone(row[0])

        # Verify gantt_group indexed under scope="plan"
        grp_hits = search.unified_search(self.root, "уникальныйгантитог", scopes=["plan"])
        self.assertEqual(len(grp_hits), 1)
        self.assertEqual(grp_hits[0]["type"], "gantt_group")

        # Verify Archive/Tasks indexed as task_history (hidden in exclude, visible in include/only, inherits direction, readable via read_lines)
        self.assertEqual(search.unified_search(self.root, "уникальныйархивзадачи", history="exclude"), [])
        arch_hits = search.unified_search(
            self.root, "уникальныйархивзадачи", history="include", scopes=["task"], direction=self.it_dir["id"]
        )
        self.assertEqual(len(arch_hits), 1)
        self.assertEqual(arch_hits[0]["type"], "task_history")
        self.assertEqual(arch_hits[0]["direction"], self.it_dir["id"])
        self.assertEqual(arch_hits[0]["path"], "Archive/Tasks/Q1/Архивная задача.md")

        # Verify read_lines supports Archive/Tasks/ and numbered output
        read_res = search.read_lines(self.root, "Archive/Tasks/Q1/Архивная задача.md", 1, 20, numbered=True)
        self.assertIn("1: ---", read_res["text"])
        self.assertIn("уникальныйархивзадачи", read_res["text"])

    def test_mcp_schema_numbered_read_lines_and_disallowed_path_hint(self):
        note_path = storage.create(self.root, "note", "Памятка", "Первая строка\nВторая строка", direction=self.perf_dir["id"])
        note_rel = note_path.relative_to(self.root).as_posix()

        # Schema documents limits, history enum, match_mode, and ё/е normalization.
        tools = {t["name"]: t for t in mcp_schemas.tool_definitions()}
        vs_props = tools["vault_search"]["inputSchema"]["properties"]
        self.assertEqual(vs_props["history"]["enum"], ["exclude", "include", "only"])
        self.assertEqual(vs_props["match_mode"]["enum"], ["any", "all"])
        self.assertIn("ё/е", tools["vault_search"]["description"])
        self.assertIn("200", tools["read_lines"]["description"])
        self.assertIn("600", tools["read_lines"]["description"])

        srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru")
        try:
            # Default MCP read_lines returns numbered lines; numbered=False returns raw lines.
            numbered_res = srv.call_tool("read_lines", {"path": note_rel, "start": 1, "end": 12})["structuredContent"]
            self.assertTrue(numbered_res["text"].startswith("1: ---"))
            raw_res = srv.call_tool("read_lines", {"path": note_rel, "start": 1, "end": 12, "numbered": False})["structuredContent"]
            self.assertTrue(raw_res["text"].startswith("---"))

            # Disallowed path error clearly mentions Sources/Originals hint (in both RU and EN).
            err = srv.call_tool("read_lines", {"path": "Sources/Transcripts/old.md", "start": 1, "end": 5})
            self.assertTrue(err["isError"])
            err_ru = err["content"][0]["text"]
            self.assertIn("Sources/Originals/", err_ru)
            self.assertIn("Archive/Tasks/", err_ru)
            err_en = web_language.english_message(err_ru)
            self.assertIn("Sources/Originals/", err_en)
            self.assertNotIn("разрешённых", err_en)

            # MCP vault_search accepts history="include" and match_mode="all" as well as legacy bool.
            res = srv.call_tool("vault_search", {"query": "Первая строка", "history": "include", "match_mode": "all"})
            self.assertFalse(res["isError"], res)
            self.assertEqual(res["structuredContent"]["items"][0]["path"], note_rel)
            legacy_bool = srv.call_tool("vault_search", {"query": "Первая строка", "history": False})
            self.assertFalse(legacy_bool["isError"], legacy_bool)
        finally:
            srv.close()

    def test_inbox_archive_copy_false_eliminates_duplicate_safely(self):
        # Enable zero-duplication Inbox archiving via Settings/Inbox.md
        settings = self.root / "Settings" / "Inbox.md"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text("---\narchive_copy: false\n---\n# Inbox settings\n", encoding="utf-8")
        self.assertFalse(inbox_archive.archive_copy_enabled(self.root))

        incoming = self.root / "Inbox" / "sync-meeting.md"
        body = "Обсудили переезд на новый кластер.\n".encode("utf-8")
        incoming.write_bytes(body)
        digest = sha256(body).hexdigest()

        result = Batch(self.root).apply({
            "path": "Inbox/sync-meeting.md",
            "revision": digest,
            "actions": [{"kind": "context", "line": 1, "quote": "Обсудили переезд на новый кластер."}],
        })
        self.assertNotIn("archiveIssue", result)
        self.assertEqual(result["check"]["status"], "ok")
        # Inbox copy is removed, NO duplicate created in Archive/Inbox/, immutable original preserved in Sources/Originals/.
        self.assertFalse(incoming.exists())
        self.assertFalse((self.root / "Archive" / "Inbox" / "sync-meeting.md").exists())
        original = self.root / result["source"]["path"]
        self.assertTrue(original.is_file())
        self.assertEqual(original.read_bytes(), body)
        self.assertEqual(vault_check.check_vault(self.root)["status"], "ok")

        # Safety guard: if original is tampered, Inbox copy is NOT deleted.
        incoming2 = self.root / "Inbox" / "guard-copy.md"
        incoming2.write_bytes(body)
        original.write_bytes(b"corrupt")
        refused = inbox_archive.archive_inbox(self.root, apply=True)
        self.assertEqual(refused["archived"], 0)
        self.assertTrue(incoming2.is_file())
        original.write_bytes(body)
        cleaned = inbox_archive.archive_inbox(self.root, apply=True)
        self.assertEqual(cleaned["archived"], 1)
        self.assertEqual(cleaned["files"]["items"][0]["archivePath"], result["source"]["path"])
        self.assertFalse(incoming2.exists())
        self.assertFalse((self.root / "Archive" / "Inbox" / "guard-copy.md").exists())


if __name__ == "__main__":
    unittest.main()
