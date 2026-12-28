"""Black-box acceptance tests for P2 OKR/Plan scenarios L6-L9 and synthetic 3-direction examples/."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch
from typing import Any

from examples.okr_review_vault import generate as generate_okr_review_vault
from examples.okr_vault import generate as generate_okr_vault
from examples.planning_vault import generate as generate_planning_vault
from second_brain.core import storage
from second_brain.core.types import CYCLE_SEAL, PLAN_SCALARS
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr import api as okr_api
from second_brain.planning import api as planning_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
    from .vault_test_helpers import call_mcp, http_json_request
else:
    from cli_test_helpers import run_cli, run_cli_json
    from vault_test_helpers import call_mcp, http_json_request


class OkrSpecL6ToL9Tests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "Synthetic L6-L9")
        self.state_home = self.base / "op_state"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        self.httpd = server(self.root, 0, mode="work")
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)
        self.mcp = SecondBrainMCPServer(self.root)
        self.addCleanup(self.mcp.close)

        self.dir_it = self.cli("create", "direction", "ИТ-проекты")["id"]
        self.dir_life = self.cli("create", "direction", "Личная жизнь")["id"]
        self.dir_perf = self.cli("create", "direction", "Парфюмерия")["id"]

    def cli(self, *args: str) -> Any:
        return run_cli_json(self.root, *args)

    def http(self, path: str, payload: Any = None, *, status: int = 200) -> Any:
        return http_json_request(self.httpd, path, payload, expected_status=status)

    def test_l6_plan_order_and_okr_rename_sync_filename_across_views(self) -> None:
        plan = self.cli("plan-create", "Драфт L6", "--period", "2027-Q2", "--status", "draft", "--request-id", "l6-p")
        g1 = self.cli("okr-objective-create", "Цель 1", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "l6-g1")
        g2 = self.cli("okr-objective-create", "Цель 2", "--plan", plan["id"], "--direction", self.dir_perf, "--request-id", "l6-g2")

        # Create KR A ("КР 1.2") before KR B ("КР 1.5"), and a monthly_metric KR C ("Метрика").
        kr_a = self.cli("okr-create", "КР 1.2 · Второй по порядку", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "L6", "--request-id", "l6-a")
        kr_b = self.cli("okr-create", "КР 1.5 · Кандидат наверх", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "L6", "--request-id", "l6-b")
        kr_m = self.cli(
            "okr-create", "КР 1.7 · Метрика", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "L6",
            "--criteria-json", json.dumps([{"title": "Сборки", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "2"}]),
            "--request-id", "l6-m",
        )
        ref_note = self.cli("create", "note", "Заметка на КР 1.5", "--body", f"См. [КР](../Plans/OKR/{storage.quote(Path(kr_b['path']).name)}).")

        # Rename kr_b -> "КР 1.1 · Первый" with --sync-filename in draft, then order kr_b before kr_a and g2 before g1.
        ren = self.cli("okr-rename", "key_result", kr_b["id"], "КР 1.1 · Первый", "--revision", kr_b["revision"], "--sync-filename")
        self.assertEqual(ren["to"], "Plans/OKR/КР 1.1 · Первый.md")
        self.assertIn("%D0%9A%D0%A0%201.1", (self.root / ref_note["path"]).read_text(encoding="utf-8"))
        self.cli("okr-order", plan["id"], "--objective", g1["id"], "--results", kr_b["id"], kr_a["id"], "--revision", self.cli("plan-summary", plan["id"])["revision"])
        self.cli("okr-order", plan["id"], "--objectives", g2["id"], g1["id"], "--revision", self.cli("plan-summary", plan["id"])["revision"])

        # Verify ordering across okr.board, plan_outline, and delivery_report (monthly_metric band stays first inside g1).
        board = self.http(f"/api/plan/okr-board?id={plan['id']}")
        self.assertEqual([o["id"] for o in board["objectives"]], [g2["id"], g1["id"]])
        self.assertEqual([r["id"] for r in board["objectives"][1]["results"]], [kr_m["id"], kr_b["id"], kr_a["id"]])
        tree_items = self.cli("plan-tree", plan["id"])["items"]
        self.assertEqual([r["id"] for r in tree_items if r["kind"] == "objective"], [g2["id"], g1["id"]])
        self.assertEqual([r["id"] for r in tree_items if r["kind"] == "result" and r["parentKey"] == "objective/" + g1["id"]], [kr_m["id"], kr_b["id"], kr_a["id"]])
        report = self.http(f"/api/plan/report?id={plan['id']}")
        self.assertEqual([o["id"] for o in report["objectives"]], [g2["id"], g1["id"]])
        self.assertEqual([r["id"] for r in report["objectives"][1]["results"]], [kr_m["id"], kr_b["id"], kr_a["id"]])
        self.assertEqual(vault_api.check_vault(self.root, links=True)["issues"]["total"], 0)

    def test_l7_batch_weights_atomic_create_and_report_polish(self) -> None:
        plan = self.cli("plan-create", "OKR Q1 2027", "--period", "2027-Q1", "--status", "active", "--request-id", "l7-p")
        g2 = self.cli("okr-objective-create", "Цель 2", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "l7-g2")
        t1 = self.cli("task-create", "Задача L7", "--direction", self.dir_it)
        self.cli("gantt-outcome", plan["id"], "objective/" + g2["id"], "--mode", "deadline", "--due-quarter", "2027-Q1", "--actor", "manual", "--revision", self.cli("gantt-outcomes", plan["id"])["revision"])

        # Create 6 KRs atomically via HTTP /api/plan/okr/create (test idempotency and rollback on invalid criteria).
        krs = []
        for idx in range(1, 7):
            payload = {
                "objectiveId": g2["id"], "title": f"КР 2.{idx}", "krKind": "deadline",
                "taskIds": [t1["id"]] if idx == 1 else [], "reason": "Состав L7", "requestId": f"l7-kr-{idx}",
            }
            created = self.http("/api/plan/okr/create", payload)
            replayed = self.http("/api/plan/okr/create", payload)
            self.assertEqual(replayed["id"], created["id"])
            self.assertTrue(replayed["replayed"])
            krs.append(created)

        before_files = set((self.root / "Plans" / "OKR").glob("*.md"))
        self.http("/api/plan/okr/create", {
            "objectiveId": g2["id"], "title": "Откат", "krKind": "monthly_metric", "reason": "Ошибка",
            "requestId": "l7-bad", "criteria": [{"title": "x", "kind": "boolean", "proportional": True}],
        }, status=400)
        self.assertEqual(set((self.root / "Plans" / "OKR").glob("*.md")), before_files)

        # Reject sum != 1.0 unless allowPartial=True, then apply batch weights summing to 1.0.
        bad_weights = json.dumps([{"id": k["id"], "weight": "0.1"} for k in krs])
        bad_res = run_cli(self.root, "okr-weights", "--scope", "objective", "--owner", g2["id"], "--weights-json", bad_weights)
        self.assertNotEqual(bad_res.returncode, 0)

        weights = ["0.2", "0.2", "0.2", "0.2", "0.1", "0.1"]
        prev = self.cli("okr-weights", "--scope", "objective", "--owner", g2["id"],
                        "--weights-json", json.dumps([{"id": k["id"], "weight": w} for k, w in zip(krs, weights)]), "--preview")
        self.cli("okr-weights", "--scope", "objective", "--owner", g2["id"],
                 "--weights-json", json.dumps([{"id": k["id"], "weight": w} for k, w in zip(krs, weights)]), "--token", prev["token"])

        rep = self.http(f"/api/plan/report?id={plan['id']}")
        self.assertEqual((rep["period"], rep["status"]), ("2027-Q1", "active"))
        self.assertEqual([r["weight"] for r in rep["objectives"][0]["results"]], weights)
        self.assertEqual(rep["objectives"][0]["outcome"]["dueQuarter"], "2027-Q1")

    def test_l8_owner_confirmed_outcome_manual_protection_and_ops_undo(self) -> None:
        plan = self.cli("plan-create", "План L8", "--period", "2026-Q4", "--status", "active", "--request-id", "l8-p")
        g1 = self.cli("okr-objective-create", "Цель L8", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "l8-g1")
        kr = self.cli("okr-create", "КР L8", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "L8", "--request-id", "l8-kr")

        # 1. gantt-outcome --owner-confirmed --reason without dummy sources succeeds when before.actor != "manual".
        out_res = self.cli(
            "gantt-outcome", plan["id"], "result/" + kr["id"], "--mode", "deadline",
            "--start", "2026-10-05", "--due", "2026-11-20",
            "--owner-confirmed", "--reason", "Утверждено владельцем на защите драфта",
            "--revision", self.cli("gantt-outcomes", plan["id"])["revision"],
        )
        self.assertEqual((out_res["outcome"]["start"], out_res["outcome"]["due"]), ("2026-10-05", "2026-11-20"))

        # Undo gantt.outcome via ops undo -> dates cleanly revert to unset.
        ops = self.cli("ops", "list", "--limit", "20")["items"]
        out_op = next(o for o in ops if o["command"] == "gantt.outcome")
        u_prev = self.cli("ops", "undo", out_op["opId"])
        self.cli("ops", "undo", out_op["opId"], "--apply", u_prev["previewRevision"], "--request-id", "l8-undo-out")
        reverted = self.cli("gantt-outcomes", plan["id"])["items"][1]["outcome"]
        self.assertEqual((reverted["start"], reverted["due"]), (None, None))

        # 2. Manual decision (actor="manual") remains strictly protected against AI overwrite even with ownerConfirmed=True.
        self.cli(
            "gantt-outcome", plan["id"], "result/" + kr["id"], "--mode", "deadline",
            "--due", "2026-12-01", "--actor", "manual", "--reason", "Ручной срок владельца",
            "--revision", self.cli("gantt-outcomes", plan["id"])["revision"],
        )
        rev_manual = self.cli("gantt-outcomes", plan["id"])["revision"]
        ai_cli = run_cli(
            self.root, "gantt-outcome", plan["id"], "result/" + kr["id"], "--mode", "deadline",
            "--due", "2026-12-15", "--owner-confirmed", "--reason", "AI попытка", "--revision", rev_manual,
        )
        self.assertNotEqual(ai_cli.returncode, 0)
        self.assertIn("вручную", ai_cli.stderr)
        ai_mcp = self.mcp.call_tool("plan_gantt", {
            "action": "set_outcome", "id": plan["id"], "owner_key": "result/" + kr["id"], "mode": "deadline",
            "due": "2026-12-15", "owner_confirmed": True, "reason": "AI попытка", "revision": rev_manual,
        })
        self.assertTrue(ai_mcp["isError"])

        # 3. Undo plan.close cleanly restores open active plan (and removes CYCLE_SEAL).
        close_prev = self.cli("plan-close", plan["id"])
        closed = self.cli("plan-close", plan["id"], "--apply", close_prev["revision"])
        self.assertEqual(closed["status"], "closed")
        close_op = next(o for o in self.cli("ops", "list", "--limit", "20")["items"] if o["command"] == "plan.close")
        cu_prev = self.cli("ops", "undo", close_op["opId"])
        self.assertTrue(cu_prev["canUndo"])
        self.cli("ops", "undo", close_op["opId"], "--apply", cu_prev["previewRevision"], "--request-id", "l8-undo-close")
        self.assertEqual(self.cli("plan-summary", plan["id"])["status"], "active")
        plan_path = self.root / closed["path"]
        plan_rec, _ = storage.parse_record(plan_path, plan_path.read_bytes(), kinds=("plan",), optional_scalars=PLAN_SCALARS)
        self.assertNotIn(CYCLE_SEAL, plan_rec["field_lines"])

    def test_l9_plan_carryover_from_closed_plan_preserves_snapshot(self) -> None:
        src_plan = self.cli("plan-create", "OKR Q4 2026", "--period", "2026-Q4", "--status", "active", "--request-id", "l9-p")
        g1 = self.cli("okr-objective-create", "Цель Q4", "--plan", src_plan["id"], "--direction", self.dir_it, "--request-id", "l9-g1")
        t_open = self.cli("task-create", "Открытая инициатива", "--direction", self.dir_it, "--due", "2026-12-10")
        t_done = self.cli("task-create", "3.1.х1 Завершённая", "--direction", self.dir_it, "--due", "2026-12-01")
        self.cli("plan-add", src_plan["id"], t_open["id"])
        self.cli("plan-add", src_plan["id"], t_done["id"])
        # Mark t_done finished using ONLY completed scalar (no status field).
        dp = planning_api.Planning(self.root).find("task", t_done["id"])[0]
        d_raw = dp.read_bytes()
        d_rec, d_hdr = storage.parse_record(dp, d_raw, kinds=("task",))
        dp.write_bytes(storage.patch_header(d_hdr, d_rec, {"completed": "2026-12-05"}) + d_raw[len(d_hdr):])

        self.cli("task-readiness", t_open["id"], "--date", "2026-12-10", "--kind", "fact", "--value", "73.2300000000000000006", "--actor", "manual", "--reason", "Точность", "--revision", t_open["revision"])
        kr1 = self.cli(
            "okr-create", "КР Метрика", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "L9",
            "--task-ids", f"{t_open['id']},{t_done['id']}",
            "--criteria-json", json.dumps([{"title": "Сборки", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "5"}]),
            "--request-id", "l9-kr1",
        )
        kr2 = self.cli("okr-create", "КР Этап", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "L9", "--task", t_open["id"], "--request-id", "l9-kr2")
        src_note = self.cli("create", "note", "Факт Q4", "--body", "2026-11-30 сборок 6 шт.", "--direction", self.dir_it)
        src_line = storage.read_record(self.root / src_note["path"])["body_start"]
        self.cli("okr-criterion-measure", kr1["id"], kr1["criteria"][0]["id"], "--value", "6", "--date", "2026-11-30", "--source", src_note["path"], "--line", str(src_line), "--revision", kr1["revision"])
        self.cli("okr-weight", kr1["id"], "--task", t_open["id"], "--value", "1", "--revision", self.cli("okr-show", kr1["id"])["revision"])
        self.cli("okr-weight", kr1["id"], "--value", "0.5", "--revision", self.cli("okr-show", kr1["id"])["revision"])
        self.cli("okr-weight", kr2["id"], "--task", t_open["id"], "--value", "1", "--revision", self.cli("okr-show", kr2["id"])["revision"])
        self.cli("okr-weight", kr2["id"], "--value", "0.5", "--revision", self.cli("okr-show", kr2["id"])["revision"])

        c_prev = self.cli("plan-close", src_plan["id"])
        closed = self.cli("plan-close", src_plan["id"], "--apply", c_prev["revision"])
        closed_bytes = (self.root / closed["path"]).read_bytes()

        co_prev = self.cli("plan-carryover", src_plan["id"], "--period", "2027-Q1", "--title", "Драфт Q1 2027", "--preview")
        co_res = self.cli("plan-carryover", src_plan["id"], "--period", "2027-Q1", "--title", "Драфт Q1 2027", "--token", co_prev["token"], "--request-id", "l9-co")
        self.assertEqual((co_res["status"], co_res["period"]), ("draft", "2027-Q1"))
        self.assertEqual((self.root / closed["path"]).read_bytes(), closed_bytes)

        board = self.http(f"/api/plan/okr-board?id={co_res['targetPlanId']}")
        self.assertEqual(len(board["objectives"][0]["results"]), 2)
        new_kr1 = board["objectives"][0]["results"][0]
        self.assertEqual(new_kr1["taskIds"], [t_open["id"]])
        self.assertNotIn(t_done["id"], [t["id"] for t in board["items"]])
        self.assertEqual(new_kr1["criteria"][0]["title"], "Сборки")
        self.assertIsNone(new_kr1["criteria"][0]["measurement"])
        self.assertEqual(vault_api.check_vault(self.root, links=True)["issues"]["total"], 0)

    def test_examples_three_directions_end_to_end_p0_to_p2(self) -> None:
        # 1. Verify all 3 synthetic 3-direction example vaults generate cleanly and pass check_vault.
        for idx, gen in enumerate((generate_okr_vault, generate_okr_review_vault, generate_planning_vault)):
            dest = self.base / f"ex_{idx}"
            gen(dest)
            self.assertEqual(vault_api.check_vault(dest, links=True)["issues"]["total"], 0)

        # 2. Exercise full P0-P2 flow on the 3-direction okr_vault ("Управление ИТ-проектами", "Личная жизнь", "Парфюмерия").
        ex_root = self.base / "ex_flow"
        generate_okr_vault(ex_root)
        dirs = {r["title"]: r["id"] for _, r in storage.iter_records(ex_root) if r["type"] == "direction"}
        self.assertEqual(set(dirs), {"Управление ИТ-проектами", "Личное", "Парфюмерия"})

        ex_cli = lambda *a: run_cli_json(ex_root, *a)
        draft = ex_cli("plan-create", "Драфт 3 направления", "--period", "2027-Q1", "--status", "draft", "--request-id", "ex-p")
        g_it = ex_cli("okr-objective-create", "Надёжность ИТ", "--plan", draft["id"], "--direction", dirs["Управление ИТ-проектами"], "--request-id", "ex-git")
        g_life = ex_cli("okr-objective-create", "Личный ритм", "--plan", draft["id"], "--direction", dirs["Личное"], "--request-id", "ex-glife")
        g_perf = ex_cli("okr-objective-create", "Ароматная серия", "--plan", draft["id"], "--direction", dirs["Парфюмерия"], "--request-id", "ex-gperf")

        kr1 = ex_cli("okr-create", "КР ИТ", "--objective-id", g_it["id"], "--kr-kind", "monthly_metric", "--reason", "Ex",
                     "--criteria-json", json.dumps([{"title": "Прогоны", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "3"}]), "--request-id", "ex-kr1")
        kr2 = ex_cli("okr-create", "КР Переносимый", "--objective-id", g_life["id"], "--kr-kind", "deadline", "--reason", "Ex", "--request-id", "ex-kr2")
        kr3 = ex_cli("okr-create", "КР Парфюм", "--objective-id", g_perf["id"], "--kr-kind", "deadline", "--reason", "Ex", "--request-id", "ex-kr3")

        ex_cli("okr-move", kr2["id"], "--to-objective", g_perf["id"], "--allow-direction-change", "--revision", kr2["revision"])
        ex_cli("okr-weights", "--scope", "objective", "--owner", g_perf["id"],
               "--weights-json", json.dumps([{"id": kr2["id"], "weight": "0.5"}, {"id": kr3["id"], "weight": "0.5"}]))
        ex_cli("okr-order", draft["id"], "--objectives", g_perf["id"], g_it["id"], g_life["id"], "--revision", ex_cli("plan-summary", draft["id"])["revision"])
        act = ex_cli("plan-activate", draft["id"], "--revision", ex_cli("plan-summary", draft["id"])["revision"], "--request-id", "ex-act", "--as-of", "2026-10-01")
        self.assertEqual(act["status"], "active")

        note = ex_cli("create", "note", "Замер Ex", "--body", "2026-10-20 пройдено 4 шт.", "--direction", dirs["Управление ИТ-проектами"])
        line = storage.read_record(ex_root / note["path"])["body_start"]
        ex_cli("okr-criterion-measure", kr1["id"], kr1["criteria"][0]["id"], "--value", "4", "--date", "2026-10-20",
               "--source", note["path"], "--line", str(line), "--display-note", "Окт ок", "--revision", kr1["revision"])
        rep = planning_api.GanttReport(ex_root).view(draft["id"], "2026-11-15")
        self.assertEqual([o["id"] for o in rep["objectives"]], [g_perf["id"], g_it["id"], g_life["id"]])
        close_prev = ex_cli("plan-close", draft["id"])
        ex_cli("plan-close", draft["id"], "--apply", close_prev["revision"])
        co_prev = ex_cli("plan-carryover", draft["id"], "--period", "2027-Q2", "--title", "Следующий 3-напр", "--preview")
        ex_cli("plan-carryover", draft["id"], "--period", "2027-Q2", "--title", "Следующий 3-напр", "--token", co_prev["token"])
        self.assertEqual(vault_api.check_vault(ex_root, links=True)["issues"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
