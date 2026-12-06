"""Regression and acceptance tests for Pilot Benchmark Neon vs Hydrogen improvements (Waves 1-3)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from second_brain import (
    cycles,
    direction_analytics,
    mcp_schemas,
    mcp_server,
    okr,
    okr_links,
    people,
    planning,
    project_updates,
    search,
    skills_install,
    storage,
    vault_check,
)


REPO = Path(__file__).resolve().parents[1]


class BenchmarkImprovementsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault", language="ru")
        self.dir_it_path = storage.create(self.root, "direction", "ИТ-инфраструктура")
        self.dir_personal_path = storage.create(self.root, "direction", "Личное")
        self.dir_perfume_path = storage.create(self.root, "direction", "Парфюмерия")
        self.dir_it = storage.read_record(self.dir_it_path)["id"]
        self.dir_personal = storage.read_record(self.dir_personal_path)["id"]
        self.dir_perfume = storage.read_record(self.dir_perfume_path)["id"]
        self.srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru")
        self.addCleanup(self.srv.close)

    def _mcp(self, name: str, args: dict) -> dict:
        res = self.srv.call_tool(name, args)
        self.assertFalse(res["isError"], f"MCP {name}({args}) failed: {res}")
        return res["structuredContent"]

    def _cli(self, *args: str, check: bool = True):
        proc = subprocess.run(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), *args],
            cwd=REPO,
            capture_output=True,
            text=True,
        )
        if check and proc.returncode != 0:
            raise AssertionError(f"CLI {args} failed ({proc.returncode}): {proc.stderr or proc.stdout}")
        return proc

    def _source(self, path: Path, needle: str) -> dict:
        lines = path.read_text(encoding="utf-8").splitlines()
        line = next(i + 1 for i, txt in enumerate(lines) if needle in txt)
        return {"path": path.relative_to(self.root).as_posix(), "line": line, "quote": needle}

    def test_wave1_limits_100_read_lines_200_600_cli_parity_and_privacy_guardrails(self):
        # 1. Privacy rules are present in MCP instructions and generated AGENTS.md (ru & en).
        self.assertIn("PRIVACY BARRIER", mcp_schemas.SERVER_INSTRUCTIONS)
        self.assertIn("People/*.md", mcp_schemas.SERVER_INSTRUCTIONS)
        self.assertIn("People/*.md", skills_install._agents_instructions("ru").decode("utf-8"))
        self.assertIn("People/*.md", skills_install._agents_instructions("en").decode("utf-8"))

        # 2. Limit ceiling unified to 100 across MCP & CLI; 101 fails cleanly.
        for i in range(25):
            storage.create(self.root, "note", f"Заметка {i:02d}", f"Факт альфа {i}", direction=self.dir_it)
        page_30 = self._mcp("record_get", {"type": "note", "limit": 30})
        self.assertEqual(len(page_30["items"]), 25)
        self.assertFalse(page_30["truncated"])
        self.assertTrue(self.srv.call_tool("record_get", {"type": "note", "limit": 101})["isError"])

        cli_brief = json.loads(self._cli("search", "альфа", "--brief", "--scopes", "note", "--directions", self.dir_it, "--limit", "30").stdout)
        self.assertEqual(cli_brief["total"], 25)
        self.assertNotEqual(self._cli("search", "альфа", "--brief", "--limit", "101", check=False).returncode, 0)

        # 3. read_lines single up to 200 lines & batch up to 15 items / 600 lines.
        big = self.root / "Inbox" / "long.txt"
        big.write_text("\n".join(f"строка {i}" for i in range(1, 251)) + "\n", encoding="utf-8")
        r200 = self._mcp("read_lines", {"path": "Inbox/long.txt", "start": 1, "end": 200})
        self.assertEqual((r200["start"], r200["end"]), (1, 200))
        self.assertTrue(r200["text"].startswith("1: строка 1"))
        self.assertTrue(self.srv.call_tool("read_lines", {"path": "Inbox/long.txt", "start": 1, "end": 201})["isError"])

        batch_ok = self._mcp("read_lines", {"items": [{"path": "Inbox/long.txt", "start": 1, "end": 40}] * 15})
        self.assertEqual((batch_ok["total"], batch_ok["errors"]), (15, 0))
        self.assertTrue(self.srv.call_tool("read_lines", {"items": [{"path": "Inbox/long.txt", "start": 1, "end": 40}] * 16})["isError"])
        self.assertTrue(
            self.srv.call_tool(
                "read_lines",
                {"items": [{"path": "Inbox/long.txt", "start": 1, "end": 200}] * 3 + [{"path": "Inbox/long.txt", "start": 1, "end": 1}]},
            )["isError"]
        )

        # 4. CLI read uses unified read_lines: supports --start/--end/--numbered, soft end clamp, and blocks People private lines.
        cli_read = self._cli("read", "Inbox/long.txt", "--start", "240", "--end", "350", "--numbered").stdout
        self.assertIn("240: строка 240", cli_read)
        self.assertIn("250: строка 250", cli_read)

        # CLI overview --attention parity
        att = json.loads(self._cli("overview", "--attention", "--limit", "5").stdout)
        self.assertIn("inboxNew", att)

        # People privacy check in CLI read
        person = self._mcp("people_manage", {"action": "create", "kind": "person", "name": "Тестовый Коллега"})
        # Direct range read on People/*.md via CLI must fail!
        bad_people_read = self._cli("read", person["path"], "1", "20", check=False)
        self.assertNotEqual(bad_people_read.returncode, 0)
        # CLI person --id alias works
        cli_person = json.loads(self._cli("person", "--id", person["id"], "--limit", "25").stdout)
        self.assertEqual(cli_person["id"], person["id"])

    def test_wave2_smart_objective_id_auto_plan_optional_dates_and_compact_mcp(self):
        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)

        # 0 active plans -> clear error when plan_id omitted
        err0 = self.srv.call_tool("okr_read", {"action": "board"})
        self.assertTrue(err0["isError"])
        self.assertIn("Нет активного плана", err0["content"][0]["text"])

        # Create 1 active plan + 1 closed plan -> auto-selection picks the single active plan!
        closed_plan = plan_svc.create_plan("OKR Q3 2026")
        cyc = cycles.Cycles(self.root)
        cyc.close(closed_plan["id"], cyc.preview(closed_plan["id"])["revision"])

        active_plan = plan_svc.create_plan("OKR Q4 2026")
        goal = kr_svc.create_objective("Надёжность инфраструктуры", plan_id=active_plan["id"], direction=self.dir_it)
        t1 = plan_svc.create_task("Провести стресс-тест PostgreSQL", direction=self.dir_it, due="2026-12-10")
        kr = kr_svc.create("PostgreSQL держит пик", objective_id=goal["id"], target=100, unit="%", task_ids=[t1["id"]])

        # Auto-selected single active plan in MCP okr_read/plan_read AND CLI okr-plan/okr-progress/plan-readiness/plan-show
        board_compact = self._mcp("okr_read", {"action": "board"})
        self.assertEqual(board_compact["plan"]["id"], active_plan["id"])
        self.assertTrue(board_compact["compact"])
        board_full = self._mcp("okr_read", {"action": "board", "compact": False})
        self.assertLess(
            len(json.dumps(board_compact, ensure_ascii=False, separators=(",", ":")).encode()),
            len(json.dumps(board_full, ensure_ascii=False, separators=(",", ":")).encode()),
        )

        view_compact = self._mcp("plan_read", {"action": "view"})
        self.assertEqual(view_compact["id"], active_plan["id"])
        self.assertTrue(view_compact["compact"])
        prog = self._mcp("okr_read", {"action": "progress"})
        self.assertEqual(prog["id"], active_plan["id"])
        tree = self._mcp("plan_read", {"action": "tree"})
        self.assertEqual(tree["plan"], active_plan["id"])
        readiness = self._mcp("plan_read", {"action": "task_readiness"})
        self.assertEqual(readiness["planId"], active_plan["id"])

        self.assertEqual(json.loads(self._cli("okr-plan").stdout)["plan"]["id"], active_plan["id"])
        self.assertEqual(json.loads(self._cli("okr-progress").stdout)["id"], active_plan["id"])
        self.assertEqual(json.loads(self._cli("plan-readiness").stdout)["planId"], active_plan["id"])
        self.assertEqual(json.loads(self._cli("plan-show").stdout)["id"], active_plan["id"])

        # Smart Objective ID handling in okr_read(show) AND CLI okr-show
        obj_show = self._mcp("okr_read", {"action": "show", "id": goal["id"]})
        self.assertEqual(obj_show["kind"], "objective")
        self.assertEqual(obj_show["id"], goal["id"])
        self.assertEqual(obj_show["keyResultsTotal"], 1)
        self.assertEqual(obj_show["keyResults"][0]["id"], kr["id"])

        cli_obj = json.loads(self._cli("okr-show", goal["id"]).stdout)
        self.assertEqual(cli_obj["kind"], "objective")
        self.assertEqual(cli_obj["keyResultsTotal"], 1)

        # Optional start/end in unpackaged_activity + compact period_events / project_updates / vault_search
        long_quote = "Очень подробный протокол встречи с множеством деталей " + ("контекст " * 60) + "УНИКАЛЬНЫЙМАРКЕР2026 завершение протокола."
        note = storage.create(self.root, "note", "Большой протокол", f"2026-10-12 — {long_quote}\n", direction=self.dir_it)
        d_rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="event",
            text="Зафиксировали внеплановый замер по протоколу.",
            date="2026-10-12",
            sources=[self._source(note, f"2026-10-12 — {long_quote[:120]}")],
            revision=d_rev,
        )

        # unpackaged_activity works WITHOUT start/end!
        unp = self._mcp("plan_read", {"action": "unpackaged_activity", "direction": self.dir_it})
        self.assertGreaterEqual(unp["summary"]["directionEvents"], 1)
        # Compact sources omit full verbatim quote
        self.assertNotIn("quote", unp["items"][0]["sources"][0])
        unp_full = self._mcp("plan_read", {"action": "unpackaged_activity", "direction": self.dir_it, "compact": False})
        self.assertIn("quote", unp_full["items"][0]["sources"][0])

        # CLI unpackaged-activity without --start/--end works too
        cli_unp = json.loads(self._cli("unpackaged-activity", "--direction", self.dir_it).stdout)
        self.assertEqual(cli_unp["summary"]["directionEvents"], unp["summary"]["directionEvents"])

        # period_events compact drops duplicate items[] and shrinks source quotes dramatically
        pe_comp = self._mcp("report_read", {"action": "period_events", "start": "2026-10-01", "end": "2026-10-31"})
        self.assertNotIn("items", pe_comp)
        self.assertIn("groups", pe_comp)
        self.assertNotIn("quote", pe_comp["groups"][0]["events"][0]["sources"][0])
        pe_full = self._mcp("report_read", {"action": "period_events", "start": "2026-10-01", "end": "2026-10-31", "compact": False})
        self.assertIn("items", pe_full)
        self.assertIn("quote", pe_full["groups"][0]["events"][0]["sources"][0])
        self.assertLess(
            len(json.dumps(pe_comp, ensure_ascii=False).encode()) * 2,
            len(json.dumps(pe_full, ensure_ascii=False).encode()),
        )

        # project_updates compact via plan_read preserves revision but strips giant source quote/ref/section
        pu_comp = self._mcp("plan_read", {"action": "project_updates", "id": self.dir_it})
        self.assertTrue(pu_comp.get("revision"))
        self.assertNotIn("quote", pu_comp["events"][0]["sources"][0])
        self.assertNotIn("section", pu_comp["events"][0]["sources"][0])

        # vault_search compact centers snippet around query match and caps length around ~300 chars
        vs_comp = self._mcp("vault_search", {"query": "УНИКАЛЬНЫЙМАРКЕР2026"})
        self.assertEqual(len(vs_comp["items"]), 1)
        snippet = vs_comp["items"][0]["text"]
        self.assertIn("УНИКАЛЬНЫЙМАРКЕР2026", snippet)
        self.assertLessEqual(len(snippet), 305)
        vs_full = self._mcp("vault_search", {"query": "УНИКАЛЬНЫЙМАРКЕР2026", "compact": False})
        self.assertGreater(len(vs_full["items"][0]["text"]), 500)

        # Adding a 2nd active plan makes omitted plan_id error out listing both active plans!
        plan2 = plan_svc.create_plan("OKR Q1 2027")
        err2 = self.srv.call_tool("okr_read", {"action": "board"})
        self.assertTrue(err2["isError"])
        msg2 = err2["content"][0]["text"]
        self.assertIn(active_plan["id"], msg2)
        self.assertIn(plan2["id"], msg2)

    def test_wave3_work_suggestions_universal_idf_and_entity_conflict_guard(self):
        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        plan = plan_svc.create_plan("OKR Q4 2026")

        # --- Direction 1: IT infrastructure with 3 sibling KRs under 1 goal ---
        g_it = kr_svc.create_objective("Провести нагрузочные тесты баз данных в Salt", plan_id=plan["id"], direction=self.dir_it)
        p_pg = storage.read_record(storage.create(self.root, "project", "PostgreSQL в Salt", direction=self.dir_it))["id"]
        p_rp = storage.read_record(storage.create(self.root, "project", "Тестирование RedPanda в Salt", direction=self.dir_it))["id"]
        t_pg = plan_svc.create_task("Согласовать объём теста PostgreSQL и стенд в Salt", direction=self.dir_it, project=p_pg)
        t_rp = plan_svc.create_task("Провести нагрузочный прогон RedPanda в Salt", direction=self.dir_it, project=p_rp)
        t_s3 = plan_svc.create_task("Подготовить сравнительный тест S3 в Salt", direction=self.dir_it)

        kr_rp = kr_svc.create("Проведено нагрузочное тестирование RedPanda в Salt", objective_id=g_it["id"], task_ids=[t_rp["id"]])
        kr_s3 = kr_svc.create("Проведено сравнительное нагрузочное тестирование S3", objective_id=g_it["id"], task_ids=[t_s3["id"]])
        kr_pg = kr_svc.create("Проведено нагрузочное тестирование PostgreSQL в Salt", objective_id=g_it["id"], task_ids=[t_pg["id"]])
        okr_links.set_connection(kr_svc, kr_pg["id"], p_pg, kind="project", present=True, revision=kr_svc.show(kr_pg["id"])["revision"])
        okr_links.set_connection(kr_svc, kr_rp["id"], p_rp, kind="project", present=True, revision=kr_svc.show(kr_rp["id"])["revision"])

        # Off-plan competing IT projects & tasks (must NOT falsely attach to PostgreSQL / RedPanda / S3!)
        p_mongo = storage.read_record(storage.create(self.root, "project", "MongoDB в Salt", direction=self.dir_it))["id"]
        p_vm = storage.read_record(storage.create(self.root, "project", "Нагрузочное тестирование VictoriaMetrics", direction=self.dir_it))["id"]
        p_kube = storage.read_record(storage.create(self.root, "project", "Куб в Salt", direction=self.dir_it))["id"]
        t_mongo_scope = plan_svc.create_task("Решение заказчиков: объём теста MongoDB 8 и стенд", direction=self.dir_it, project=p_mongo)
        t_mongo_cmp = plan_svc.create_task("MongoDB 8 против текущей: сравнительный тест и вывод", direction=self.dir_it, project=p_mongo)

        # Genuine S3 desk item (MUST route to kr_s3, NOT kr_rp!)
        note_it = storage.create(self.root, "note", "Синк инфры", "2026-10-15 — Отслеживать заявку Salt №453 на метрики S3.\n", direction=self.dir_it)
        d_it_rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        project_updates.write_update(
            self.root, self.dir_it, field="desk",
            text="Отслеживать оценку Salt по запросу №453 на метрики S3",
            date="2026-10-15",
            sources=[self._source(note_it, "2026-10-15 — Отслеживать заявку Salt №453 на метрики S3.")],
            revision=d_it_rev,
        )

        # --- Direction 2: Perfumery with 2 sibling KRs (domain-agnostic check!) ---
        g_perf = kr_svc.create_objective("Утвердить зимние формулы проб", plan_id=plan["id"], direction=self.dir_perfume)
        t_cedar = plan_svc.create_task("Собрать серию проб кедра на стенде мацерации", direction=self.dir_perfume)
        t_berg = plan_svc.create_task("Собрать серию проб бергамота на стенде мацерации", direction=self.dir_perfume)
        kr_cedar = kr_svc.create("Утверждена формула аккорда кедра", objective_id=g_perf["id"], task_ids=[t_cedar["id"]])
        kr_berg = kr_svc.create("Утверждена формула аккорда бергамота", objective_id=g_perf["id"], task_ids=[t_berg["id"]])

        p_vet = storage.read_record(storage.create(self.root, "project", "Экспериментальная формула ветивера", direction=self.dir_perfume))["id"]
        t_vet = plan_svc.create_task("Подготовить серию проб ветивера и сравнительный вывод", direction=self.dir_perfume, project=p_vet)
        note_perf = storage.create(self.root, "note", "Лаборатория", "2026-10-16 — Уточнить концентрацию кедра после выдержки.\n", direction=self.dir_perfume)
        d_perf_rev = project_updates.read_updates(self.root, self.dir_perfume)["revision"]
        project_updates.write_update(
            self.root, self.dir_perfume, field="desk",
            text="Уточнить концентрацию кедра после выдержки",
            date="2026-10-16",
            sources=[self._source(note_perf, "2026-10-16 — Уточнить концентрацию кедра после выдержки.")],
            revision=d_perf_rev,
        )

        sug = direction_analytics.work_suggestions(self.root, plan_id=plan["id"], limit=50)
        cands = sug["okrCandidates"]

        # Verify ZERO false positives in IT!
        self.assertFalse(any(c.get("taskId") == t_mongo_scope["id"] for c in cands), f"False MongoDB scope match: {cands}")
        self.assertFalse(any(c.get("taskId") == t_mongo_cmp["id"] for c in cands), f"False MongoDB cmp match: {cands}")
        self.assertFalse(any(c.get("projectId") == p_vm for c in cands), f"False VictoriaMetrics match: {cands}")
        self.assertFalse(any(c.get("projectId") == p_kube for c in cands), f"False Kube match: {cands}")
        self.assertFalse(any(c.get("projectId") == p_mongo for c in cands), f"False MongoDB project match: {cands}")

        # Verify S3 desk item routes to S3 KR (not RedPanda)!
        s3_hit = next((c for c in cands if c["kind"] == "direction_desk" and "S3" in c.get("text", "")), None)
        self.assertIsNotNone(s3_hit, f"Expected S3 desk hit in {cands}")
        self.assertEqual(s3_hit["krId"], kr_s3["id"])

        # Verify ZERO false positives in Perfumery AND true positive for Cedar!
        self.assertFalse(any(c.get("projectId") == p_vet for c in cands), f"False Vetiver project match: {cands}")
        self.assertFalse(any(c.get("taskId") == t_vet["id"] for c in cands), f"False Vetiver task match: {cands}")
        cedar_hit = next((c for c in cands if c["kind"] == "direction_desk" and "кедра" in c.get("text", "")), None)
        self.assertIsNotNone(cedar_hit, f"Expected Cedar desk hit in {cands}")
        self.assertEqual(cedar_hit["krId"], kr_cedar["id"])

        # Vault check remains clean
        chk = vault_check.check_vault(self.root)
        self.assertEqual(chk["status"], "ok", chk)


if __name__ == "__main__":
    unittest.main()
