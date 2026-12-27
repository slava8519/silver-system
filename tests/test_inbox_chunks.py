import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.vault import api as vault_check
from second_brain.inbox import api as inbox_chunks
from second_brain.inbox import api as routing
from second_brain.okr import api as okr
from second_brain.people import people, teams
from second_brain.planning import api as planning
from second_brain.projects import api as project_updates

if __package__:
    from .vault_test_helpers import call_mcp
else:
    from vault_test_helpers import call_mcp


class InboxChunksStage4Tests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name))
        self.dir_it_path = storage.create(self.root, "direction", "ИТ-проекты")
        self.dir_personal_path = storage.create(self.root, "direction", "Личное")
        self.dir_perfume_path = storage.create(self.root, "direction", "Парфюмерия")
        self.dir_it = storage.read_record(self.dir_it_path)["id"]
        self.dir_personal = storage.read_record(self.dir_personal_path)["id"]
        self.dir_perfume = storage.read_record(self.dir_perfume_path)["id"]

        # Enable person shared facts and direction/project fields on IT & Perfumery
        r_svc = routing.Routing(self.root)
        r_svc.set_rule(
            self.dir_it,
            "Записывай события и задачи на стол в направление, факты о людях с shared доступом.",
            project_fields=["event", "summary", "status", "due", "next_step"],
            direction_fields=["event", "summary", "desk", "next_step"],
            person_visibilities=["shared"],
        )
        r_svc.set_rule(
            self.dir_perfume,
            "Сохраняй события и задачи по пробам в направление.",
            project_fields=["event", "summary"],
            direction_fields=["event", "summary", "desk"],
            person_visibilities=["shared"],
        )

        # Active project under IT
        self.proj_path = storage.create(self.root, "project", "Биллинг Q4", direction=self.dir_it, due="2026-11-30")
        self.proj_id = storage.read_record(self.proj_path)["id"]

        # Person card (member of owner team)
        t_svc = teams.Teams(self.root)
        owner = t_svc.create_person("Алексей Волков", request_id="p-owner-1")
        colleague = t_svc.create_person("Ирина Соколова", request_id="p-irina-1")
        self.colleague_id = colleague["id"]
        team = t_svc.create("Платформа", request_id="t-plat-1")
        team = t_svc.member(team["id"], owner["id"], present=True, revision=team["revision"])
        t_svc.member(team["id"], colleague["id"], present=True, revision=team["revision"])
        ctx = t_svc.context()
        t_svc.set_context(owner=owner["id"], team=team["id"], revision=ctx["revision"])

        # Active OKR plan with 1 KR
        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        self.plan = plan_svc.create_plan("OKR Q4 2026")
        goal = kr_svc.create_objective("Ускорить релизы", plan_id=self.plan["id"], direction=self.dir_it)
        self.kr = kr_svc.create("Автотесты биллинга < 10 мин", objective_id=goal["id"], target=10, unit="мин")

        self.mcp = mcp_server.SecondBrainMCPServer(self.root)

    def _mcp(self, name: str, args: dict) -> dict:
        return call_mcp(self.mcp, name, args)

    def test_multi_window_prepare_and_apply_chunk_end_to_end(self):
        # Build a 55-line synthetic meeting transcript across 3 directions
        transcript_lines = [
            "# Еженедельный синк команды",
            "Участники: Алексей, Ирина.",
            "2026-10-12 — «Биллинг Q4»: перенесли стенд на новый кластер без простоя.",
            "2026-10-12 — ИТ-проекты: согласовали старт пилота нового движка k6 для мобильных тестов.",
            "2026-10-12 — Ирина Соколова отвечает за нагрузочный контур и расписание прогонов.",
            "2026-10-12 — нужно настроить кэш автотестов биллинга в GitLab CI.",
            *[f"Обсуждение деталей окна 1 — реплика {i}." for i in range(7, 26)],
            "2026-10-13 — Парфюмерия: получили свежий концентрат кедра и амбры.",
            "2026-10-13 — Парфюмерия: заказать 20 стеклянных флаконов к пятнице.",
            *[f"Обсуждение деталей окна 2 — реплика {i}." for i in range(28, 52)],
            "2026-10-14 — Личное: записаться к стоматологу на следующей неделе.",
            "Итоги зафиксированы, встреча завершена.",
        ]
        inbox_file = self.root / "Inbox" / "sync-2026-10-12.md"
        inbox_file.write_text("\n".join(transcript_lines) + "\n", encoding="utf-8")

        # Window 1: prepare_chunk (auto-picks first file, window_size=25, overlap=5)
        w1 = self._mcp("inbox_read", {"action": "prepare_chunk", "window_size": 25, "overlap": 5})
        self.assertEqual(w1["status"], "ready")
        self.assertTrue(w1["chunkId"].startswith("chk_"))
        self.assertEqual(w1["file"]["window"], {"start": 1, "end": 25})
        self.assertGreater(w1["file"]["remainingAfter"], 0)
        self.assertEqual(w1["contextBefore"], [])
        self.assertIn("owner", w1)
        self.assertEqual(w1["owner"]["teamName"], "Платформа")

        # Find short alias codes (no UUIDs or 64-hex hashes exposed in prompt!)
        w1_json = json.dumps(w1, ensure_ascii=False)
        self.assertNotIn(self.dir_it, w1_json)
        self.assertNotIn(self.proj_id, w1_json)
        self.assertNotIn(self.colleague_id, w1_json)
        self.assertNotIn(self.kr["id"], w1_json)

        d_it = next(d["code"] for d in w1["directions"] if d["title"] == "ИТ-проекты")
        d_perf = next(d["code"] for d in w1["directions"] if d["title"] == "Парфюмерия")
        d_pers = next(d["code"] for d in w1["directions"] if d["title"] == "Личное")
        p_bill = next(p["code"] for p in w1["projects"] if p["title"] == "Биллинг Q4")
        u_irina = next(u["code"] for u in w1["people"] if u["name"] == "Ирина Соколова")
        k_auto = next(k["code"] for k in w1["keyResults"] if "Автотесты биллинга" in k["title"])

        # Apply Window 1 using short aliases, exact verbatim quotes/lines,
        # line_start..line_end range, multi-line context, and non-invasive project/KR suggestions.
        res1 = self._mcp("inbox_manage", {
            "action": "apply_chunk",
            "chunk_id": w1["chunkId"],
            "default_context": True,
            "actions": [
                {"kind": "context", "lines": [1, 2]},
                {
                    "kind": "project_event",
                    "target": p_bill,
                    "line": 3,
                    "anchor": "перенесли стенд на новый кластер",
                    "date": "2026-10-12",
                    "text": "Перенесли стенд Биллинга на новый кластер без простоя.",
                },
                {
                    "kind": "direction_desk",
                    "target": d_it,
                    "line": 4,
                    "anchor": "пилота нового движка k6",
                    "date": "2026-10-12",
                    "text": "Запустить пилот движка k6 для мобильных тестов.",
                },
                # Non-invasive project proposal for that pilot (off-plan by default)
                {
                    "kind": "suggest_project",
                    "direction": d_it,
                    "title": "Пилот нагрузочного движка k6",
                    "line": 4,
                    "anchor": "движка k6",
                    "reason": "Согласован старт отдельного пилота новой технологии.",
                },
                # Range line_start..line_end for person fact
                {
                    "kind": "person",
                    "target": u_irina,
                    "direction": d_it,
                    "fact_kind": "role",
                    "visibility": "shared",
                    "line_start": 4,
                    "line_end": 6,
                    "anchor": "отвечает за нагрузочный контур",
                },
                # Direction desk + non-invasive KR task suggestion
                {
                    "kind": "direction_desk",
                    "target": d_it,
                    "line": 6,
                    "anchor": "кэш автотестов биллинга",
                    "date": "2026-10-12",
                    "text": "Настроить кэш автотестов биллинга в GitLab CI.",
                },
                {
                    "kind": "suggest_okr_task",
                    "kr": k_auto,
                    "title": "Настроить кэш автотестов биллинга в GitLab CI",
                    "line": 6,
                    "anchor": "кэш автотестов биллинга",
                    "reason": "Дополнительная задача напрямую ускоряет прогон автотестов биллинга.",
                },
            ],
        })
        self.assertEqual(res1["appliedCount"], 4)
        self.assertEqual(res1["triageCount"], 0)
        self.assertFalse(res1["fileComplete"])
        self.assertGreater(res1["remainingLines"], 0)
        self.assertEqual(res1["check"]["status"], "ok")
        self.assertNotIn("anchorAdjustments", res1)
        # Suggestions resolved to real IDs without creating any project or task silently
        self.assertEqual(len(res1["suggestions"]), 2)
        s_proj = next(s for s in res1["suggestions"] if s["kind"] == "suggest_project")
        s_kr = next(s for s in res1["suggestions"] if s["kind"] == "suggest_okr_task")
        self.assertEqual((s_proj["directionId"], s_proj["defaultScope"]), (self.dir_it, "offplan"))
        self.assertEqual((s_kr["krId"], s_kr["planId"]), (self.kr["id"], self.plan["id"]))
        # Inbox file MUST remain in Inbox/ until all windows finish!
        self.assertTrue(inbox_file.exists())

        # Idempotent replay of window 1 with same chunk_id produces zero duplicate writes
        replay = self._mcp("inbox_manage", {
            "action": "apply_chunk",
            "chunk_id": w1["chunkId"],
            "default_context": True,
            "actions": [],
        })
        self.assertEqual(replay["appliedCount"], 4)

        # Window 2: automatically continues from line 26 with 5-line contextBefore overlap (lines 21..25)
        w2 = self._mcp("inbox_read", {"action": "prepare_chunk", "window_size": 25, "overlap": 5})
        self.assertEqual(w2["status"], "ready")
        self.assertEqual(w2["file"]["window"], {"start": 26, "end": 50})
        self.assertEqual([c["n"] for c in w2["contextBefore"]], [21, 22, 23, 24, 25])

        res2 = self._mcp("inbox_manage", {
            "action": "apply_chunk",
            "chunk_id": w2["chunkId"],
            "default_context": True,
            "actions": [
                {
                    "kind": "direction_event",
                    "target": d_perf,
                    "line": 26,
                    "anchor": "концентрат кедра и амбры",
                    "date": "2026-10-13",
                    "text": "Получен свежий концентрат кедра и амбры.",
                },
                {
                    "kind": "direction_desk",
                    "target": d_perf,
                    "line": 27,
                    "anchor": "20 стеклянных флаконов",
                    "date": "2026-10-13",
                    "text": "Заказать 20 стеклянных флаконов к пятнице.",
                },
            ],
        })
        self.assertEqual(res2["appliedCount"], 2)
        self.assertFalse(res2["fileComplete"])
        self.assertTrue(inbox_file.exists())

        # Window 3 (final window 51..53): finishes file and automatically archives Inbox copy!
        w3 = self._mcp("inbox_read", {"action": "prepare_chunk", "window_size": 25, "overlap": 5})
        self.assertEqual(w3["status"], "ready")
        self.assertEqual(w3["file"]["window"], {"start": 51, "end": 53})

        res3 = self._mcp("inbox_manage", {
            "action": "apply_chunk",
            "chunk_id": w3["chunkId"],
            "default_context": True,
            "actions": [
                {
                    "kind": "direction_desk",
                    "target": d_pers,
                    "line": 52,
                    "anchor": "записаться к стоматологу",
                    "date": "2026-10-14",
                    "text": "Записаться к стоматологу на следующей неделе.",
                },
            ],
        })
        self.assertTrue(res3["fileComplete"])
        self.assertEqual(res1["source"], res2["source"])
        self.assertEqual(res2["source"], res3["source"])
        source = res3["source"]
        self.assertEqual(source["path"], f"Sources/Originals/{source['id']}.md")
        reopened = self._mcp("inbox_read", {"action": "original", "source_id": source["id"], "limit": 1})
        self.assertIn(transcript_lines[0], json.dumps(reopened["lines"], ensure_ascii=False))
        self.assertNotEqual(source["path"], res3["processedPath"])
        self.assertEqual(res3["remainingLines"], 0)
        self.assertIsNone(res3["nextStart"])
        # Original Inbox copy is now automatically archived to Archive/Inbox/!
        self.assertFalse(inbox_file.exists())
        self.assertTrue((self.root / "Archive/Inbox/sync-2026-10-12.md").exists())

        # Verify all 3 directions, project, and person card got exact sourced entries
        proj_u = project_updates.read_updates(self.root, self.proj_id, limit=5)
        self.assertEqual(len(proj_u["events"]), 1)
        self.assertTrue(proj_u["events"][0]["sources"][0]["available"])

        it_u = project_updates.read_updates(self.root, self.dir_it, limit=5)
        self.assertEqual(it_u["deskTotal"], 2)
        perf_u = project_updates.read_updates(self.root, self.dir_perfume, limit=5)
        self.assertEqual(len(perf_u["events"]), 1)
        self.assertEqual(perf_u["deskTotal"], 1)
        pers_u = project_updates.read_updates(self.root, self.dir_personal, limit=5)
        self.assertEqual(pers_u["deskTotal"], 1)

        irina_detail = people.People(self.root).detail(self.colleague_id)
        self.assertEqual(len(irina_detail["facts"]), 1)
        self.assertIn("нагрузочный контур", irina_detail["facts"][0]["text"])

        # Next prepare_chunk reports empty queue
        after = self._mcp("inbox_read", {"action": "prepare_chunk"})
        self.assertEqual(after["status"], "empty")

        # Vault integrity check is 100% clean
        report = vault_check.check_vault(self.root)
        self.assertEqual(report["issues"]["total"], 0, f"Unexpected vault_check issues: {report['issues']}")

    def test_hallucinated_anchor_falls_back_to_triage_and_blocks_archiving_until_resolved(self):
        inbox_file = self.root / "Inbox" / "short-note.md"
        inbox_file.write_text(
            "2026-10-15 — Парфюмерия: протестировали масло бергамота.\n"
            "2026-10-15 — ИТ-проекты: требуется проверка резервных копий.\n",
            encoding="utf-8",
        )
        w = self._mcp("inbox_read", {"action": "prepare_chunk", "window_size": 20})
        d_perf = next(d["code"] for d in w["directions"] if d["title"] == "Парфюмерия")
        d_it = next(d["code"] for d in w["directions"] if d["title"] == "ИТ-проекты")

        res = self._mcp("inbox_manage", {
            "action": "apply_chunk",
            "chunk_id": w["chunkId"],
            "actions": [
                {
                    "kind": "direction_event",
                    "target": d_perf,
                    "line": 1,
                    "anchor": "масло бергамота",
                    "date": "2026-10-15",
                    "text": "Протестировали масло бергамота.",
                },
                # Hallucinated anchor that does NOT exist on line 2 (or nearby)!
                {
                    "kind": "direction_desk",
                    "target": d_it,
                    "line": 2,
                    "anchor": "высадка марсохода на юпитер",
                    "date": "2026-10-15",
                    "text": "Выдуманная задача.",
                },
            ],
        })
        self.assertEqual(res["appliedCount"], 1)
        self.assertEqual(res["triageCount"], 1)
        self.assertNotIn("anchorMismatches", res)
        # Hallucinated item was NOT written to IT direction!
        self.assertEqual(project_updates.read_updates(self.root, self.dir_it)["deskTotal"], 0)
        # File stays in Inbox/ because an open technical triage item exists
        self.assertTrue(inbox_file.exists())

        # Mismatch emits a retryable technical invalid_quote triage, NOT an owner question; retry fixes it cleanly.
        q = res["triage"][0]
        self.assertEqual((q["triageKind"], q["reasonCode"], q["retryable"]), ("technical", "invalid_quote", True))
        retried = self._mcp("inbox_manage", {
            "action": "retry",
            "id": q["id"],
            "actions": [{
                "kind": "direction_desk",
                "direction": self.dir_it,
                "rule_revision": routing.Routing(self.root).rule(storage.read_record(self.dir_it_path))["revision"],
                "expected_revision": project_updates.read_updates(self.root, self.dir_it)["revision"],
                "line": 2,
                "quote": "2026-10-15 — ИТ-проекты: требуется проверка резервных копий.",
                "date": "2026-10-15",
                "text": "Выдуманная задача.",
            }],
        })
        self.assertEqual(retried["triage"], [])
        self.assertEqual(project_updates.read_updates(self.root, self.dir_it)["deskTotal"], 1)
        self.assertFalse(inbox_file.exists())
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

    def test_inbox_read_rejects_apply_chunk_and_detects_changed_file(self):
        inbox_file = self.root / "Inbox" / "mutable.md"
        inbox_file.write_text("2026-10-16 — Первая версия строки.\n", encoding="utf-8")
        w = self._mcp("inbox_read", {"action": "prepare_chunk"})

        # inbox_read must reject apply_chunk (read-only boundary)
        err = self.mcp.call_tool("inbox_read", {"action": "apply_chunk", "chunk_id": w["chunkId"], "actions": []})
        self.assertTrue(err.get("isError"))

        # Editing the file after prepare_chunk triggers ConflictError cleanly
        inbox_file.write_text("2026-10-16 — Изменённая версия строки.\n", encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            inbox_chunks.apply_chunk(self.root, chunk_id=w["chunkId"], actions=[{"kind": "context", "line": 1}])


if __name__ == "__main__":
    unittest.main()
