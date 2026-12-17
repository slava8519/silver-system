"""Tests for S6-S9 MCP byte budgets, catalog reuse, and pagination across Inbox and Plan/Gantt/Manual edits."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.inbox import api as inbox_api
from second_brain.interfaces.mcp import mcp_budgets, mcp_plan_budgets
from second_brain.okr import api as okr_api
from second_brain.people import api as people_api
from second_brain.planning import api as planning_api
from second_brain.projects import api as projects_api
from second_brain.vault import api as vault_api


class InboxAndPlanBudgetsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault", language="ru")
        self.dir_it = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        self.dir_personal = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        self.dir_perfume = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        self.srv = mcp_server.SecondBrainMCPServer(self.root)

    def _mcp(self, name: str, args: dict) -> dict:
        res = self.srv.call_tool(name, args)
        self.assertFalse(res.get("isError"), f"{name}({args}) failed: {res}")
        return json.loads(res["content"][0]["text"])

    def _bytes(self, payload: dict) -> int:
        return mcp_budgets.json_utf8_bytes(payload)

    def test_large_inbox_requests_keep_small_defaults_and_list_bounds(self) -> None:
        rows = [f"Пункт {n}" for n in range(1, 2001)]
        path = "Inbox/large.txt"
        (self.root / path).write_text("\n".join(rows), encoding="utf-8")
        prepare = {"action": "prepare_chunk", "path": path}
        first = self._mcp("inbox_read", prepare)
        self.assertEqual(first["file"]["reviewLines"], list(range(1, 41)))
        self.assertLessEqual(self._bytes(first), 8800)
        for tool in ("inbox_read", "inbox_manage"):
            with self.subTest(tool=tool):
                read = {"action": "read", "path": path, "limit": 10**9}
                page = self._mcp(tool, read)
                self.assertEqual(page["nextStart"], len(page["lines"]) + 1)
                self.assertLessEqual(self._bytes(page), 8800)
                full = self._mcp(tool, dict(read, max_chars=1048576))
                self.assertEqual([r["text"] for r in full["lines"]], rows)
                wide = self._mcp(tool, dict(prepare, window_size=10**9, max_chars=1048576))
                self.assertEqual(wide["file"]["reviewLines"], list(range(1, 2001)))
                self.assertGreater(self._bytes(wide), 40000)
                self.assertLessEqual(self._bytes(wide), 1048576)
                small = self._mcp(tool, dict(prepare, window_size=1))
                self.assertEqual(small["file"]["nextStart"], 2)
                for args in (dict(prepare, window_size=0), dict(prepare, window_size=True),
                             dict(prepare, max_chars=1048577), dict(read, max_chars=999),
                             dict(read, limit=False), {"action": "list", "limit": 101}):
                    self.assertTrue(self.srv.call_tool(tool, args)["isError"], args)

    def _source(self, path: Path, quote: str, line: int = 1) -> dict:
        rel = path.relative_to(self.root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        for idx, text in enumerate(lines, 1):
            if quote in text:
                line = idx
                break
        return {"path": rel, "line": line, "quote": quote}

    def test_s6_prepare_chunk_budget_catalog_reuse_live_revisions_and_org_delta(self) -> None:
        # Save verbose routing rules on all 3 directions (allows events + shared person facts)
        for did in (self.dir_it, self.dir_personal, self.dir_perfume):
            inbox_api.Routing(self.root).save_rule({
                "direction": did,
                "instructions": "Подробная инструкция маршрутизации направления. " * 25,
                "project_fields": ["event", "summary", "status", "due", "next_step"],
                "direction_fields": ["event", "summary", "desk", "next_step"],
                "person_visibilities": ["shared"],
            })

        # Create 10 active projects + 14 people (with org units, roles, and a late-mentioned Directory person)
        proj_alpha = storage.read_record(storage.create(self.root, "project", "Кластер RedPanda", direction=self.dir_it))
        for i in range(9):
            storage.create(self.root, "project", f"Побочный проект {i:02d}", direction=self.dir_it)

        prev = self._mcp("people_manage", {
            "action": "org_sync",
            "units": [
                {"unit_path": "Корп / Департамент сборки", "group_kind": "department"},
                {"unit_path": "Корп / Команда НТ", "group_kind": "team"},
            ],
            "people": [
                {
                    "name": "Анна Владелец",
                    "role": "руководитель НТ",
                    "placement": "root",
                    "units": ["Корп / Команда НТ"],
                },
                {
                    "name": "Владимир Орлов",
                    "role": "руководитель департамента сборки",
                    "placement": "directory",
                    "units": ["Корп / Департамент сборки"],
                },
                *[
                    {
                        "name": f"Коллега Ааа{i:02d}",
                        "role": f"инженер контура {i:02d}",
                        "placement": "directory",
                        "units": ["Корп / Департамент сборки"],
                    }
                    for i in range(12)
                ],
                {
                    "name": "Яков Поздний",
                    "role": "архитектор очередей",
                    "placement": "directory",
                    "units": ["Корп / Департамент сборки"],
                },
            ],
            "dry_run": True,
        })
        self._mcp("people_manage", {
            "action": "org_sync",
            "units": [
                {"unit_path": "Корп / Департамент сборки", "group_kind": "department"},
                {"unit_path": "Корп / Команда НТ", "group_kind": "team"},
            ],
            "people": [
                {
                    "name": "Анна Владелец",
                    "role": "руководитель НТ",
                    "placement": "root",
                    "units": ["Корп / Команда НТ"],
                },
                {
                    "name": "Владимир Орлов",
                    "role": "руководитель департамента сборки",
                    "placement": "directory",
                    "units": ["Корп / Департамент сборки"],
                },
                *[
                    {
                        "name": f"Коллега Ааа{i:02d}",
                        "role": f"инженер контура {i:02d}",
                        "placement": "directory",
                        "units": ["Корп / Департамент сборки"],
                    }
                    for i in range(12)
                ],
                {
                    "name": "Яков Поздний",
                    "role": "архитектор очередей",
                    "placement": "directory",
                    "units": ["Корп / Департамент сборки"],
                },
            ],
            "dry_run": False,
            "plan_hash": prev["planHash"],
            "request_id": "s6-org-sync",
        })

        # Add a personal observation to Vladimir Orlov via Inbox (must NEVER leak into prepare_chunk!)
        secret_cap = self._mcp("inbox_manage", {
            "action": "capture_text",
            "title": "priv-orlov",
            "text": "СЕКРЕТНАЯЛИЧНАЯЗАМЕТКА99 про Владимира Орлова.\n",
        })
        sec_prev = self._mcp("inbox_read", {"action": "read", "path": secret_cap["path"]})
        orlov_id = self._mcp("people_read", {"action": "list", "match": "Владимир Орлов"})["items"][0]["id"]
        self._mcp("inbox_manage", {
            "action": "process",
            "path": secret_cap["path"],
            "revision": sec_prev["revision"],
            "person": {"id": orlov_id},
            "facts": [{
                "kind": "observation",
                "visibility": "personal",
                "direction": self.dir_it,
                "line": 1,
                "text": "СЕКРЕТНАЯЛИЧНАЯЗАМЕТКА99 про Владимира Орлова.",
            }],
        })
        self._mcp("inbox_manage", {"action": "archive", "apply": True})

        # Create a 50-line meeting transcript mentioning RedPanda + Orlov early and Yakov Pozdniy late!
        transcript = [
            "2026-12-07 — Кластер RedPanda: Владимир Орлов согласовал выделенный стенд для прогона.",
            *[
                f"00:{i:02d}:00\tУчастник\tПодробное обсуждение параметров нагрузки и профилей трафика шаг {i} с техническими деталями."
                for i in range(2, 46)
            ],
            "2026-12-07 — Кластер RedPanda: Яков Поздний подтвердил пропускную способность 50k RPS.",
            "2026-12-07 — Парфюмерия: заказали образцы смолы элеми.",
            "2026-12-07 — Личное: продлили абонемент в бассейн.",
        ]
        inbox_file = self.root / "Inbox" / "long-sync.md"
        inbox_file.write_text("\n".join(transcript) + "\n", encoding="utf-8")

        # Window 1 with tight budget fits strictly <= 5500 B, includes role/unit, excludes personal observation!
        w1 = self._mcp("inbox_read", {
            "action": "prepare_chunk",
            "path": "Inbox/long-sync.md",
            "window_size": 40,
            "max_chars": 5500,
        })
        self.assertLessEqual(self._bytes(w1), 5500)
        self.assertNotIn("СЕКРЕТНАЯЛИЧНАЯЗАМЕТКА99", json.dumps(w1, ensure_ascii=False))
        self.assertTrue(w1["file"].get("budgetTruncated"))
        self.assertLess(w1["file"]["window"]["end"], 40)

        p_rp = next(p["code"] for p in w1["projects"] if p["title"] == "Кластер RedPanda")
        orlov_entry = next(u for u in w1["people"] if u["name"] == "Владимир Орлов")
        self.assertIn("сборки", orlov_entry.get("role", ""))
        self.assertIn("Департамент сборки", orlov_entry.get("unit", ""))

        # Apply Window 1 -> mutates Кластер RedPanda's revision on disk!
        r1 = self._mcp("inbox_manage", {
            "action": "apply_chunk",
            "chunk_id": w1["chunkId"],
            "default_context": True,
            "actions": [{
                "kind": "project_event",
                "target": p_rp,
                "line": 1,
                "anchor": "согласовал выделенный стенд",
                "date": "2026-12-07",
                "text": "Согласован выделенный стенд RedPanda.",
            }],
        })
        self.assertEqual(r1["appliedCount"], 1)

        # Jump to the late window containing Яков Поздний (who was trimmed from Window 1's catalog!)
        w2 = self._mcp("inbox_read", {
            "action": "prepare_chunk",
            "path": "Inbox/long-sync.md",
            "start_line": 44,
            "window_size": 10,
            "max_chars": 5500,
        })
        self.assertLessEqual(self._bytes(w2), 5500)
        self.assertTrue(w2.get("catalogReused"))
        self.assertEqual(w2.get("catalogChunkId"), w1["chunkId"])
        self.assertNotIn("directions", w2)
        self.assertNotIn("projects", w2)
        # Newly mentioned person Яков Поздний surfaces cleanly in catalogDelta!
        delta_people = (w2.get("catalogDelta") or {}).get("people") or []
        yakov_entry = next(u for u in delta_people if u["name"] == "Яков Поздний")
        self.assertTrue(yakov_entry["code"].startswith("U"))

        # Apply Window 2 writing a SECOND event to the SAME p_rp (live revision refreshed!) + person fact for Yakov!
        d_it_code = next(d["code"] for d in w1["directions"] if d["title"] == "ИТ-проекты")
        r2 = self._mcp("inbox_manage", {
            "action": "apply_chunk",
            "chunk_id": w2["chunkId"],
            "default_context": True,
            "actions": [
                {
                    "kind": "project_event",
                    "target": p_rp,
                    "line": 46,
                    "anchor": "подтвердил пропускную способность",
                    "date": "2026-12-07",
                    "text": "Подтверждена пропускная способность 50k RPS.",
                },
                {
                    "kind": "person",
                    "target": yakov_entry["code"],
                    "direction": d_it_code,
                    "fact_kind": "fact",
                    "visibility": "shared",
                    "line": 46,
                    "anchor": "подтвердил пропускную способность",
                },
            ],
        })
        self.assertEqual(r2["appliedCount"], 2)
        self.assertEqual(len(projects_api.read_updates(self.root, proj_alpha["id"])["events"]), 2)

        # Explicit include_catalog=True forces full catalog emission even after prior session.
        w_full = self._mcp("inbox_read", {
            "action": "prepare_chunk",
            "path": "Inbox/long-sync.md",
            "start_line": 44,
            "window_size": 10,
            "include_catalog": True,
        })
        self.assertFalse(w_full.get("catalogReused", False))
        self.assertIn("directions", w_full)

    def test_s7_inbox_read_original_and_rules_budgets(self) -> None:
        # 6 directions with verbose ~3 KB routing rules
        extra_dirs = [self.dir_it, self.dir_personal, self.dir_perfume]
        for i in range(3):
            extra_dirs.append(storage.read_record(storage.create(self.root, "direction", f"Направление {i}"))["id"])
        for idx, did in enumerate(extra_dirs):
            inbox_api.Routing(self.root).save_rule({
                "direction": did,
                "instructions": f"Длинное правило направления {idx}: " + ("подробные критерии маршрутизации " * 45),
                "project_fields": ["event", "summary"],
                "direction_fields": ["event", "summary", "desk"],
                "person_visibilities": ["shared"],
            })

        # Multi-direction inbox_read(rules) stays compact <= 8800 B with instructionsTruncated
        rules = {"action": "rules", "limit": 10}
        full = self._mcp("inbox_read", rules)
        self.assertEqual(full, self._mcp("inbox_read", dict(rules, compact=False)))
        self.assertGreater(self._bytes(full), mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS)
        self.assertTrue(all(len(r["instructions"]) > 1000 for r in full["items"]))
        rules_compact = self._mcp("inbox_read", dict(rules, compact=True))
        self.assertLessEqual(self._bytes(rules_compact), mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS)
        self.assertEqual(rules_compact["total"], 6)
        self.assertTrue(all(r.get("instructionsTruncated") for r in rules_compact["items"]))

        # Single direction inbox_read(rules, direction=ID) returns FULL instructions!
        single_rule = self._mcp("inbox_read", {"action": "rules", "direction": self.dir_it})
        self.assertEqual(single_rule["total"], 1)
        self.assertFalse(single_rule["items"][0].get("instructionsTruncated", False))
        self.assertGreater(len(single_rule["items"][0]["instructions"]), 1000)

        # inbox_read(read, limit=80) enforces max_chars and provides exact nextStart
        big = self.root / "Inbox" / "huge-notes.md"
        big.write_text(
            "\n".join(f"Строка {i:03d}: " + ("подробности обсуждения стенда и метрик " * 8) for i in range(1, 81)) + "\n",
            encoding="utf-8",
        )
        p1 = self._mcp("inbox_read", {"action": "read", "path": "Inbox/huge-notes.md", "limit": 80, "max_chars": 4000})
        self.assertLessEqual(self._bytes(p1), 4000)
        self.assertTrue(p1.get("budgetTruncated"))
        self.assertGreater(p1["nextStart"], 1)
        p2 = self._mcp("inbox_read", {"action": "read", "path": "Inbox/huge-notes.md", "start": p1["nextStart"], "limit": 80, "max_chars": 4000})
        self.assertLessEqual(self._bytes(p2), 4000)
        self.assertEqual(p2["lines"][0]["n"], p1["nextStart"])

    def test_one_long_inbox_line_resumes_at_the_next_unicode_column(self) -> None:
        text = ('  🪻 "цветы" и обратный слеш ' + chr(92)) * 84
        (self.root / "Inbox" / "line.md").write_text(text, encoding="utf-8")
        pieces = []
        column = 1
        while True:
            page = self._mcp("inbox_read", {
                "action": "read", "path": "Inbox/line.md", "limit": 1, "column": column, "max_chars": 1000,
            })
            self.assertLessEqual(self._bytes(page), 1000)
            row, = page["lines"]
            pieces.append(row["text"])
            if "nextColumn" not in row:
                break
            self.assertTrue(row["text"])
            self.assertEqual(row["nextColumn"], column + len(row["text"]))
            column = row["nextColumn"]
        self.assertEqual("".join(pieces), text)

    def test_s8_plan_view_filtering_pagination_and_manual_edit_budgets(self) -> None:
        plan = planning_api.Planning(self.root).create_plan("Q4 2026")
        goal_it = self._mcp("okr_manage", {
            "action": "create_objective",
            "plan_id": plan["id"],
            "title": "Стабильность платформы",
            "direction": self.dir_it,
        })
        goal_perf = self._mcp("okr_manage", {
            "action": "create_objective",
            "plan_id": plan["id"],
            "title": "Осенняя коллекция ароматов",
            "direction": self.dir_perfume,
        })
        kr_it = self._mcp("okr_manage", {
            "action": "create_kr",
            "objective_id": goal_it["id"],
            "title": "Снизить p99 API до 120 мс",
            "unit": "мс",
            "target": 120,
            "operator": "<=",
        })
        kr_perf = self._mcp("okr_manage", {
            "action": "create_kr",
            "objective_id": goal_perf["id"],
            "title": "Утвердить 3 финальные формулы",
            "unit": "шт",
            "target": 3,
            "operator": ">=",
        })
        okr = okr_api.KeyResults(self.root)

        proj_it = storage.read_record(storage.create(self.root, "project", "Оптимизация API", direction=self.dir_it))
        note = storage.create(
            self.root,
            "note",
            "Протокол замеров",
            "\n".join(
                f"2026-10-{d:02d} — Прогон {d}: подтверждено снижение задержек и пройдены контрольные проверки."
                for d in range(1, 22)
            ) + "\n",
            direction=self.dir_it,
        )

        # Create 30 tasks across IT and Perfumery linked to the active plan
        it_tasks: list[dict] = []
        kr_it_rev = kr_it["revision"]
        for i in range(25):
            t = planning_api.Planning(self.root).create_task(
                f"Задача платформы {i:02d} с длинным описанием стендового прогона и регрессии",
                project=proj_it["id"],
                due=f"2026-11-{(i % 20) + 1:02d}",
            )
            planning_api.Planning(self.root).add_task(plan["id"], t["id"])
            if i < 5:
                kr_it_rev = okr.link(kr_it["id"], t["id"], kr_it_rev)["revision"]
            it_tasks.append(t)
        kr_perf_rev = kr_perf["revision"]
        for i in range(5):
            t = planning_api.Planning(self.root).create_task(
                f"Мацерация образца {i:02d} с оценкой стойкости",
                direction=self.dir_perfume,
                due=f"2026-11-{(i % 10) + 1:02d}",
            )
            planning_api.Planning(self.root).add_task(plan["id"], t["id"])
            kr_perf_rev = okr.link(kr_perf["id"], t["id"], kr_perf_rev)["revision"]

        # Populate a rich task journal (20 events) + manual edit on task 0 so GanttFeedback has pending work!
        t0 = it_tasks[0]
        gantt = planning_api.Gantt(self.root)
        for d in range(1, 18):
            row = gantt.detail(t0["id"])
            q = f"2026-10-{d:02d} — Прогон {d}: подтверждено снижение задержек"
            gantt.edit({
                "id": t0["id"],
                "field": "latest",
                "actor": "manual" if d == 17 else "ai",
                "date": f"2026-10-{d:02d}",
                "text": f"Зафиксирован результат прогона {d}: " + ("подробные метрики и наблюдения " * 6),
                "sources": [self._source(note, q)],
                "revision": row["revision"],
            })

        # Add unpackaged direction desk items & off-plan candidates for work_suggestions / unpackaged_activity
        for d_idx, did in enumerate((self.dir_it, self.dir_personal, self.dir_perfume)):
            for k in range(6):
                rev = projects_api.read_updates(self.root, did)["revision"]
                day = (k % 15) + 1
                q = f"2026-10-{day:02d} — Прогон {day}: подтверждено снижение задержек"
                projects_api.write_update(
                    self.root,
                    did,
                    field="desk",
                    date=f"2026-10-{day:02d}",
                    text=f"Пилот нового контура {d_idx}-{k}: снизить p99 API и подготовить отдельный стенд и план тестирования.",
                    sources=[self._source(note, q)],
                    revision=rev,
                )

        # 1. plan_read(view) stays <= 8800 B, carries revision, paginates cleanly, and supports filters!
        v1 = self._mcp("plan_read", {"action": "view", "id": plan["id"], "max_chars": 6000})
        self.assertLessEqual(self._bytes(v1), 6000)
        self.assertTrue(v1.get("revision"))
        self.assertEqual(v1["itemsTotal"], 30)
        self.assertTrue(v1["truncated"])
        self.assertGreater(v1["nextOffset"], 0)

        v2 = self._mcp("plan_read", {"action": "view", "id": plan["id"], "offset": v1["nextOffset"], "max_chars": 6000})
        self.assertLessEqual(self._bytes(v2), 6000)
        self.assertTrue(v2.get("objectivesOmitted"))
        self.assertGreater(len(v2["items"]), 0)

        v_kr = self._mcp("plan_read", {"action": "view", "id": plan["id"], "result_id": kr_perf["id"]})
        self.assertEqual(v_kr["itemsTotal"], 5)
        self.assertFalse(v_kr["truncated"])

        v_dir = self._mcp("plan_read", {"action": "view", "id": plan["id"], "direction": self.dir_perfume})
        self.assertEqual(v_dir["itemsTotal"], 5)

        # 2. plan_read(task_show) compacts long journal <= 5000 B while keeping manual=True + feedback + ack_feedback intact!
        ts = self._mcp("plan_read", {"action": "task_show", "id": t0["id"], "compact": True, "limit": 20, "max_chars": 5000})
        self.assertLessEqual(self._bytes(ts), 5000)
        self.assertTrue(ts.get("compact"))
        self.assertEqual(ts["latestTotal"], 17)
        self.assertTrue(ts["truncated"])

        ids = [row["id"] for row in ts["latest"]]
        while ts["truncated"]:
            self.assertEqual(ts["nextOffset"], len(ids))
            ts = self._mcp("plan_read", {
                "action": "task_show", "id": t0["id"], "compact": True, "limit": 4, "offset": len(ids), "max_chars": 5000,
            })
            self.assertTrue(ts["latest"])
            self.assertLessEqual(self._bytes(ts), 5000)
            ids.extend(row["id"] for row in ts["latest"])
        self.assertEqual(len(ids), 17)
        self.assertEqual(len(set(ids)), 17)

        # Byte and row limits must not switch a full journal to compact citations.
        query = {"action": "task_show", "id": t0["id"], "limit": 1, "offset": 1, "max_chars": 40000}
        full = self._mcp("plan_read", query)
        self.assertEqual(full, self._mcp("plan_read", dict(query, compact=False)))
        self.assertFalse(full.get("compact"))
        self.assertEqual([entry["id"] for entry in full["latest"]], ids[1:2])
        self.assertEqual(full["nextOffset"], 2)

        ts_manual = self._mcp("plan_read", {"action": "task_show", "id": t0["id"], "manual": True, "max_chars": 5000})
        self.assertLessEqual(self._bytes(ts_manual), 5000)
        self.assertGreaterEqual(len(ts_manual["latest"]), 1)

        fb = self._mcp("plan_read", {"action": "feedback", "plan_id": plan["id"], "limit": 30, "max_chars": 4000})
        self.assertLessEqual(self._bytes(fb), 4000)
        self.assertGreaterEqual(fb["total"], 1)
        t0_fb = next(item for item in fb["items"] if item["id"] == t0["id"])
        ack = self._mcp("plan_gantt", {"action": "ack_feedback", "id": t0["id"], "token": t0_fb["token"]})
        self.assertTrue(ack["reviewed"])

        # 3. task_readiness, task_list, work_suggestions, unpackaged_activity stay strictly within max_chars!
        tr = self._mcp("plan_read", {"action": "task_readiness", "plan_id": plan["id"], "limit": 30, "max_chars": 4500})
        self.assertLessEqual(self._bytes(tr), 4500)
        self.assertTrue(tr["truncated"])

        tl = self._mcp("plan_read", {"action": "task_list", "limit": 30, "max_chars": 3000})
        self.assertLessEqual(self._bytes(tl), 3000)
        self.assertTrue(tl["truncated"])

        ws = self._mcp("plan_read", {"action": "work_suggestions", "plan_id": plan["id"], "limit": 20, "max_chars": 4000})
        self.assertLessEqual(self._bytes(ws), 4000)

        ws_okr = self._mcp("okr_read", {"action": "work_suggestions", "plan_id": plan["id"], "limit": 20, "max_chars": 4000})
        self.assertLessEqual(self._bytes(ws_okr), 4000)

        unp = self._mcp("plan_read", {"action": "unpackaged_activity", "plan_id": plan["id"], "limit": 20, "max_chars": 4500})
        self.assertLessEqual(self._bytes(unp), 4500)

        self.assertEqual(vault_api.check_vault(self.root)["issues"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
