"""Tests for MCP search/read_lines budgets, OR/date FTS5 parsing, multi-hit, snapshot dedup v20, and nested originals."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import quote

from second_brain import mcp_server
from second_brain.core import evidence, storage
from second_brain.interfaces.mcp import mcp_budgets, mcp_schemas
from second_brain.interfaces.web import intake_web
from second_brain.people import api as people_api
from second_brain.projects import api as project_updates
from second_brain.search import api as search, query_parser, search_index
from second_brain.vault import api as vault_check

REPO = Path(__file__).resolve().parents[1]


class SearchMcpOptimizationTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault", language="ru")
        self.dir_it = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        self.dir_personal = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        self.dir_perfume = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        self.srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru")
        self.addCleanup(self.srv.close)

    def _mcp(self, name: str, args: dict) -> dict:
        res = self.srv.call_tool(name, args)
        self.assertFalse(res["isError"], f"MCP {name}({args}) failed: {res}")
        return res["structuredContent"]

    def _cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), *args],
            cwd=REPO,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"CLI {args} failed: {proc.stderr or proc.stdout}")
        return proc

    def test_compact_snippet_includes_actual_number_date_or_phrase(self) -> None:
        for direction, query, prefix, target in (
            (self.dir_it, "2", "2026", "этап 2 готов"),
            (self.dir_personal, "11.12.2026", "11.10.2026", "11.12.2026"),
            (self.dir_perfume, '"черный ирис"', "Чёрный перец", "Чёрный ирис"),
            (self.dir_it, "готовность", "неготовность", "готовность стенда"),
        ):
            with self.subTest(query=query):
                body = prefix + " " + "ﬂ " * 400 + target + " " + "конец " * 120
                path = storage.create(self.root, "note", prefix, body, direction=direction)
                hit = self._mcp("vault_search", {"query": query, "compact": True, "path": path.relative_to(self.root).as_posix()})["items"][0]
                self.assertIn(target, hit["text"])
                self.assertLessEqual(len(hit["text"]), 260)

    def test_s1_search_pagination_and_inline_byte_budget(self) -> None:
        # 28 notes across all 3 directions with long Russian lines that would easily spill >10 KB without budgeting.
        dirs = (self.dir_it, self.dir_personal, self.dir_perfume)
        filler = "Подробный разбор контекста и аргументации участников встречи по итогам квартала. " * 8
        for i in range(28):
            storage.create(
                self.root,
                "note",
                f"Заметка бюджета {i:02d}",
                f"Ключевой маркер чёрный июль номер {i:02d}: {filler}",
                direction=dirs[i % 3],
            )

        page1 = self._mcp("vault_search", {"query": "черный июль", "compact": True, "limit": 30, "match_mode": "all"})
        self.assertEqual(page1["totalMatching"], 28)
        self.assertEqual(page1["offset"], 0)
        self.assertTrue(page1["truncated"])
        self.assertTrue(page1.get("budgetTruncated"))
        self.assertLessEqual(mcp_budgets.json_utf8_bytes(page1), mcp_budgets.DEFAULT_SEARCH_MAX_CHARS)
        self.assertGreater(page1["total"], 0)
        self.assertEqual(page1["nextOffset"], page1["total"])

        # Paginate using nextOffset until exhausted — all 28 unique paths covered without overlap.
        seen_paths = {it["path"] for it in page1["items"]}
        cur = page1
        pages = 1
        while cur["truncated"]:
            cur = self._mcp(
                "vault_search",
                {"query": "черный июль", "compact": True, "limit": 30, "offset": cur["nextOffset"], "match_mode": "all"},
            )
            self.assertLessEqual(mcp_budgets.json_utf8_bytes(cur), mcp_budgets.DEFAULT_SEARCH_MAX_CHARS)
            for it in cur["items"]:
                self.assertNotIn(it["path"], seen_paths)
                seen_paths.add(it["path"])
            pages += 1
            self.assertLess(pages, 10)
        self.assertEqual(len(seen_paths), 28)

        # compact=False returns full unclipped text when requested explicitly.
        full = self._mcp("vault_search", {"query": "черный июль", "limit": 2, "compact": False})
        self.assertEqual(full, self._mcp("vault_search", {"query": "черный июль", "limit": 2}))
        self.assertEqual(len(full["items"]), 2)
        self.assertGreater(len(full["items"][0]["text"]), 400)

    def test_s1_read_lines_byte_budget_single_and_waterfilling_batch(self) -> None:
        # Large transcript (~26 KB for 80 lines) + 2 small notes across directions.
        big_rel = "Sources/Originals/Import/ab/ab12 · Транскрипция длинная.md"
        big_file = self.root / big_rel
        big_file.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            f"00:{i:02d}:00\tSpeaker\tРеплика номер {i:03d}: " + ("подробное обсуждение архитектуры кластера и рисков " * 4)
            for i in range(1, 81)
        ]
        big_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        small_a = storage.create(self.root, "note", "Короткая парфюмерная", "Формула лабданума 12%\nВыдержка 14 дней", direction=self.dir_perfume)
        small_b = storage.create(self.root, "note", "Короткая личная", "Визит к врачу 2026-12-10\nКупить билеты", direction=self.dir_personal)
        rel_a = small_a.relative_to(self.root).as_posix()
        rel_b = small_b.relative_to(self.root).as_posix()

        # Single read_lines stays within default 9000-byte budget and returns exact nextStart.
        part1 = self._mcp("read_lines", {"path": big_rel, "start": 1, "end": 80})
        self.assertTrue(part1.get("truncated"))
        self.assertLessEqual(mcp_budgets.json_utf8_bytes(part1), mcp_budgets.DEFAULT_READ_LINES_MAX_CHARS)
        self.assertEqual(part1["nextStart"], part1["end"] + 1)
        self.assertIn("1: 00:01:00", part1["text"])

        part2 = self._mcp("read_lines", {"path": big_rel, "start": part1["nextStart"], "end": 80})
        self.assertEqual(part2["start"], part1["end"] + 1)
        self.assertIn(f"{part1['nextStart']}: ", part2["text"])

        # Batch water-filling: small_a and small_b keep 100% of their lines untouched while big_rel is trimmed.
        batch = self._mcp(
            "read_lines",
            {
                "items": [
                    {"path": big_rel, "start": 1, "end": 80},
                    {"path": rel_a, "start": 1, "end": 20},
                    {"path": rel_b, "start": 1, "end": 20},
                ]
            },
        )
        self.assertEqual((batch["total"], batch["errors"]), (3, 0))
        self.assertTrue(batch.get("truncated"))
        self.assertLessEqual(mcp_budgets.json_utf8_bytes(batch), mcp_budgets.DEFAULT_READ_LINES_MAX_CHARS)
        self.assertTrue(batch["items"][0].get("truncated"))
        self.assertFalse(batch["items"][1].get("truncated", False))
        self.assertFalse(batch["items"][2].get("truncated", False))
        self.assertIn("Формула лабданума", batch["items"][1]["text"])
        self.assertIn("Визит к врачу", batch["items"][2]["text"])

        # Single line larger than max_chars clips cleanly without error.
        huge_rel = "Inbox/one_huge_line.txt"
        (self.root / huge_rel).write_text("Сверхдлинная строка " * 400 + "\nВторая строка\n", encoding="utf-8")
        clipped = self._mcp("read_lines", {"path": huge_rel, "start": 1, "end": 2, "max_chars": 1500})
        self.assertTrue(clipped.get("truncated"))
        self.assertTrue(clipped.get("lineTruncated"))
        self.assertEqual(clipped["nextStart"], 1)
        self.assertEqual(clipped["nextCharOffset"], len(clipped["text"]))
        self.assertLessEqual(mcp_budgets.json_utf8_bytes(clipped), 1500)

    def test_s2_or_groups_quoted_phrases_stop_words_and_atomic_dates(self) -> None:
        n_july23 = storage.create(self.root, "note", "Инцидент 23.07", "23.07.26 прод лежал два дня после переезда.", direction=self.dir_it)
        n_july28 = storage.create(self.root, "note", "Синк 28.07", "28.07.26 разобрали прошивку контроллера дисков.", direction=self.dir_it)
        n_sep23 = storage.create(self.root, "note", "Отчёт 23.09", "23.09.26 плановый прогон прошёл штатно.", direction=self.dir_it)
        n_jun07 = storage.create(self.root, "note", "Отчёт 29.06-05.07", "29.06-05.07.26 сводка без инцидентов.", direction=self.dir_it)
        n_perf = storage.create(self.root, "note", "Аккорд ветивера", "Выжрали бюджеты на закупку масла ветивера, or not.", direction=self.dir_perfume)
        n_scatter = storage.create(self.root, "note", "Чёрный ящик", "Рассматриваем сборку как чёрный ящик до конца июля.", direction=self.dir_it)
        n_phrase = storage.create(self.root, "note", "Словарь", "Инцидент называют «чёрный июль» с лета.", direction=self.dir_it)

        # Atomic dates with OR-groups: matches 23.07.26 and 28.07.26, NOT 23.09.26 or 29.06-05.07.26!
        date_res = self._mcp(
            "vault_search",
            {"query": "29.07.26 OR 28.07.26 OR 23.07.26", "match_mode": "all", "limit": 10},
        )
        date_paths = {it["path"] for it in date_res["items"]}
        self.assertIn(n_july23.relative_to(self.root).as_posix(), date_paths)
        self.assertIn(n_july28.relative_to(self.root).as_posix(), date_paths)
        self.assertNotIn(n_sep23.relative_to(self.root).as_posix(), date_paths)
        self.assertNotIn(n_jun07.relative_to(self.root).as_posix(), date_paths)

        # Multi-branch OR with multi-word phrases: each branch applies AND internally, OR across branches.
        or_res = self._mcp(
            "vault_search",
            {"query": "лежал два дня OR прошивка контроллера OR выжрали бюджеты", "match_mode": "all", "limit": 10},
        )
        or_paths = {it["path"] for it in or_res["items"]}
        self.assertEqual(
            or_paths,
            {
                n_july23.relative_to(self.root).as_posix(),
                n_july28.relative_to(self.root).as_posix(),
                n_perf.relative_to(self.root).as_posix(),
            },
        )

        # Pure digits use exact FTS5 match (never "2*" matching "2026"), and explicit OR in default match_mode="any"
        # keeps exact-branch precision without exploding into isolated-token noise.
        storage.create(self.root, "note", "Шум по цифре", "Отчёт за 2026 год: два плановых осмотра.", direction=self.dir_personal)
        pq_digits = query_parser.parse_query("падение 2 дня OR выжрали бюджеты")
        self.assertIn('"2"', pq_digits.strict_expr)
        self.assertNotIn('"2"*', pq_digits.strict_expr)
        or_default = self._mcp(
            "vault_search",
            {"query": "лежал два дня OR прошивка контроллера", "limit": 10},
        )
        self.assertEqual(
            {it["path"] for it in or_default["items"]},
            {
                n_july23.relative_to(self.root).as_posix(),
                n_july28.relative_to(self.root).as_posix(),
            },
        )

        # Quoted phrase with automatic ё/е folding distinguishes exact phrase from scattered words.
        ph_res = self._mcp("vault_search", {"query": '"черный июль"', "match_mode": "all", "limit": 10})
        ph_paths = {it["path"] for it in ph_res["items"]}
        self.assertIn(n_phrase.relative_to(self.root).as_posix(), ph_paths)
        self.assertNotIn(n_scatter.relative_to(self.root).as_posix(), ph_paths)

        # Standalone English boolean stop words do not produce false hits.
        self.assertEqual(self._mcp("vault_search", {"query": "OR AND NOT"})["items"], [])

    def test_s3_path_path_prefix_and_hits_per_file_mcp_and_cli(self) -> None:
        tr_rel = "Sources/Originals/Import/99/99aa · Созвон 29_09.md"
        tr_file = self.root / tr_rel
        tr_file.parent.mkdir(parents=True, exist_ok=True)
        body = ["---\ntype: raw\n---\n"]
        for i in range(1, 121):
            if i == 15:
                body.append("00:05:00\tСпикер 1\tРадченко предупредил не повторить чёрный июль.\n")
            elif i == 55:
                body.append("00:25:00\tСпикер 2\tОрлов напомнил про RabbitMQ после чёрного июля.\n")
            elif i == 95:
                body.append("00:45:00\tСпикер 3\tБуйлов добавил про сроки отказа после чёрного июля.\n")
            else:
                body.append(f"00:00:{i:02d}\tОбычная реплика номер {i}.\n")
        tr_file.write_text("".join(body), encoding="utf-8")

        perf_sub = self.root / "Notes" / "Perfume" / "Формулы.md"
        perf_sub.parent.mkdir(parents=True, exist_ok=True)
        perf_sub.write_text("# Формулы\nЧёрный июль — рабочее имя смолистого аккорда 1.\nТекст.\nЧёрный июль — аккорд 2.\n", encoding="utf-8")

        # Default hits_per_file=1 returns 1 hit per file.
        default_res = self._mcp("vault_search", {"query": "черный июль", "match_mode": "all", "limit": 10})
        self.assertEqual([it["path"] for it in default_res["items"]].count(tr_rel), 1)

        # Filtering by exact path defaults hits_per_file=5 and returns all 3 matching lines in the transcript!
        in_file = self._mcp("vault_search", {"query": "черный июль", "path": tr_rel, "match_mode": "all"})
        self.assertEqual(in_file["total"], 3)
        self.assertEqual({it["start"] for it in in_file["items"]}, {18, 58, 98})

        # Filtering by path_prefix with hits_per_file=3 scopes strictly to Notes/Perfume.
        pref = self._mcp(
            "vault_search",
            {"query": "черный июль", "path_prefix": "Notes/Perfume", "hits_per_file": 3, "match_mode": "all"},
        )
        self.assertEqual(pref["total"], 2)
        self.assertTrue(all(it["path"].startswith("Notes/Perfume/") for it in pref["items"]))

        # Mutually exclusive path and path_prefix fails cleanly.
        self.assertTrue(
            self.srv.call_tool("vault_search", {"query": "июль", "path": tr_rel, "path_prefix": "Sources/Originals"})["isError"]
        )

        # CLI parity for --path and --hits-per-file
        cli_out = json.loads(
            self._cli("search", "черный июль", "--path", tr_rel, "--hits-per-file", "5", "--match-mode", "all").stdout
        )
        self.assertEqual(cli_out["total"], 3)
        self.assertEqual(cli_out["totalMatching"], 3)
        self.assertFalse(cli_out["truncated"])

    def test_s4_snapshot_filtering_sha_dedup_v20_and_privacy_barrier(self) -> None:
        # 1. Live note with frontmatter source_original pointing to its migration snapshot.
        snap_note_rel = "Sources/Originals/Import/aa/aaaa · Саммари синка.md"
        snap_note = self.root / snap_note_rel
        snap_note.parent.mkdir(parents=True, exist_ok=True)
        snap_note.write_text(
            "---\ntype: summary\n---\n# Саммари синка\nУникальныйтокенквазар зафиксирован на встрече.\n",
            encoding="utf-8",
        )
        live_note = self.root / "Notes" / "Саммари синка.md"
        live_note.write_text(
            f"---\ntype: note\nschema_version: 1\nid: 11111111-1111-5111-8111-111111111111\n"
            f'title: "Саммари синка"\naliases: []\nsource_original: \'[[{snap_note_rel}]]\'\n---\n'
            f"# Саммари синка\nУникальныйтокенквазар зафиксирован на встрече.\n",
            encoding="utf-8",
        )

        # 2. Live unmanaged report + migration snapshot matching basename with non-raw YAML type + byte-identical root <sha256>.md twin!
        report_live = self.root / "Reports" / "Дайджест.md"
        report_live.write_text("# Дайджест\nУникальныйтокенквазар попал в дайджест.\n", encoding="utf-8")
        snap_rep_bytes = "---\ntype: digest\n---\n# Дайджест\nУникальныйтокенквазар попал в дайджест.\n".encode("utf-8")
        snap_rep_sha = hashlib.sha256(snap_rep_bytes).hexdigest()
        snap_rep_imp = self.root / "Sources/Originals/Import/bb/bbbb · Дайджест.md"
        snap_rep_imp.parent.mkdir(parents=True, exist_ok=True)
        snap_rep_imp.write_bytes(snap_rep_bytes)
        snap_rep_root = self.root / f"Sources/Originals/{snap_rep_sha}.md"
        snap_rep_root.write_bytes(snap_rep_bytes)

        # 3. Genuine raw transcript (type: raw) duplicated as byte-identical root <sha256>.md -> collapses to 1 readable Import path!
        raw_bytes = "---\ntype: raw\n---\n00:10:00\tИван\tУникальныйтокенквазар обсуждали голосом.\n".encode("utf-8")
        raw_sha = hashlib.sha256(raw_bytes).hexdigest()
        raw_imp_rel = "Sources/Originals/Import/cc/cccc · Живой созвон.md"
        raw_imp = self.root / raw_imp_rel
        raw_imp.parent.mkdir(parents=True, exist_ok=True)
        raw_imp.write_bytes(raw_bytes)
        raw_root = self.root / f"Sources/Originals/{raw_sha}.md"
        raw_root.write_bytes(raw_bytes)

        # 4. Extracted attachment text under Sources/Extracted/ (MUST stay visible!).
        ext_rel = "Sources/Extracted/Слайды-deadbeef.extracted.md"
        ext_file = self.root / ext_rel
        ext_file.parent.mkdir(parents=True, exist_ok=True)
        ext_file.write_text("Уникальныйтокенквазар со слайда 4.\n", encoding="utf-8")

        # 5. Personal observation in People/ linked to an Inbox original (MUST stay masked in v20!).
        inbox_cap = self._mcp(
            "inbox_manage",
            {"action": "capture_text", "title": "priv-note", "text": "Открытая строка про уникальныйтокенквазар.\nСекретнейшаяличнаяоценка про уникальныйтокенквазар.\n"},
        )
        preview = self._mcp("inbox_manage", {"action": "read", "path": inbox_cap["path"]})
        person = self._mcp("people_manage", {"action": "create", "kind": "person", "name": "Тестовый Сотрудник"})
        self._mcp(
            "inbox_manage",
            {
                "action": "process",
                "path": inbox_cap["path"],
                "revision": preview["revision"],
                "person": {"id": person["id"]},
                "facts": [
                    {"kind": "observation", "visibility": "personal", "direction": self.dir_it, "line": 2, "text": "Секретнейшаяличнаяоценка про уникальныйтокенквазар."},
                ],
            },
        )

        # Verify DB upgraded to the visibility-aware index.
        orig_hits = self._mcp("vault_search", {"query": "уникальныйтокенквазар", "scopes": ["original"], "limit": 20})
        with closing(sqlite3.connect(self.root / ".second-brain" / "search.sqlite3")) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], search_index._VERSION)
            self.assertEqual(search_index._VERSION, 21)

        orig_paths = {it["path"] for it in orig_hits["items"]}
        # All 3 migration snapshots (Sync, Digest Import, Digest Root twin) are excluded by default!
        self.assertNotIn(snap_note_rel, orig_paths)
        self.assertNotIn("Sources/Originals/Import/bb/bbbb · Дайджест.md", orig_paths)
        self.assertNotIn(f"Sources/Originals/{snap_rep_sha}.md", orig_paths)
        # Identical raw pair collapsed to the readable Import path (not raw <sha256>.md)!
        self.assertIn(raw_imp_rel, orig_paths)
        self.assertNotIn(f"Sources/Originals/{raw_sha}.md", orig_paths)
        # Extracted attachment and live inbox original remain searchable!
        self.assertIn(ext_rel, orig_paths)

        # include_snapshots=True surfaces the migration snapshots when explicitly asked.
        all_orig = self._mcp(
            "vault_search",
            {"query": "уникальныйтокенквазар", "scopes": ["original"], "include_snapshots": True, "limit": 20},
        )
        all_paths = {it["path"] for it in all_orig["items"]}
        self.assertIn(snap_note_rel, all_paths)
        self.assertIn(f"Sources/Originals/{snap_rep_sha}.md", all_paths)

        # Privacy barrier holds in BOTH include_snapshots=False and include_snapshots=True!
        self.assertEqual(self._mcp("vault_search", {"query": "секретнейшаяличнаяоценка", "include_snapshots": False})["items"], [])
        self.assertEqual(self._mcp("vault_search", {"query": "секретнейшаяличнаяоценка", "include_snapshots": True})["items"], [])

    def test_s5_server_version_nested_originals_in_project_updates_and_compact_org_sync(self) -> None:
        # 1. SERVER_VERSION matches package metadata (0.2.0, no stale 0.1.0).
        self.assertEqual(mcp_schemas.SERVER_VERSION, "0.2.0")
        att = self._mcp("vault_overview", {"mode": "attention"})
        self.assertEqual(att["server"]["version"], "0.2.0")

        # 2. Nested Sources/Originals/Import/... and Sources/Extracted/... accepted by project_updates, vault_check, and /original/?path=...
        nested_rel = "Sources/Originals/Import/f9/f91f · Стресс 28 июля.md"
        nested_file = self.root / nested_rel
        nested_file.parent.mkdir(parents=True, exist_ok=True)
        nested_file.write_text(
            "00:01:00\tСлава\t2026-07-23 произошёл инцидент при миграции RedPanda.\n"
            "00:02:00\tСтепан\tRedPanda была инфраструктурно недоступна.\n",
            encoding="utf-8",
        )
        ext_rel = "Sources/Extracted/Протокол-1234.extracted.md"
        ext_file = self.root / ext_rel
        ext_file.parent.mkdir(parents=True, exist_ok=True)
        ext_file.write_text("2026-07-23 подтверждён переход на выделенные кластеры.\n", encoding="utf-8")

        proj = storage.read_record(storage.create(self.root, "project", "RedPanda", direction=self.dir_it))
        rev = self._mcp("project_updates", {"action": "read", "id": proj["id"]})["revision"]
        written = self._mcp(
            "project_updates",
            {
                "action": "write",
                "id": proj["id"],
                "field": "event",
                "date": "2026-07-23",
                "text": "Зафиксирован инцидент миграции и переход на выделенные кластеры.",
                "revision": rev,
                "sources": [
                    {"path": nested_rel, "line": 1, "quote": "2026-07-23 произошёл инцидент при миграции RedPanda."},
                    {"path": ext_rel, "line": 1, "quote": "2026-07-23 подтверждён переход на выделенные кластеры."},
                ],
            },
        )
        ev = written["events"][0]
        self.assertEqual(len(ev["sources"]), 2)
        self.assertTrue(ev["sources"][0]["href"].startswith("/original/?path="))
        self.assertTrue(ev["sources"][1]["href"].startswith("/original/?path="))

        # vault_check passes with 0 issues on nested original citations, and str-path original_lines works!
        self.assertEqual(len(evidence.original_lines(self.root, nested_rel)), 2)
        self.assertEqual(len(evidence.original_lines(self.root, ext_rel)), 1)
        chk = vault_check.check_vault(self.root)
        self.assertEqual(chk["status"], "ok", chk)
        self.assertEqual(chk["issues"]["total"], 0)

        # Web /original/?path=... serves the nested original cleanly and rejects traversal.
        ppl_svc = people_api.People(self.root)
        res = intake_web.intake_or_people_route(
            self.root,
            ppl_svc,
            "/original/",
            {"path": quote(nested_rel, safe="/"), "start": "1"},
            request_path="/original/",
            language="ru",
        )
        self.assertIsNotNone(res)
        assert res is not None
        status, html_doc, ctype, _ = res
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("миграции RedPanda", html_doc.decode("utf-8"))
        with self.assertRaises(ValueError):
            intake_web.intake_or_people_route(
                self.root,
                ppl_svc,
                "/original/",
                {"path": "People/secret.md", "start": "1"},
                request_path="/original/",
                language="ru",
            )

        # 3. Large org_sync preview stays compact (< 9 KB) while preserving planHash & summary, and applies cleanly!
        units = [{"unit_path": "NovaCorp / Platform", "group_kind": "division"}]
        ppl = [
            {
                "name": f"Сотрудник Тестовый {i:02d}",
                "role": f"инженер направления номер {i:02d}",
                "focus": "развитие платформы нагрузочного тестирования и мониторинга",
                "units": ["NovaCorp / Platform"],
            }
            for i in range(30)
        ]
        sync = {"action": "org_sync", "units": units, "people": ppl, "dry_run": True}
        full = self._mcp("people_manage", sync)
        self.assertEqual(len(full["createPeople"]), 30)
        self.assertFalse(full.get("previewTruncated"))
        prev = self._mcp("people_manage", dict(sync, compact=True))
        self.assertEqual(prev["planHash"], full["planHash"])
        self.assertTrue(prev["dryRun"])
        self.assertEqual(prev["summary"]["createPeople"], 30)
        self.assertTrue(prev.get("previewTruncated"))
        self.assertLessEqual(mcp_budgets.json_utf8_bytes(prev), mcp_budgets.DEFAULT_READ_LINES_MAX_CHARS)

        applied = self._mcp(
            "people_manage",
            {
                "action": "org_sync",
                "units": units,
                "people": ppl,
                "dry_run": False,
                "plan_hash": prev["planHash"],
                "request_id": "test-compact-sync-1",
                "compact": True,
            },
        )
        self.assertFalse(applied["dryRun"])
        self.assertEqual(applied["summary"]["createPeople"], 30)
        self.assertLessEqual(mcp_budgets.json_utf8_bytes(applied), mcp_budgets.DEFAULT_READ_LINES_MAX_CHARS)
        self.assertEqual(people_api.org_tree(self.root)["totalPeople"], 30)


if __name__ == "__main__":
    unittest.main()
