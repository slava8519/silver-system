"""Integration tests for P2.2: plan-carryover backend, CLI/HTTP/MCP parity, ops undo, and empty-plan Gantt report bounds."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from typing import Any
from unittest.mock import patch

from second_brain.__main__ import command_line, run
from second_brain.core import storage
from second_brain.core.api import ConflictError
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr import api as okr_api
from second_brain.planning import api as planning_api
from second_brain.vault import api as vault_api


class PlanCarryoverTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "Vault")
        self.state_home = self.base / "op_state"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        self.parser = command_line()
        self.httpd = server(self.root, 0, mode="work")
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)
        self.mcp = SecondBrainMCPServer(self.root)
        self.addCleanup(self.mcp.close)

        self.dir_it = self.cli("create", "direction", "IT")["id"]
        self.proj = self.cli("create", "project", "Core", "--direction", self.dir_it)["id"]

    def cli(self, *args: str) -> Any:
        return run(self.parser.parse_args(["--vault", str(self.root), *args]))

    def http(self, path: str, data: dict[str, Any] | None = None, status: int = 200) -> dict[str, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            conn.request(
                "GET" if data is None else "POST", path,
                body=None if data is None else json.dumps(data),
                headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.httpd.server_port}",
                         "X-Brain-Vault": self.httpd.vault_binding},
            )
            resp = conn.getresponse()
            body: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, status, body)
            return body
        finally:
            conn.close()

    def mcp_call(self, tool: str, args: dict[str, Any], *, expect_error: bool = False) -> dict[str, Any]:
        reply = self.mcp.call_tool(tool, args)
        if expect_error:
            self.assertTrue(reply["isError"], reply)
            return reply
        self.assertFalse(reply["isError"], reply)
        return dict(reply["structuredContent"])

    def _seed_q4_plan(self) -> dict[str, Any]:
        p = planning_api.Planning(self.root)
        src = p.create_plan("План Q4 2026", period="2026-Q4", status="active")
        plan_id = src["id"]
        t_open_stale = self.cli("task-create", "Открытая задача", "--project", self.proj, "--due", "2026-11-15")["id"]
        t_open_fresh = self.cli("task-create", "Задача на Q1", "--project", self.proj, "--due", "2027-02-10")["id"]
        t_done_scalar = self.cli("task-create", "3.1.х1 Завершённая без status", "--project", self.proj, "--due", "2026-12-01")["id"]
        t_cancelled = self.cli("task-create", "Отменённая задача", "--project", self.proj, "--due", "2026-11-20")["id"]
        t_archived = self.cli("task-create", "Архивная задача", "--project", self.proj, "--due", "2026-10-10")["id"]
        t_excl = self.cli("task-create", "Задача исключённой цели", "--project", self.proj, "--due", "2026-12-20")["id"]
        for tid in (t_open_stale, t_open_fresh, t_done_scalar, t_cancelled, t_archived, t_excl):
            self.cli("plan-add", plan_id, tid)

        # Mark t_done_scalar with completed YAML date only (no explicit status field)
        dp = p.find("task", t_done_scalar)[0]
        d_raw = dp.read_bytes()
        d_rec, d_hdr = storage.parse_record(dp, d_raw, kinds=("task",))
        new_hdr = storage.patch_header(d_hdr, d_rec, {"completed": "2026-12-02"})
        dp.write_bytes(new_hdr + d_raw[len(d_hdr):])

        # Mark t_cancelled as отменена
        cp = p.find("task", t_cancelled)[0]
        c_raw = cp.read_bytes()
        c_rec, c_hdr = storage.parse_record(cp, c_raw, kinds=("task",))
        c_new = storage.patch_header(c_hdr, c_rec, {"status": "отменена"})
        cp.write_bytes(c_new + c_raw[len(c_hdr):])

        okr = okr_api.KeyResults(self.root)
        g1 = okr.create_objective("Цель 1", plan_id=plan_id, direction=self.dir_it)["id"]
        (self.root / "Sources" / "Originals").mkdir(parents=True, exist_ok=True)
        (self.root / "Sources" / "Originals" / "mrr.md").write_text("2026-11-30 MRR 80 ₽\n", encoding="utf-8")
        kr1 = vault_api.okr_create(
            self.root, title="КР 1.1 Выручка", objective_id=g1, kr_kind="monthly_metric",
            unit="₽", target=100, task_ids=[t_open_stale, t_done_scalar, t_cancelled, t_archived],
            criteria=[{"title": "MRR", "kind": "numeric", "primary": True, "unit": "₽", "operator": ">=",
                       "target": 100, "period": "month", "mode": "once", "proportional": True, "shortLabel": "Выручка"}],
            owner_confirmed=True, reason="Тест",
        )
        kr1_id = kr1["id"]
        crit_id = kr1["criteria"][0]["id"]
        self.cli(
            "okr-criterion-measure", kr1_id, crit_id, "--value", "80", "--date", "2026-11-30",
            "--revision", kr1["revision"], "--source", "Sources/Originals/mrr.md", "--line", "1", "--quote", "2026-11-30 MRR 80 ₽",
        )

        # Archive t_archived after linking to KR
        ap = p.find("task", t_archived)[0]
        arch_dir = self.root / "Archive" / "Tasks"
        arch_dir.mkdir(parents=True, exist_ok=True)
        ap.rename(arch_dir / ap.name)

        g3 = okr.create_objective("Цель 3", plan_id=plan_id, direction=self.dir_it)["id"]
        kr31 = vault_api.okr_create(
            self.root, title="КР 3.1 Запас", objective_id=g3, kr_kind="deadline",
            task_ids=[t_open_fresh, t_excl],
        )["id"]
        # Mark Цель 3 and КР 3.1 as excluded in source plan
        cur_rev = p.find("plan", plan_id)[2]["revision"]
        p_excl = planning_api.plan_edit(self.root, "set_scope", plan_id, cur_rev, kind="objective", row_id=g3, reason="Отложено")
        p_excl = planning_api.plan_edit(self.root, "set_scope", plan_id, p_excl["revision"], kind="key_result", row_id=kr31, reason="Вне Q4")
        return {
            "plan_id": plan_id, "g1": g1, "kr1": kr1_id, "g3": g3, "kr31": kr31,
            "t_open_stale": t_open_stale, "t_open_fresh": t_open_fresh, "t_done_scalar": t_done_scalar,
            "t_cancelled": t_cancelled, "t_archived": t_archived, "t_excl": t_excl, "revision": p_excl["revision"],
        }

    def test_empty_objective_draft_and_active_gantt_report_root_metadata(self) -> None:
        p = planning_api.Planning(self.root)
        draft = p.create_plan("Пустой черновик", period="2027-Q1", status="draft")
        active = p.create_plan("Пустой активный", period="2026-Q4", status="active")
        for item, exp_status, exp_period in ((draft, "draft", "2027-Q1"), (active, "active", "2026-Q4")):
            report = self.cli("gantt-report", item["id"], "--as-of", "2026-12-15")
            self.assertEqual(report["status"], exp_status)
            self.assertEqual(report["period"], exp_period)
            self.assertEqual([o["id"] for o in report["objectives"]], ["outside"])
            self.assertTrue(report["start"])
            self.assertTrue(report["end"])

    def test_carryover_from_closed_plan_preserves_source_filters_tasks_and_cleans_criteria(self) -> None:
        seeded = self._seed_q4_plan()
        src_id = seeded["plan_id"]
        vault_api.plan_close(self.root, src_id, as_of="2026-12-31")
        src_card_before = planning_api.Planning(self.root).find("plan", src_id)[0].read_bytes()

        preview = planning_api.carryover_plan(
            self.root, src_id, period="2027-Q1", title="План Q1 2027", preview=True,
        )
        self.assertTrue(preview["preview"])
        self.assertEqual(preview["counts"]["objectives"], 1)
        self.assertEqual(preview["carriedTaskIds"], [seeded["t_open_stale"]])
        skipped_ids = {s["id"]: s["reason"] for s in preview["skippedTasks"]}
        self.assertEqual(skipped_ids[seeded["t_done_scalar"]], "completed")
        self.assertEqual(skipped_ids[seeded["t_cancelled"]], "cancelled")
        self.assertEqual(skipped_ids[seeded["t_archived"]], "archived")
        self.assertEqual([s["id"] for s in preview["staleDueTasks"]], [seeded["t_open_stale"]])
        self.assertTrue(any("перепланирование" in w for w in preview["warnings"]))

        applied = planning_api.carryover_plan(
            self.root, src_id, period="2027-Q1", title="План Q1 2027",
            token=preview["token"], request_id="carry-q1-001",
        )
        self.assertTrue(applied["applied"])
        self.assertEqual(applied["status"], "draft")
        self.assertEqual(applied["period"], "2027-Q1")
        dest_id = applied["targetPlanId"]
        self.assertNotEqual(dest_id, src_id)

        # Source plan card and measurements remain completely intact
        self.assertEqual(planning_api.Planning(self.root).find("plan", src_id)[0].read_bytes(), src_card_before)
        src_board = okr_api.KeyResults(self.root).board(src_id, metric_history=True)
        self.assertEqual(len(src_board["objectives"][0]["results"][0]["criteria"][0]["history"]), 1)

        # Target draft has clean criteria definitions WITHOUT source measurements, and keeps original task ID
        dest_board = okr_api.KeyResults(self.root).board(dest_id, metric_history=True)
        self.assertEqual(dest_board["plan"]["status"], "draft")
        self.assertEqual(len(dest_board["objectives"]), 1)
        dest_kr = dest_board["objectives"][0]["results"][0]
        self.assertEqual(dest_kr["taskIds"], [seeded["t_open_stale"]])
        self.assertEqual(len(dest_kr["criteria"]), 1)
        crit = dest_kr["criteria"][0]
        self.assertEqual(crit["shortLabel"], "Выручка")
        self.assertIsNone(crit.get("measurement"))
        self.assertEqual(crit.get("history", []), [])
        self.assertIsNone(crit.get("resolution"))
        plan_order = okr_api.read_plan_order(self.root, dest_id)
        self.assertEqual(plan_order["objectiveOrder"], [dest_board["objectives"][0]["id"]])
        self.assertEqual(plan_order["resultOrder"][dest_board["objectives"][0]["id"]], [dest_kr["id"]])

        # Idempotent replay returns same targetPlanId cleanly
        replayed = planning_api.carryover_plan(
            self.root, src_id, period="2027-Q1", title="План Q1 2027", request_id="carry-q1-001",
        )
        self.assertTrue(replayed["replayed"])
        self.assertEqual(replayed["targetPlanId"], dest_id)

    def test_carryover_allows_excluded_items_existing_draft_and_rejects_active_target(self) -> None:
        seeded = self._seed_q4_plan()
        src_id = seeded["plan_id"]
        draft = planning_api.Planning(self.root).create_plan("Черновик Q1", period="2027-Q1", status="draft")
        g_existing = okr_api.KeyResults(self.root).create_objective("Существующая цель", plan_id=draft["id"], direction=self.dir_it)["id"]

        # ValueError when target_plan_id equals source, ConflictError when active/closed
        with self.assertRaises(ValueError):
            planning_api.carryover_plan(self.root, src_id, period="2026-Q4", target_plan_id=src_id)
        active2 = planning_api.Planning(self.root).create_plan("Активный Q1", period="2027-Q1", status="active")
        with self.assertRaises(ConflictError):
            planning_api.carryover_plan(self.root, src_id, period="2027-Q1", target_plan_id=active2["id"])

        selection = [{
            "objectiveId": seeded["g3"],
            "carryObjectiveTitle": "Цель 3 в новом квартале",
            "results": [{"resultId": seeded["kr31"], "mode": "new_kr", "taskIds": [seeded["t_open_fresh"], seeded["t_excl"]]}],
        }]
        res = planning_api.carryover_plan(
            self.root, src_id, period="2027-Q1", target_plan_id=draft["id"], selection=selection,
        )
        self.assertEqual(res["targetPlanId"], draft["id"])
        dest_board = okr_api.KeyResults(self.root).board(draft["id"])
        self.assertEqual([g["id"] for g in dest_board["objectives"]][0], g_existing)
        carried_goal = dest_board["objectives"][1]
        self.assertEqual(carried_goal["title"], "Цель 3 в новом квартале")
        self.assertIsNone(carried_goal.get("exclusion"))
        self.assertIsNone(carried_goal["results"][0].get("exclusion"))
        self.assertEqual(carried_goal["results"][0]["taskIds"], [seeded["t_open_fresh"], seeded["t_excl"]])

    def test_cli_http_mcp_parity_and_ops_undo(self) -> None:
        seeded = self._seed_q4_plan()
        src_id = seeded["plan_id"]

        # 1. HTTP 2-step preview -> token -> ops undo
        http_prev = self.http("/api/plan/carryover", {
            "sourcePlanId": src_id, "period": "2027-Q1", "title": "HTTP Q1", "preview": True,
        })
        self.assertTrue(http_prev["preview"])
        self.http("/api/plan/carryover", {
            "sourcePlanId": src_id, "period": "2027-Q1", "title": "HTTP Q1", "token": "wrong-token",
        }, status=409)
        http_done = self.http("/api/plan/carryover", {
            "sourcePlanId": src_id, "period": "2027-Q1", "title": "HTTP Q1", "token": http_prev["token"],
        })
        self.assertTrue(http_done["applied"])
        dest_http = http_done["targetPlanId"]
        ops = vault_api.ops_list(self.root, limit=5, state_home=self.state_home)
        self.assertEqual(ops["items"][0]["command"], "plan.carryover")

        undo_prev = vault_api.ops_undo(self.root, ops["items"][0]["opId"], state_home=self.state_home)
        self.assertTrue(undo_prev["canUndo"])
        undone = vault_api.ops_undo(
            self.root, ops["items"][0]["opId"], apply_revision=undo_prev["previewRevision"],
            request_id="undo-carry-1", state_home=self.state_home,
        )
        self.assertTrue(undone["undone"])
        with self.assertRaises(FileNotFoundError):
            planning_api.Planning(self.root).find("plan", dest_http)

        # 2. CLI plan-carryover with --selection-json
        sel_json = json.dumps([{"objectiveId": seeded["g1"], "results": [{"resultId": seeded["kr1"], "mode": "keep"}]}])
        cli_prev = self.cli("plan-carryover", src_id, "--period", "2027-Q1", "--title", "CLI Q1",
                            "--selection-json", sel_json, "--preview")
        cli_done = self.cli("plan-carryover", src_id, "--period", "2027-Q1", "--title", "CLI Q1",
                            "--selection-json", sel_json, "--token", cli_prev["token"])
        self.assertTrue(cli_done["applied"])
        self.assertEqual(cli_done["period"], "2027-Q1")

        # 3. MCP plan_gantt(action="carryover")
        mcp_prev = self.mcp_call("plan_gantt", {
            "action": "carryover", "source_plan_id": src_id, "period": "2027-Q1", "title": "MCP Q1", "preview": True,
        })
        self.assertTrue(mcp_prev["preview"])
        mcp_done = self.mcp_call("plan_gantt", {
            "action": "carryover", "source_plan_id": src_id, "period": "2027-Q1", "title": "MCP Q1", "token": mcp_prev["token"],
        })
        self.assertTrue(mcp_done["applied"])


if __name__ == "__main__":
    unittest.main()
