"""Black-box acceptance tests for P0 OKR & plan lifecycle scenarios L1-L5."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from typing import Any

from second_brain.core import state_store, storage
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


class OkrP0AcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Synthetic P0")
        self.httpd = server(self.root, 0, mode="work")
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)
        self.mcp = SecondBrainMCPServer(self.root)
        self.addCleanup(self.mcp.close)

        self.dir_it = self.cli("create", "direction", "Управление ИТ-проектами")["id"]
        self.dir_life = self.cli("create", "direction", "Личное")["id"]
        self.dir_perf = self.cli("create", "direction", "Парфюмерия")["id"]
        self.proj_it = self.cli("create", "project", "Надёжность стенда", "--direction", self.dir_it)["id"]

    def cli(self, *args: str) -> Any:
        return run_cli_json(self.root, *args)

    def http(self, path: str, payload: Any = None, *, status: int = 200) -> Any:
        return http_json_request(self.httpd, path, payload, expected_status=status)

    def note_source(self, title: str, body: str, *, direction: str | None = None) -> dict[str, Any]:
        args = ["create", "note", title, "--body", body]
        if direction:
            args.extend(["--direction", direction])
        note = self.cli(*args)
        line = storage.read_record(self.root / note["path"])["body_start"]
        return {"path": note["path"], "line": line, "quote": body.splitlines()[0]}

    def test_l1_draft_lifecycle_and_period(self) -> None:
        q1_active = self.cli(
            "plan-create", "План Q1", "--period", "2027-Q1", "--status", "active", "--request-id", "l1-q1",
        )
        # Title containing "Драфт" and even misleading quarter text must respect explicit --period 2027-Q2.
        draft = self.cli(
            "plan-create", "Драфт OKR Q2 2027 (не 2026-Q4)", "--period", "2027-Q2",
            "--status", "draft", "--request-id", "l1-q2-draft",
        )
        self.assertEqual((draft["status"], draft["period"]), ("draft", "2027-Q2"))
        draft_no_period = self.cli("plan-create", "Драфт без периода", "--status", "draft", "--request-id", "l1-no-p")
        self.assertEqual(draft_no_period["status"], "draft")
        self.assertIsNone(draft_no_period.get("period"))

        g_it = self.cli(
            "okr-objective-create", "Устойчивость", "--plan", draft["id"],
            "--direction", self.dir_it, "--request-id", "l1-g-it",
        )
        g_life = self.cli(
            "okr-objective-create", "Ритм жизни", "--plan", draft["id"],
            "--direction", self.dir_life, "--request-id", "l1-g-life",
        )
        g_perf = self.cli(
            "okr-objective-create", "Кедровая серия", "--plan", draft["id"],
            "--direction", self.dir_perf, "--request-id", "l1-g-perf",
        )
        krs = []
        for idx, (title, obj_id) in enumerate((
            ("КР 1", g_it["id"]),
            ("КР 2", g_it["id"]),
            ("КР 3", g_life["id"]),
            ("КР 4", g_perf["id"]),
            ("КР 5", g_perf["id"]),
        )):
            krs.append(self.cli("okr-create", title, "--objective-id", obj_id, "--request-id", f"l1-kr-{idx}"))

        # Delete 1 KR and move 1 KR inside the draft plan.
        del_prev = self.cli("okr-delete", krs[4]["id"], "--revision", krs[4]["revision"], "--preview")
        self.cli("okr-delete", krs[4]["id"], "--revision", krs[4]["revision"], "--token", del_prev["token"])
        self.assertFalse((self.root / krs[4]["path"]).exists())
        self.assertIsNone(state_store.read_bytes(self.root, "key_result", krs[4]["id"]))

        self.cli(
            "okr-move", krs[2]["id"], "--to-objective", g_it["id"], "--allow-direction-change",
            "--revision", krs[2]["revision"],
        )

        # resolve_active_plan_id() selects the single active Q1 plan without conflicting with draft Q2 plans.
        self.assertEqual(planning_api.resolve_active_plan_id(self.root), q1_active["id"])
        self.assertEqual(self.cli("okr-plan")["plan"]["id"], q1_active["id"])

        # plan_list filters strictly by draft / active / closed via CLI, API, and MCP.
        draft_ids = {item["id"] for item in self.cli("plan-list", "--status", "draft", "--include-counts")["items"]}
        active_ids = {item["id"] for item in self.cli("plan-list", "--status", "active")["items"]}
        self.assertEqual(draft_ids, {draft["id"], draft_no_period["id"]})
        self.assertEqual(active_ids, {q1_active["id"]})
        mcp_drafts = call_mcp(self.mcp, "plan_read", {"action": "list", "status": "draft"})
        self.assertEqual({item["id"] for item in mcp_drafts["items"]}, draft_ids)

        # /api/plan/okr-options exposes draft plans (with status & period) and draft objectives.
        options = self.http("/api/plan/okr-options")
        opt_plans = {p["id"]: p for p in options["plans"]}
        self.assertEqual((opt_plans[draft["id"]]["status"], opt_plans[draft["id"]]["period"]), ("draft", "2027-Q2"))
        self.assertTrue({g_it["id"], g_life["id"], g_perf["id"]} <= {o["id"] for o in options["objectives"]})

        # delivery_context & report on draft show no composition diff (addedCount == 0, removedCount == 0).
        plan_view = self.http(f"/api/plan?id={draft['id']}")
        self.assertEqual((plan_view["status"], plan_view["period"]), ("draft", "2027-Q2"))
        report = self.http(f"/api/plan/report?id={draft['id']}")
        comp_by_goal = {g["id"]: g["composition"] for g in report["objectives"]}
        self.assertEqual(comp_by_goal[g_it["id"]], {"originalCount": 3, "activeCount": 3, "addedCount": 0, "removedCount": 0})
        self.assertEqual(comp_by_goal[g_perf["id"]], {"originalCount": 1, "activeCount": 1, "addedCount": 0, "removedCount": 0})
        dc = planning_api.delivery_context(self.root, draft["id"], plan_view["objectives"])
        self.assertEqual(dc["composition"][g_it["id"]], {"originalCount": 3, "activeCount": 3, "addedCount": 0, "removedCount": 0})

        # plan-close on a draft plan is rejected (ConflictError / 409 / MCP error).
        with self.assertRaises(storage.ConflictError):
            planning_api.Cycles(self.root).preview(draft["id"])
        self.http("/api/plan/close/preview", {"id": draft["id"]}, status=409)
        self.assertTrue(self.mcp.call_tool("plan_gantt", {"action": "close_preview", "id": draft["id"]})["isError"])

        # When 0 active plans exist (after closing Q1), resolve_active_plan_id hints draft IDs.
        q1_prev = self.cli("plan-close", q1_active["id"])
        self.cli("plan-close", q1_active["id"], "--apply", q1_prev["revision"])
        closed_ids = {item["id"] for item in planning_api.plan_list(self.root, status="closed")}
        self.assertEqual(closed_ids, {q1_active["id"]})
        with self.assertRaisesRegex(ValueError, draft["id"]):
            planning_api.resolve_active_plan_id(self.root)
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

    def test_l2_plan_activate_and_baseline_composition(self) -> None:
        draft = self.cli(
            "plan-create", "План Q2 2027", "--period", "2027-Q2", "--status", "draft", "--request-id", "l2-p",
        )
        g_main = self.cli(
            "okr-objective-create", "Основная цель", "--plan", draft["id"],
            "--direction", self.dir_it, "--request-id", "l2-g1",
        )
        active_krs = [
            self.cli("okr-create", f"Активный КР {i}", "--objective-id", g_main["id"], "--request-id", f"l2-kr-{i}")
            for i in range(1, 5)
        ]
        excluded_kr = self.cli(
            "okr-create", "Запасной КР", "--objective-id", g_main["id"], "--request-id", "l2-kr-excl",
        )
        # Exclude 1 KR while still in draft; activation must snapshot only the 4 active non-excluded KRs.
        self.cli(
            "plan-scope", draft["id"], "key_result", excluded_kr["id"],
            "--exclude", "Отложен до активации", "--revision", self.cli("plan-summary", draft["id"])["revision"],
        )

        # Stale revision fails with 409 / ConflictError.
        self.http("/api/plan/activate", {"id": draft["id"], "revision": "0" * 64, "requestId": "l2-bad"}, status=409)

        draft_rev = self.cli("plan-summary", draft["id"])["revision"]
        activated = self.cli(
            "plan-activate", draft["id"], "--revision", draft_rev,
            "--request-id", "l2-act-1", "--as-of", "2027-04-01",
        )
        self.assertEqual(activated["status"], "active")
        self.assertFalse(activated.get("replayed", False))

        # Idempotent replay with the same requestId and payload succeeds even after revision changed.
        replayed = self.http("/api/plan/activate", {
            "id": draft["id"], "revision": draft_rev, "requestId": "l2-act-1", "asOf": "2027-04-01",
        })
        self.assertEqual(replayed["status"], "active")
        self.assertTrue(replayed["replayed"])

        # Re-activating an already active plan with a new requestId fails.
        self.http("/api/plan/activate", {
            "id": draft["id"], "revision": activated["revision"], "requestId": "l2-act-2",
        }, status=409)

        present, baseline = state_store.get_domain(self.root, "plan", draft["id"], "baselineComposition")
        self.assertTrue(present)
        self.assertEqual(baseline["activatedAt"], "2027-04-01")
        self.assertEqual(baseline["objectives"][g_main["id"]], [kr["id"] for kr in active_krs])

        # Exclude 1 active KR post-activation -> originalCount=4, activeCount=3, addedCount=0, removedCount=1.
        self.cli(
            "plan-scope", draft["id"], "key_result", active_krs[0]["id"],
            "--exclude", "Снят в ходе квартала", "--revision", activated["revision"],
        )
        # Post-activation new objective gets originalCount=0.
        g_post = self.cli(
            "okr-objective-create", "Новая цель квартала", "--plan", draft["id"],
            "--direction", self.dir_perf, "--request-id", "l2-g-post",
        )
        self.cli("okr-create", "Новый КР", "--objective-id", g_post["id"], "--request-id", "l2-kr-post")

        report = self.http(f"/api/plan/report?id={draft['id']}")
        comp_by_goal = {g["id"]: g["composition"] for g in report["objectives"]}
        self.assertEqual(
            comp_by_goal[g_main["id"]],
            {"originalCount": 4, "activeCount": 3, "addedCount": 0, "removedCount": 1},
        )
        self.assertEqual(
            comp_by_goal[g_post["id"]],
            {"originalCount": 0, "activeCount": 1, "addedCount": 1, "removedCount": 0},
        )

    def test_l3_history_protected_delete_and_shared_entities(self) -> None:
        # 1. Draft KR deletion preserves shared Tasks/Projects, cleans state/bindings/planOrder, reports tasksLeavingPlan.
        draft = self.cli("plan-create", "Драфт L3", "--period", "2027-Q2", "--status", "draft", "--request-id", "l3-draft")
        g1 = self.cli("okr-objective-create", "Цель 1", "--plan", draft["id"], "--direction", self.dir_it, "--request-id", "l3-g1")
        g2 = self.cli("okr-objective-create", "Цель 2", "--plan", draft["id"], "--direction", self.dir_life, "--request-id", "l3-g2")
        shared_task = self.cli("task-create", "Общая задача", "--project", self.proj_it, "--direction", self.dir_it)
        leaving_task = self.cli("task-create", "Задача только этого КР", "--direction", self.dir_it)
        milestone = self.cli("task-create", "Веха метрики", "--kind", "milestone", "--direction", self.dir_it)
        self.cli("plan-add", draft["id"], milestone["id"])

        kr_keep = self.cli(
            "okr-create", "Сохраняемый КР", "--objective-id", g1["id"], "--task", shared_task["id"], "--request-id", "l3-keep",
        )
        kr_del = self.cli(
            "okr-create", "Удаляемый КР", "--objective-id", g1["id"],
            "--task", shared_task["id"], "--task", leaving_task["id"],
            "--unit", "%", "--target", "80", "--request-id", "l3-del",
        )
        kr_del = self.cli("okr-context", kr_del["id"], self.proj_it, "--add", "--revision", kr_del["revision"])
        crit = self.cli(
            "okr-criterion-add", kr_del["id"], "Процент", "--kind", "numeric", "--primary",
            "--operator", ">=", "--target", "80", "--revision", kr_del["revision"], "--request-id", "l3-c1",
        )
        self.cli(
            "gantt-metric", draft["id"], kr_del["id"], crit["criterion"]["id"], "--owner", "result",
            "--point", f"{milestone['id']}=target", "--revision", self.cli("plan-summary", draft["id"])["revision"],
        )
        # Trigger planOrder creation on g1 by moving kr_keep or kr_del within/across objectives and back.
        kr_del_fresh = self.cli("okr-show", kr_del["id"])
        moved = self.cli(
            "okr-move", kr_del["id"], "--to-objective", g2["id"], "--allow-direction-change",
            "--revision", kr_del_fresh["revision"],
        )
        kr_del_fresh = self.cli("okr-move", kr_del["id"], "--to-objective", g1["id"], "--allow-direction-change", "--revision", moved["revision"])

        preview = self.cli("okr-delete", kr_del["id"], "--revision", kr_del_fresh["revision"], "--preview")
        self.assertEqual([t["id"] for t in preview["tasksLeavingPlan"]], [leaving_task["id"]])
        self.assertEqual({t["id"] for t in preview["preservedTasks"]}, {shared_task["id"], leaving_task["id"]})
        self.assertEqual([p["id"] for p in preview["preservedProjects"]], [self.proj_it])
        self.assertTrue((self.root / kr_del["path"]).exists())

        deleted = self.cli("okr-delete", kr_del["id"], "--revision", kr_del_fresh["revision"], "--token", preview["token"])
        self.assertEqual(deleted["action"], "delete")
        self.assertFalse((self.root / kr_del["path"]).exists())
        self.assertIsNone(state_store.read_bytes(self.root, "key_result", kr_del["id"]))
        self.assertTrue((self.root / shared_task["path"]).is_file())
        self.assertTrue((self.root / leaving_task["path"]).is_file())
        self.assertTrue((self.root / self.cli("show", self.proj_it, "--brief")["path"]).is_file())

        _, bindings = state_store.get_domain(self.root, "plan", draft["id"], "metricBindings")
        self.assertFalse(any(b.get("resultId") == kr_del["id"] for b in (bindings or [])))
        _, order = state_store.get_domain(self.root, "plan", draft["id"], "planOrder")
        self.assertNotIn(kr_del["id"], ((order or {}).get("resultOrder") or {}).get(g1["id"], []))

        # Archive a clean draft KR and check reassign_to / cascade_results on non-empty draft objectives.
        kr_arc = self.cli("okr-create", "Архивный КР", "--objective-id", g1["id"], "--request-id", "l3-arc")
        arc_prev = self.cli("okr-delete", kr_arc["id"], "--archive", "--revision", kr_arc["revision"], "--preview")
        arc_res = self.cli("okr-delete", kr_arc["id"], "--archive", "--revision", kr_arc["revision"], "--token", arc_prev["token"])
        self.assertTrue((self.root / arc_res["to"]).is_file())

        kr_move_a = self.cli("okr-create", "Перепривязанный КР", "--objective-id", g2["id"], "--task", shared_task["id"], "--request-id", "l3-ra")
        # Deleting non-empty objective without cascade_results or reassign_to fails with 409.
        g2_rev = self.cli("okr-show", g2["id"])["revision"]
        self.http("/api/plan/okr/delete", {"id": g2["id"], "revision": g2_rev, "preview": True}, status=409)
        re_prev = self.cli("okr-delete", g2["id"], "--reassign-to", g1["id"], "--revision", g2_rev, "--preview")
        self.cli("okr-delete", g2["id"], "--reassign-to", g1["id"], "--revision", g2_rev, "--token", re_prev["token"])
        self.assertEqual(self.cli("okr-show", kr_move_a["id"])["objectiveId"], g1["id"])

        g3 = self.cli("okr-objective-create", "Цель для каскада", "--plan", draft["id"], "--direction", self.dir_perf, "--request-id", "l3-g3")
        kr_cas = self.cli("okr-create", "Каскадный КР", "--objective-id", g3["id"], "--task", shared_task["id"], "--request-id", "l3-cas")
        g3_rev = self.cli("okr-show", g3["id"])["revision"]
        cas_prev = self.cli("okr-delete", g3["id"], "--cascade-results", "--revision", g3_rev, "--preview")
        self.cli("okr-delete", g3["id"], "--cascade-results", "--revision", g3_rev, "--token", cas_prev["token"])
        self.assertFalse((self.root / kr_cas["path"]).exists())
        self.assertTrue((self.root / shared_task["path"]).is_file())

        # 2. Active KR with measurement/outcome/snapshot and closed KR/plan are protected (ConflictError / 409).
        act = self.cli("plan-create", "Активный L3", "--period", "2027-Q3", "--status", "active", "--request-id", "l3-act")
        g_act = self.cli("okr-objective-create", "Активная цель", "--plan", act["id"], "--direction", self.dir_it, "--request-id", "l3-gact")
        kr_meas = self.cli("okr-create", "КР с замером", "--objective-id", g_act["id"], "--unit", "шт", "--target", "5", "--request-id", "l3-meas")
        kr_out = self.cli("okr-create", "КР со сроком", "--objective-id", g_act["id"], "--request-id", "l3-out")
        kr_snap = self.cli("okr-create", "КР со снимком", "--objective-id", g_act["id"], "--request-id", "l3-snap")
        src = self.note_source("Факт замера", "2026-11-10 выполнено 4 шт", direction=self.dir_it)
        self.cli("okr-measure", kr_meas["id"], "--value", "4", "--date", "2026-11-10",
                 "--source", src["path"], "--line", str(src["line"]), "--revision", kr_meas["revision"])
        self.cli("gantt-outcome", act["id"], "result/" + kr_out["id"], "--mode", "deadline", "--due", "2027-08-15",
                 "--actor", "manual", "--revision", self.cli("gantt-outcomes", act["id"])["revision"])
        # Save a gantt report snapshot referencing kr_snap before deleting.
        rep_before = self.http(f"/api/plan/report?id={act['id']}&asOf=2026-11-10")
        self.http("/api/plan/report/save", {"id": act["id"], "asOf": "2026-11-10", "revision": rep_before["revision"]})

        for protected_id in (kr_meas["id"], kr_out["id"], kr_snap["id"]):
            rev = self.cli("okr-show", protected_id)["revision"]
            err = self.http("/api/plan/okr/delete", {"id": protected_id, "revision": rev, "preview": True}, status=409)
            self.assertIn("plan-scope --exclude", err["error"])
            self.assertTrue(self.mcp.call_tool("okr_manage", {"action": "delete", "id": protected_id, "revision": rev, "preview": True})["isError"])

        # Closed plan and closed KR are rejected.
        act_close_prev = self.cli("plan-close", act["id"])
        self.cli("plan-close", act["id"], "--apply", act_close_prev["revision"])
        self.http("/api/plan/delete", {"id": act["id"], "revision": self.cli("plan-summary", act["id"])["revision"], "preview": True}, status=409)
        self.http("/api/plan/okr/delete", {"id": kr_meas["id"], "revision": self.cli("okr-show", kr_meas["id"])["revision"], "preview": True}, status=409)

        # Clean draft plan deletion & archiving succeed and leave check --links == ok.
        del_plan = self.cli("plan-create", "Удаляемый драфт", "--status", "draft", "--request-id", "l3-del-p")
        dp_g = self.cli("okr-objective-create", "Цель плана", "--plan", del_plan["id"], "--direction", self.dir_it, "--request-id", "l3-dpg")
        self.cli("okr-create", "КР плана", "--objective-id", dp_g["id"], "--task", shared_task["id"], "--request-id", "l3-dpk")
        dp_rev = self.cli("plan-summary", del_plan["id"])["revision"]
        dp_prev = self.cli("plan-delete", del_plan["id"], "--revision", dp_rev, "--preview")
        self.cli("plan-delete", del_plan["id"], "--revision", dp_rev, "--token", dp_prev["token"])
        self.assertFalse((self.root / del_plan["path"]).exists())
        self.assertTrue((self.root / shared_task["path"]).is_file())
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

    def test_l4_same_plan_okr_move_and_plan_rename(self) -> None:
        draft = self.cli("plan-create", "Драфт L4", "--period", "2027-Q2", "--status", "draft", "--request-id", "l4-p")
        obj1 = self.cli("okr-objective-create", "Цель 1 (ИТ)", "--plan", draft["id"], "--direction", self.dir_it, "--request-id", "l4-o1")
        obj2 = self.cli("okr-objective-create", "Цель 2 (ИТ)", "--plan", draft["id"], "--direction", self.dir_it, "--request-id", "l4-o2")
        obj3 = self.cli("okr-objective-create", "Цель 3 (Парфюмерия)", "--plan", draft["id"], "--direction", self.dir_perf, "--request-id", "l4-o3")

        tasks = [self.cli("task-create", f"Задача L4 #{i}", "--direction", self.dir_it) for i in range(1, 4)]
        milestone = self.cli("task-create", "Веха L4", "--kind", "milestone", "--direction", self.dir_it)
        self.cli("plan-add", draft["id"], milestone["id"])

        kr = self.cli(
            "okr-create", "КР с 3 задачами", "--objective-id", obj1["id"], "--unit", "шт", "--target", "10",
            "--task", tasks[0]["id"], "--task", tasks[1]["id"], "--task", tasks[2]["id"], "--request-id", "l4-kr",
        )
        kr = self.cli("okr-context", kr["id"], self.proj_it, "--add", "--revision", kr["revision"])
        crit = self.cli(
            "okr-criterion-add", kr["id"], "Критерий L4", "--kind", "numeric", "--primary",
            "--operator", ">=", "--target", "10", "--revision", kr["revision"], "--request-id", "l4-c1",
        )
        kr_rev = crit["revision"]
        for tid, w in zip((tasks[0]["id"], tasks[1]["id"], tasks[2]["id"]), ("0.5", "0.3", "0.2")):
            res_w = self.cli("okr-weight", kr["id"], "--task", tid, "--value", w, "--revision", kr_rev)
            kr_rev = res_w["revision"]
        self.cli(
            "gantt-metric", draft["id"], kr["id"], crit["criterion"]["id"], "--owner", "result",
            "--point", f"{milestone['id']}=target", "--revision", self.cli("plan-summary", draft["id"])["revision"],
        )
        self.cli(
            "gantt-outcome", draft["id"], "result/" + kr["id"], "--mode", "deadline", "--due", "2027-06-15",
            "--actor", "manual", "--revision", self.cli("gantt-outcomes", draft["id"])["revision"],
        )

        # Verify bare objective link rewrites on move to obj2, then "Цель плана — " link rewrites on move to obj3.
        kr_file = self.root / kr["path"]
        self.assertNotIn("Цель плана — ", kr_file.read_text(encoding="utf-8"))
        moved_1 = self.cli("okr-move", kr["id"], "--to-objective", obj2["id"], "--revision", self.cli("okr-show", kr["id"])["revision"])
        self.assertEqual(moved_1["objectiveId"], obj2["id"])
        self.assertNotIn(storage.quote(Path(obj1["path"]).name), kr_file.read_text(encoding="utf-8"))

        # Rewrite body objective link to include "Цель плана — " prefix and move to obj3 (different direction).
        obj2_link = f"[{obj2['title']}](Objectives/{storage.quote(Path(obj2['path']).name)})"
        raw_text = kr_file.read_text(encoding="utf-8")
        self.assertIn(obj2_link, raw_text)
        kr_file.write_text(raw_text.replace(obj2_link, "Цель плана — " + obj2_link), encoding="utf-8")
        bare_rev = self.cli("okr-show", kr["id"])["revision"]

        # Without --allow-direction-change, moving across directions fails naming both directions.
        bad = run_cli(self.root, "okr-move", kr["id"], "--to-objective", obj3["id"], "--revision", bare_rev)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("Управление ИТ-проектами", bad.stderr)
        self.assertIn("Парфюмерия", bad.stderr)

        moved_2 = self.cli(
            "okr-move", kr["id"], "--to-objective", obj3["id"], "--allow-direction-change", "--revision", bare_rev,
        )
        self.assertEqual((moved_2["objectiveId"], moved_2["direction"]), (obj3["id"], self.dir_perf))
        updated_body = kr_file.read_text(encoding="utf-8")
        self.assertIn(storage.quote(Path(obj3["path"]).name), updated_body)
        self.assertIn(storage.quote(Path(storage.find_record(self.root, self.dir_perf)).name), updated_body)

        # Verify tasks, weights, criteria, context project, metricBindings, and outcomeHistory survived with no transfers/decisions.
        shown = self.cli("okr-show", kr["id"])
        self.assertEqual({t["id"] for t in shown["tasks"]}, {t["id"] for t in tasks})
        self.assertEqual(self.cli("okr-show", kr["id"], "--projects")["items"][0]["id"], self.proj_it)
        self.assertEqual(self.cli("okr-show", kr["id"], "--criteria")["items"][0]["id"], crit["criterion"]["id"])
        report = self.http(f"/api/plan/report?id={draft['id']}")
        self.assertEqual(report["decisions"], [])
        self.assertEqual(report.get("transfers", []), [])
        obj1_res = next(o["results"] for o in report["objectives"] if o["id"] == obj1["id"])
        obj3_res = next(o["results"] for o in report["objectives"] if o["id"] == obj3["id"])
        self.assertEqual(obj1_res, [])
        self.assertEqual([r["id"] for r in obj3_res], [kr["id"]])
        self.assertEqual(obj3_res[0]["outcome"]["due"], "2027-06-15")

        # plan-rename on draft with --period and --sync-filename rewrites links cleanly.
        ref_note = self.cli(
            "create", "note", "Заметка на план",
            "--body", f"См. [план](../Plans/{storage.quote(Path(draft['path']).name)}).",
        )
        p_rev = self.cli("plan-summary", draft["id"])["revision"]
        ren_prev = self.cli(
            "plan-rename", draft["id"], "--title", "Утверждаемый Q3", "--period", "2027-Q3",
            "--sync-filename", "--revision", p_rev, "--preview",
        )
        ren_draft = self.cli(
            "plan-rename", draft["id"], "--title", "Утверждаемый Q3", "--period", "2027-Q3",
            "--sync-filename", "--revision", p_rev, "--token", ren_prev["token"],
        )
        self.assertEqual((ren_draft["title"], ren_draft["period"]), ("Утверждаемый Q3", "2027-Q3"))
        self.assertEqual(ren_draft["to"], "Plans/Утверждаемый Q3.md")
        self.assertIn("%D0%A3%D1%82%D0%B2%D0%B5%D1%80%D0%B6%D0%B4%D0%B0%D0%B5%D0%BC%D1%8B%D0%B9%20Q3.md",
                      (self.root / ref_note["path"]).read_text(encoding="utf-8"))
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

        # Activate plan -> rename works on active, then close -> rename rejected (409).
        act = self.cli("plan-activate", draft["id"], "--revision", ren_draft["revision"], "--request-id", "l4-act")
        ren_act = self.cli("plan-rename", draft["id"], "--title", "Активный Q3", "--revision", act["revision"])
        self.assertEqual(ren_act["title"], "Активный Q3")
        close_prev = self.cli("plan-close", draft["id"])
        self.cli("plan-close", draft["id"], "--apply", close_prev["revision"])
        self.http("/api/plan/rename", {"id": draft["id"], "title": "Закрытый?"}, status=409)

    def test_l5_criterion_rename_and_delete_across_interfaces(self) -> None:
        draft = self.cli("plan-create", "Драфт L5", "--period", "2027-Q2", "--status", "draft", "--request-id", "l5-p")
        goal = self.cli("okr-objective-create", "Качество", "--plan", draft["id"], "--direction", self.dir_it, "--request-id", "l5-g")
        milestone = self.cli("task-create", "Контрольная веха", "--kind", "milestone", "--direction", self.dir_it)
        milestone2 = self.cli("task-create", "Контрольная веха 2", "--kind", "milestone", "--direction", self.dir_it)
        milestone3 = self.cli("task-create", "Контрольная веха 3", "--kind", "milestone", "--direction", self.dir_it)
        self.cli("plan-add", draft["id"], milestone["id"])
        self.cli("plan-add", draft["id"], milestone2["id"])
        self.cli("plan-add", draft["id"], milestone3["id"])

        kr = self.cli(
            "okr-create", "Стабильность сервиса", "--objective-id", goal["id"],
            "--unit", "%", "--target", "99", "--request-id", "l5-kr",
        )
        self.cli(
            "gantt-metric", draft["id"], kr["id"], "primary", "--owner", "result",
            "--point", f"{milestone3['id']}=target", "--revision", self.cli("plan-summary", draft["id"])["revision"],
        )
        c_primary = self.cli(
            "okr-criterion-add", kr["id"], "Доступность", "--kind", "numeric", "--primary",
            "--operator", ">=", "--target", "99", "--revision", kr["revision"], "--request-id", "l5-c1",
        )
        c1_id = c_primary["criterion"]["id"]
        c_meas = self.cli(
            "okr-criterion-add", kr["id"], "Время ответа", "--kind", "numeric", "--unit", "мс",
            "--operator", "<=", "--target", "120", "--revision", c_primary["revision"], "--request-id", "l5-c2",
        )
        c2_id = c_meas["criterion"]["id"]
        c_base = self.cli(
            "okr-criterion-add", kr["id"], "Ошибки 5xx", "--kind", "numeric", "--unit", "шт",
            "--operator", "<=", "--target", "2", "--revision", c_meas["revision"], "--request-id", "l5-c3",
        )
        c3_id = c_base["criterion"]["id"]
        c_res = self.cli(
            "okr-criterion-add", kr["id"], "Пробный чек", "--kind", "boolean",
            "--revision", c_base["revision"], "--request-id", "l5-c4",
        )
        c4_id = c_res["criterion"]["id"]

        # Bind c1_id and c2_id in metricBindings (plus inject a legacy "primary" binding to verify cleanup).
        p_rev = self.cli("plan-summary", draft["id"])["revision"]
        self.cli("gantt-metric", draft["id"], kr["id"], c1_id, "--owner", "result", "--point", f"{milestone['id']}=target", "--revision", p_rev)
        p_rev = self.cli("plan-summary", draft["id"])["revision"]
        self.cli("gantt-metric", draft["id"], kr["id"], c2_id, "--owner", "result", "--point", f"{milestone2['id']}=target", "--revision", p_rev)

        # Record measurement on c2, baseline on c3, resolution on c4.
        src = self.note_source("Замер SLA", "2026-11-10 время ответа 110 мс; ошибок 5 шт; пробный чек подтверждён.", direction=self.dir_it)
        obs = self.cli(
            "okr-criterion-measure", kr["id"], c2_id, "--value", "110", "--date", "2026-11-10",
            "--source", src["path"], "--line", str(src["line"]), "--revision", c_res["revision"],
        )
        base = self.cli(
            "okr-criterion-measure", kr["id"], c3_id, "--baseline", "--value", "5", "--date", "2026-11-10",
            "--source", src["path"], "--line", str(src["line"]), "--revision", obs["revision"],
        )
        resolved = self.cli(
            "okr-criterion-resolve", kr["id"], c4_id, "--resolution", "accepted_by_stakeholder", "--date", "2026-11-10",
            "--source", src["path"], "--line", str(src["line"]), "--reason", "Принято на демо", "--revision", base["revision"],
        )

        # Rename c2 via CLI, HTTP, and MCP -> preserves measurement & metricBinding.
        ren_cli = self.cli(
            "okr-criterion-rename", kr["id"], c2_id, "--title", "Задержка p95",
            "--short-label", "p95", "--revision", resolved["revision"],
        )
        self.assertEqual((ren_cli["criterion"]["title"], ren_cli["criterion"]["shortLabel"]), ("Задержка p95", "p95"))
        ren_http = self.http("/api/plan/okr/criterion-rename", {
            "id": kr["id"], "criterionId": c2_id, "title": "Задержка p99", "shortLabel": "p99", "revision": ren_cli["revision"],
        })
        c2_http = next(c for c in ren_http["criteria"] if c["id"] == c2_id)
        self.assertEqual((c2_http["title"], c2_http["shortLabel"], c2_http["measurement"]["value"]), ("Задержка p99", "p99", "110"))
        ren_mcp = call_mcp(self.mcp, "okr_manage", {
            "action": "criterion_rename", "id": kr["id"], "criterion_id": c2_id,
            "title": "Задержка p99 MCP", "short_label": None, "revision": ren_http["revision"],
        })
        c2_mcp = next(c for c in ren_mcp["criteria"] if c["id"] == c2_id)
        self.assertEqual((c2_mcp["title"], c2_mcp.get("shortLabel"), c2_mcp["measurement"]["value"]), ("Задержка p99 MCP", None, "110"))
        _, post_ren_bindings = state_store.get_domain(self.root, "plan", draft["id"], "metricBindings")
        self.assertTrue(any(b.get("resultId") == kr["id"] and b.get("criterionId") == c2_id for b in (post_ren_bindings or [])))

        # Criteria with measurement, baseline, or resolution are blocked from deletion (hinting cancelled).
        for blocked_cid in (c2_id, c3_id, c4_id):
            err = self.http("/api/plan/okr/criterion-delete", {
                "id": kr["id"], "criterionId": blocked_cid, "revision": ren_mcp["revision"], "preview": True,
            }, status=409)
            self.assertIn("cancelled", err["error"])
            self.assertTrue(self.mcp.call_tool("okr_manage", {
                "action": "criterion_delete", "id": kr["id"], "criterion_id": blocked_cid,
                "revision": ren_mcp["revision"], "preview": True,
            })["isError"])

        # Deleting clean primary criterion clears unit/target YAML on KR and removes both c1_id & "primary" bindings without ghost synthesis!
        del_prev = self.cli("okr-criterion-delete", kr["id"], c1_id, "--revision", ren_mcp["revision"], "--preview")
        self.assertTrue(del_prev["primary"])
        del_res = self.cli("okr-criterion-delete", kr["id"], c1_id, "--revision", ren_mcp["revision"], "--token", del_prev["token"])
        self.assertIsNone(del_res["unit"])
        self.assertIsNone(del_res["target"])

        reopened = self.cli("okr-show", kr["id"], "--criteria")
        self.assertEqual([c["id"] for c in reopened["items"]], [c2_id, c3_id, c4_id])
        self.assertNotIn("primary", [c["id"] for c in reopened["items"]])
        kr_text = (self.root / kr["path"]).read_text(encoding="utf-8")
        self.assertNotIn("\nunit:", kr_text)
        self.assertNotIn("\ntarget:", kr_text)
        _, post_del_bindings = state_store.get_domain(self.root, "plan", draft["id"], "metricBindings")
        remaining_cids = {b.get("criterionId") for b in (post_del_bindings or []) if b.get("resultId") == kr["id"]}
        self.assertEqual(remaining_cids, {c2_id})
        self.assertEqual(self.cli("check", "--links")["status"], "ok")


if __name__ == "__main__":
    unittest.main()
