"""Integration tests for P2.1: gantt-outcome --owner-confirmed --reason and ops/ops undo across OKR/Plan/Close."""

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
from second_brain.core import op_log, state_store, storage
from second_brain.core.api import ConflictError
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr import api as okr_api
from second_brain.planning import api as planning_api
from second_brain.vault import api as vault_api


class P2OpsUndoTests(unittest.TestCase):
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
        self.dir_perf = self.cli("create", "direction", "Perfumery")["id"]
        self.proj = self.cli("create", "project", "Billing Core", "--direction", self.dir_it)["id"]

    def cli(self, *args: str) -> Any:
        return run(self.parser.parse_args(["--vault", str(self.root), *args]))

    def http(self, path: str, data: dict[str, Any] | None = None, status: int = 200) -> dict[str, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            conn.request(
                "GET" if data is None else "POST", path,
                body=None if data is None else json.dumps(data),
                headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.httpd.server_port}", "X-Brain-Vault": self.httpd.vault_binding},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read())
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

    def _ops(self, limit: int = 50) -> list[dict[str, Any]]:
        return list(vault_api.ops_list(self.root, limit=limit, state_home=self.state_home)["items"])

    def _plan(self, plan_id: str) -> dict[str, Any]:
        return next(p for p in planning_api.plan_list(self.root) if p["id"] == plan_id)

    def _undo(self, op_id: str, *, suffix: str = "1") -> dict[str, Any]:
        prev = vault_api.ops_undo(self.root, op_id, state_home=self.state_home)
        self.assertTrue(prev["canUndo"], prev)
        return vault_api.ops_undo(
            self.root, op_id, apply_revision=prev["previewRevision"],
            request_id=f"undo-{op_id}-{suffix}", state_home=self.state_home,
        )

    def _assert_latest_op_and_undo(self, expected_cmd: str) -> None:
        items = self._ops(limit=10)
        self.assertTrue(items, f"Expected op_log entry for {expected_cmd}")
        latest = items[0]
        self.assertEqual(latest["command"], expected_cmd)
        detail = vault_api.ops_show(self.root, latest["opId"], state_home=self.state_home)
        self.assertEqual(detail["operation"]["command"], expected_cmd)
        undone = self._undo(latest["opId"])
        self.assertTrue(undone.get("undone"), undone)
        self.assertEqual(undone["status"], "COMMITTED", undone)
        self.assertEqual(vault_api.check_vault(self.root)["status"], "ok")

    def test_l8_owner_confirmed_outcome_semantics_across_cli_web_mcp(self) -> None:
        plan = self.cli("plan-create", "L8 Cycle")
        obj = okr_api.KeyResults(self.root).create_objective("Release API", plan_id=plan["id"], direction=self.dir_it)
        kr = okr_api.KeyResults(self.root).create("API GA", objective_id=obj["id"])
        owner_key = f"result/{kr['id']}"
        plan_rev = self.cli("gantt-outcomes", plan["id"])["revision"]

        # Empty reason with --owner-confirmed must fail
        with self.assertRaises(ValueError):
            self.cli("gantt-outcome", plan["id"], owner_key, "--mode", "deadline",
                     "--due-month", "2026-10", "--actor", "ai", "--owner-confirmed", "--revision", plan_rev)

        # CLI: AI with --owner-confirmed + --reason succeeds WITHOUT --source, writes journal
        res_cli = self.cli("gantt-outcome", plan["id"], owner_key, "--mode", "deadline",
                           "--due-month", "2026-10", "--actor", "ai", "--owner-confirmed",
                           "--reason", "Владелец подтвердил устно", "--revision", plan_rev)
        self.assertTrue(res_cli["changed"])
        self.assertEqual(self._ops(1)[0]["command"], "gantt.outcome")
        outcomes = self.cli("gantt-outcomes", plan["id"], "--owner-key", owner_key, "--full")["items"]
        ev = outcomes[0]["outcome"]["history"][-1]
        self.assertTrue(ev["ownerConfirmed"])
        self.assertEqual(ev["actor"], "ai")
        self.assertEqual(ev["reason"], "Владелец подтвердил устно")

        # AI without owner_confirmed CANNOT overwrite ownerConfirmed=True
        with self.assertRaises(ConflictError):
            self.cli("gantt-outcome", plan["id"], owner_key, "--mode", "deadline",
                     "--due-month", "2026-11", "--actor", "ai", "--reason", "Авто-перенос", "--revision", res_cli["revision"])
        self.mcp_call("plan_gantt", {
            "action": "set_outcome", "plan_id": plan["id"], "owner_key": owner_key,
            "mode": "deadline", "due_month": "2026-11", "reason": "Без флага", "revision": res_cli["revision"],
        }, expect_error=True)

        # MCP with owner_confirmed=True + reason updates cleanly when prior was ai+ownerConfirmed
        res_mcp = self.mcp_call("plan_gantt", {
            "action": "set_outcome", "plan_id": plan["id"], "owner_key": owner_key,
            "mode": "deadline", "due_month": "2026-11", "owner_confirmed": True,
            "reason": "Подтверждено в чате", "revision": res_cli["revision"],
        })
        self.assertTrue(res_mcp["changed"])
        self.assertEqual(self._ops(1)[0]["command"], "gantt.outcome")

        # Manual decision via HTTP creates actor=manual; AI CANNOT overwrite even with owner_confirmed=True!
        res_web = self.http("/api/plan/outcome", {
            "id": plan["id"], "ownerKey": owner_key, "mode": "deadline",
            "dueMonth": "2026-12", "reason": "Ручная правка", "revision": res_mcp["revision"],
        })
        self.assertTrue(res_web["changed"])
        with self.assertRaises(ConflictError):
            self.cli("gantt-outcome", plan["id"], owner_key, "--mode", "deadline",
                     "--due-month", "2027-01", "--actor", "ai", "--owner-confirmed",
                     "--reason", "Попытка ИИ", "--revision", res_web["revision"])
        # Undo the HTTP gantt.outcome and verify check_vault
        self._assert_latest_op_and_undo("gantt.outcome")
        after_undo = self.cli("gantt-outcomes", plan["id"], "--owner-key", owner_key)["items"][0]["outcome"]
        self.assertEqual(after_undo["dueMonth"], "2026-11")

    def test_okr_and_plan_lifecycle_ops_preview_and_undo(self) -> None:
        # 1. Draft plan -> okr.create -> okr.rename (--sync-filename) -> plan.rename (--sync-filename)
        plan_svc = planning_api.Planning(self.root)
        draft = plan_svc.create_plan("Draft Q1", status="draft")
        plan_id = draft["id"]
        obj1 = okr_api.KeyResults(self.root).create_objective("Goal Alpha", plan_id=plan_id, direction=self.dir_it)
        obj2 = okr_api.KeyResults(self.root).create_objective("Goal Beta", plan_id=plan_id, direction=self.dir_perf)
        t1 = plan_svc.create_task_in_plan(plan_id, "Task One", direction=self.dir_it)["id"]

        kr_res = self.cli(
            "okr-create", "Initial KR", "--objective-id", obj1["id"], "--kr-kind", "monthly_metric",
            "--task-ids", t1, "--criteria-json", json.dumps([{"title": "SLA", "kind": "numeric", "unit": "%", "operator": ">=", "target": "99", "period": "month", "mode": "every"}]),
            "--owner-confirmed", "--reason", "Draft setup", "--request-id", "p2-kr-1",
        )
        kr_id = kr_res["id"]
        self.assertEqual(self._ops(1)[0]["command"], "okr.create")

        # Note referencing KR path (tests sync_filename incoming link rewrite & undo)
        ref_note = storage.create(self.root, "note", "Ref Note", f"Link: [[{kr_res['path']}|KR Link]]", direction=self.dir_it)

        # okr.rename with --sync-filename -> undo restores filename & links
        ren_kr = self.cli("okr-rename", "key_result", kr_id, "Renamed KR", "--revision", kr_res["revision"], "--sync-filename")
        self.assertNotEqual(ren_kr["from"], ren_kr["to"])
        self._assert_latest_op_and_undo("okr.rename")
        self.assertTrue((self.root / kr_res["path"]).exists())
        self.assertFalse((self.root / ren_kr["to"]).exists())

        # okr.criterion_rename -> undo
        kr_card = okr_api.KeyResults(self.root).show(kr_id)
        crit_id = kr_card["criteria"][0]["id"]
        self.cli("okr-criterion-rename", kr_id, crit_id, "--title", "SLA Updated", "--revision", kr_card["revision"])
        self._assert_latest_op_and_undo("okr.criterion_rename")
        self.assertEqual(okr_api.KeyResults(self.root).show(kr_id)["criteria"][0]["title"], "SLA")

        # okr.criterion_delete preview=True writes 0 op_log entries, apply -> undo restores criterion
        before_ops = len(self._ops())
        kr_card = okr_api.KeyResults(self.root).show(kr_id)
        c_prev = self.http("/api/plan/okr/criterion-delete", {"id": kr_id, "criterionId": crit_id, "revision": kr_card["revision"], "preview": True})
        self.assertEqual(len(self._ops()), before_ops)
        self.http("/api/plan/okr/criterion-delete", {"id": kr_id, "criterionId": crit_id, "revision": kr_card["revision"], "token": c_prev["token"]})
        self._assert_latest_op_and_undo("okr.criterion_delete")
        self.assertEqual(len(okr_api.KeyResults(self.root).show(kr_id)["criteria"]), 1)

        # okr.weights preview=True -> 0 ops; apply via HTTP -> undo
        before_w = len(self._ops())
        w_prev = self.http("/api/plan/okr/weights", {
            "scope": "objective", "ownerId": obj1["id"], "items": [{"id": kr_id, "weight": "1"}], "preview": True,
        })
        self.assertEqual(len(self._ops()), before_w)
        self.http("/api/plan/okr/weights", {
            "scope": "objective", "ownerId": obj1["id"], "items": [{"id": kr_id, "weight": "1"}], "token": w_prev["token"],
        })
        self._assert_latest_op_and_undo("okr.weights")

        # okr.order via MCP -> undo
        self.mcp_call("okr_manage", {"action": "reorder", "id": plan_id, "objective_order": [obj2["id"], obj1["id"]]})
        self._assert_latest_op_and_undo("okr.order")

        # okr.move preview=True -> 0 ops; apply via CLI -> undo restores under obj1
        kr_rev = okr_api.KeyResults(self.root).show(kr_id)["revision"]
        before_mv = len(self._ops())
        mv_prev = self.cli("okr-move", kr_id, "--to-objective", obj2["id"], "--allow-direction-change", "--revision", kr_rev, "--preview")
        self.assertEqual(len(self._ops()), before_mv)
        self.cli("okr-move", kr_id, "--to-objective", obj2["id"], "--allow-direction-change", "--revision", kr_rev, "--token", mv_prev["token"])
        self._assert_latest_op_and_undo("okr.move")
        self.assertEqual(okr_api.KeyResults(self.root).show(kr_id)["objectiveId"], obj1["id"])

        # plan.rename with --sync-filename preview=True -> 0 ops; apply via HTTP -> undo restores old plan path
        p_rev = self._plan(plan_id)["revision"]
        before_pr = len(self._ops())
        pr_prev = self.cli("plan-rename", plan_id, "--title", "Draft Q1 Renamed", "--sync-filename", "--preview")
        self.assertEqual(len(self._ops()), before_pr)
        old_plan_path = pr_prev["from"]
        ren_plan = self.http("/api/plan/rename", {"id": plan_id, "title": "Draft Q1 Renamed", "syncFilename": True, "revision": p_rev})
        self.assertTrue((self.root / ren_plan["to"]).exists())
        self._assert_latest_op_and_undo("plan.rename")
        self.assertTrue((self.root / old_plan_path).exists())

        # okr.delete (archive) preview -> 0 ops; apply via HTTP with force=True (incoming ref exists) -> undo restores KR
        kr_rev = okr_api.KeyResults(self.root).show(kr_id)["revision"]
        before_del = len(self._ops())
        del_prev = self.http("/api/plan/okr/delete", {"id": kr_id, "revision": kr_rev, "archive": True, "force": True, "preview": True})
        self.assertEqual(len(self._ops()), before_del)
        self.http("/api/plan/okr/delete", {"id": kr_id, "revision": kr_rev, "archive": True, "force": True, "token": del_prev["token"]})
        self._assert_latest_op_and_undo("okr.delete")
        self.assertTrue((self.root / kr_res["path"]).exists())

        # Undo okr.create: blocked while Ref Note links to KR, succeeds once Ref Note is removed
        self.assertFalse(vault_api.ops_undo(self.root, kr_res["operation"]["opId"], state_home=self.state_home)["canUndo"])
        ref_note.unlink()
        undone_create = self._undo(kr_res["operation"]["opId"], suffix="create")
        self.assertEqual(undone_create["status"], "COMMITTED")
        self.assertFalse((self.root / kr_res["path"]).exists())

        # plan.delete (archive) preview -> 0 ops; apply -> undo restores draft plan
        p_rev = self._plan(plan_id)["revision"]
        before_pd = len(self._ops())
        pd_prev = self.cli("plan-delete", plan_id, "--archive", "--revision", p_rev, "--preview")
        self.assertEqual(len(self._ops()), before_pd)
        self.cli("plan-delete", plan_id, "--archive", "--revision", p_rev, "--token", pd_prev["token"])
        self._assert_latest_op_and_undo("plan.delete")

        # plan.activate -> undo reverts plan status back to draft
        p_rev = self._plan(plan_id)["revision"]
        self.cli("plan-activate", plan_id, "--revision", p_rev, "--request-id", "act-p2-1")
        self.assertEqual(self._plan(plan_id)["status"], "active")
        self._assert_latest_op_and_undo("plan.activate")
        self.assertEqual(self._plan(plan_id)["status"], "draft")

    def test_scope_readiness_and_plan_close_undo_with_guards(self) -> None:
        plan_svc = planning_api.Planning(self.root)
        plan = self.cli("plan-create", "Close Guard Plan")
        plan_id = plan["id"]
        obj = okr_api.KeyResults(self.root).create_objective("Goal Close", plan_id=plan_id, direction=self.dir_it)
        t1 = plan_svc.create_task_in_plan(plan_id, "Task Close One", direction=self.dir_it)["id"]
        kr = okr_api.KeyResults(self.root).create("KR Close", objective_id=obj["id"], task_ids=[t1])
        note_path = storage.create(self.root, "note", "Work Log", "2026-12-01 — готово 50%.", direction=self.dir_it)
        note_line = next(i + 1 for i, ln in enumerate(note_path.read_text(encoding="utf-8").splitlines()) if "готово 50%" in ln)
        src = {"path": note_path.relative_to(self.root).as_posix(), "line": note_line, "quote": "готово 50%."}

        # task.readiness -> undo reverts
        t_rev = plan_svc.task(t1)["revision"]
        self.cli("task-readiness", t1, "--value", "50", "--date", "2026-12-01", "--kind", "fact", "--revision", t_rev,
                 "--source", src["path"], "--line", str(src["line"]), "--quote", src["quote"])
        self._assert_latest_op_and_undo("task.readiness")

        # plan.scope preview -> 0 ops; apply via HTTP -> undo reverts
        p_rev = self.http("/api/plan?id=" + plan_id)["revision"]
        before_ops = len(self._ops())
        sc_prev = self.http("/api/plan/scope", {"id": plan_id, "kind": "task", "rowId": t1, "reason": "Ожидает", "revision": p_rev, "preview": True})
        self.assertEqual(len(self._ops()), before_ops)
        self.http("/api/plan/scope", {"id": plan_id, "kind": "task", "rowId": t1, "reason": "Ожидает", "revision": p_rev, "token": sc_prev["token"]})
        self._assert_latest_op_and_undo("plan.scope")

        # Unblocked plan.close -> ops undo -> undo-of-undo re-closes cleanly
        close_prev = self.http("/api/plan/close/preview", {"id": plan_id})
        closed = self.http("/api/plan/close/apply", {"id": plan_id, "revision": close_prev["revision"]})
        close_op_id = closed["operation"]["opId"]
        self.assertEqual(self._ops(1)[0]["command"], "plan.close")
        self.assertEqual(self._plan(plan_id)["status"], "closed")

        undo_dry = vault_api.ops_undo(self.root, close_op_id, state_home=self.state_home)
        self.assertTrue(undo_dry["canUndo"], undo_dry)
        undo_res = vault_api.ops_undo(self.root, close_op_id, apply_revision=undo_dry["previewRevision"],
                                      request_id=f"undo-close-{plan_id}", state_home=self.state_home)
        self.assertEqual(undo_res["status"], "COMMITTED")
        self.assertEqual(self._plan(plan_id)["status"], "active")
        plan_md = (self.root / closed["path"]).read_text(encoding="utf-8")
        self.assertNotIn("CYCLE_SEAL", plan_md)
        self.assertNotIn("## Итог цикла", plan_md)

        # Undo-of-undo re-closes plan
        reclose_res = self._undo(undo_res["opId"], suffix="reclose")
        self.assertEqual(reclose_res["status"], "COMMITTED")
        self.assertEqual(self._plan(plan_id)["status"], "closed")

        # Close again on clean plan to test both plan.close undo guards
        plan2 = self.cli("plan-create", "Guarded Plan 2")
        p2_id = plan2["id"]
        obj_g = okr_api.KeyResults(self.root).create_objective("Goal Guard", plan_id=p2_id, direction=self.dir_it)
        t_g = plan_svc.create_task_in_plan(p2_id, "Task Guard", direction=self.dir_it)["id"]
        okr_api.KeyResults(self.root).create("KR Guard", objective_id=obj_g["id"], task_ids=[t_g])
        prev2 = self.cli("plan-close", p2_id)["revision"]
        cl2 = self.cli("plan-close", p2_id, "--apply", prev2)
        cl2_op = cl2["operation"]["opId"]

        # Guard Check (1): later COMMITTED op affecting snapshotAffectedPaths (task t_g via close_with_cascade) blocks undo
        casc_prev = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=t_g, resolution="cancelled",
            date="2026-12-05", reason="Post-close change", dry_run=True,
        )
        casc_res = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=t_g, resolution="cancelled",
            date="2026-12-05", reason="Post-close change", dry_run=False,
            preview_revision=casc_prev["cascadeRevision"], interface="python",
        )
        blocked1 = vault_api.ops_undo(self.root, cl2_op, state_home=self.state_home)
        self.assertFalse(blocked1["canUndo"])
        dep_conflicts = [c for c in blocked1["conflicts"] if c.get("code") == "plan_close_dependent_ops"]
        self.assertTrue(dep_conflicts, blocked1["conflicts"])
        self.assertEqual(dep_conflicts[0]["opId"], casc_res["operation"]["opId"])

        # Guard Check (2) on clean closed plan3: external drift in snapshots/revisions blocks undo
        plan3 = self.cli("plan-create", "Guarded Plan 3")
        p3_id = plan3["id"]
        obj_d = okr_api.KeyResults(self.root).create_objective("Goal Drift", plan_id=p3_id, direction=self.dir_it)
        t_d = plan_svc.create_task_in_plan(p3_id, "Task Drift", direction=self.dir_it)["id"]
        okr_api.KeyResults(self.root).create("KR Drift", objective_id=obj_d["id"], task_ids=[t_d])
        prev3 = self.cli("plan-close", p3_id)["revision"]
        cl3_op = self.cli("plan-close", p3_id, "--apply", prev3)["operation"]["opId"]
        self.assertTrue(vault_api.ops_undo(self.root, cl3_op, state_home=self.state_home)["canUndo"])
        self.assertEqual(vault_api.check_vault(self.root)["status"], "ok")
        with storage.write_lock(self.root):
            _, cur_rep = state_store.get_domain(self.root, "plan", p3_id, "ganttReports")
            mutated = dict(cur_rep or {})
            mutated["snapshots"] = [*list(mutated.get("snapshots") or ()), {"id": "snap-external"}]
            sp, sb, sa = state_store.prepare_domains(self.root, "plan", p3_id, {"ganttReports": mutated})
            storage.publish_transaction(self.root, [(sp, sb, sa)])
        blocked2 = vault_api.ops_undo(self.root, cl3_op, state_home=self.state_home)
        self.assertFalse(blocked2["canUndo"])
        self.assertTrue(any(str(c.get("code", "")).startswith("plan_close_") for c in blocked2["conflicts"]), blocked2["conflicts"])
