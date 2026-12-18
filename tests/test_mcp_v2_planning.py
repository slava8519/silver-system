"""MCP v2 parity tests for Delivery Report v2, gantt_transfer, OKR ratios, and scenario protection."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from second_brain import mcp_server
from second_brain.core import storage
from second_brain.interfaces.cli import runner
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Planning, Schedule

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class MCPV2PlanningTests(MCPServerFixture):
    def setUp(self) -> None:
        super().setUp()
        self.server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(self.server.close)
        self.call = self._call_helper(self.server)
        self.parser = runner.command_line()

    def cli(self, *args: str) -> dict[str, Any]:
        result = runner.run(self.parser.parse_args(["--vault", str(self.root), "--json", *args]))
        assert isinstance(result, dict)
        return result

    def _note_source(self, direction_id: str, title: str, text: str) -> dict[str, Any]:
        note = storage.create(self.root, "note", title, text, direction=direction_id)
        rel = note.relative_to(self.root).as_posix()
        line = note.read_text(encoding="utf-8").splitlines().index(text) + 1
        return {"path": rel, "line": line, "quote": text}

    def test_delivery_report_v2_default_metric_month_edit_brief_and_metrics_as_of(self) -> None:
        day = date.today().isoformat()
        month = day[:7]
        plan = Planning(self.root).create_plan("Q4 Delivery")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "Platform"))["id"]
        goal = KeyResults(self.root).create_objective("Reliability", plan_id=plan, direction=area)
        task = Planning(self.root).create_task("Load test", direction=area, due=day)
        Planning(self.root).add_task(plan, task["id"])
        kr = KeyResults(self.root).create(
            "Error budget", objective_id=goal["id"], unit="%", target="99", task_ids=[task["id"]],
        )
        src = self._note_source(area, "Ops Log", f"{day} Actual uptime 99.5% after load test.")
        KeyResults(self.root).measure(kr["id"], value="99.5", date=day, source=src, revision=kr["revision"])

        # Default report is v2 (legacy=False), matching CLI gantt-report without --legacy.
        v2_report = self.call("plan_read", {"action": "report", "id": plan, "date": day, "metric_month": month})
        cli_report = self.cli("gantt-report", plan, "--as-of", day, "--metric-month", month)
        self.assertEqual(v2_report["formatVersion"], 2)
        self.assertEqual(v2_report["metricMonth"], month)
        self.assertEqual(v2_report["revision"], cli_report["revision"])
        self.assertEqual(v2_report["objectives"][0]["summary"]["status"], "unchecked")

        # edit_report is rejected on v2; edit_brief updates summary & escalation.
        self.call(
            "plan_gantt",
            {
                "action": "edit_report", "id": plan, "date": day, "revision": v2_report["revision"],
                "cells": [{"resultId": kr["id"], "month": month, "field": "done", "text": "Load test passed."}],
            },
            expect_error=True,
        )
        briefed = self.call(
            "plan_gantt",
            {
                "action": "edit_brief", "id": plan, "date": day, "revision": v2_report["revision"],
                "metric_month": month,
                "fragments": [{"objectiveId": goal["id"], "field": "summary", "text": "Uptime 99.5% verified.", "sources": [src]}],
            },
        )
        self.assertNotEqual(briefed["revision"], v2_report["revision"])
        saved = self.call(
            "plan_gantt",
            {"action": "save_report", "id": plan, "date": day, "revision": briefed["revision"], "metric_month": month},
        )
        frozen = self.call("plan_read", {"action": "report", "id": plan, "snapshot_id": saved["snapshotId"]})
        self.assertTrue(frozen["readOnly"])
        self.assertEqual(frozen["objectives"][0]["summary"]["text"], "Uptime 99.5% verified.")
        self.call("plan_read", {"action": "report", "id": plan, "snapshot_id": saved["snapshotId"], "metric_month": month}, expect_error=True)

        # plan_read(action="metrics") permits as_of and metric_month, while rejecting as_of on other actions.
        metrics = self.call("plan_read", {"action": "metrics", "id": plan, "as_of": day, "metric_month": month})
        cli_metrics = self.cli("gantt-metrics", plan, "--as-of", day, "--month", month)
        self.assertEqual(metrics["metricMonth"], month)
        self.assertEqual(len(metrics["items"]), len(cli_metrics["items"]))
        self.assertEqual(metrics["items"][0]["measurement"]["value"], cli_metrics["items"][0]["measurement"]["value"])
        self.call("plan_read", {"action": "summary", "id": plan, "as_of": day}, expect_error=True)
        self.call("plan_read", {"action": "metrics", "id": plan, "history_offsets": {"due": 0}}, expect_error=True)

    def test_set_outcome_v2_and_gantt_transfer_parity(self) -> None:
        plan_a = Planning(self.root).create_plan("Plan A")["id"]
        plan_b = Planning(self.root).create_plan("Plan B")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "Core"))["id"]
        goal_a = KeyResults(self.root).create_objective("Goal A", plan_id=plan_a, direction=area)
        goal_b = KeyResults(self.root).create_objective("Goal B", plan_id=plan_b, direction=area)
        kr = KeyResults(self.root).create("Ship API", objective_id=goal_a["id"])
        src_prop = self._note_source(area, "Proposal", "Suggest delivering Ship API in 2026-11.")
        src_nov = self._note_source(area, "Agreement", "Agreed due month for Ship API is 2026-11.")
        src_done = self._note_source(area, "Completion", "2026-11-20 Ship API delivered and accepted.")
        src_agree = self._note_source(area, "Decision", "Customer approved deadline moved to agreed due 2026-12.")
        src_clear = self._note_source(area, "Rescope", "Deadline cleared for transfer; completion was withdrawn.")

        rev = self.call("plan_read", {"action": "outcomes", "id": plan_a})["revision"]
        proposed = self.call(
            "plan_gantt",
            {
                "action": "set_outcome", "id": plan_a, "owner_key": f"result/{kr['id']}", "mode": "deadline",
                "revision": rev, "proposed_month": "2026-11", "reason": "Team proposed November", "sources": [src_prop],
            },
        )
        self.assertTrue(proposed["changed"])
        cleared_prop = self.call(
            "plan_gantt",
            {
                "action": "set_outcome", "id": plan_a, "owner_key": f"result/{kr['id']}", "mode": "deadline",
                "revision": proposed["revision"], "clear_proposal": True, "reason": "Withdrawn",
            },
        )
        agreed = self.call(
            "plan_gantt",
            {
                "action": "set_outcome", "id": plan_a, "owner_key": f"result/{kr['id']}", "mode": "deadline",
                "revision": cleared_prop["revision"], "due_month": "2026-11", "completed": "2026-11-20",
                "reason": "Agreed and delivered in November", "sources": [src_nov, src_done],
            },
        )
        # Updating due_month while omitting completed preserves completed date.
        updated_month = self.call(
            "plan_gantt",
            {
                "action": "set_outcome", "id": plan_a, "owner_key": f"result/{kr['id']}", "mode": "deadline",
                "revision": agreed["revision"], "due_month": "2026-12", "customer_decision": True,
                "reason": "Customer updated month", "sources": [src_agree, src_done],
            },
        )
        out_row = self.call("plan_read", {"action": "outcomes", "id": plan_a, "owner_key": f"result/{kr['id']}"})["items"][0]["outcome"]
        self.assertEqual((out_row["dueMonth"], out_row["completed"], out_row["customerApproved"]), ("2026-12", "2026-11-20", True))

        # Clear completion & deadline so KR can be transferred via gantt_transfer.
        cleared = self.call(
            "plan_gantt",
            {
                "action": "set_outcome", "id": plan_a, "owner_key": f"result/{kr['id']}", "mode": "deadline",
                "revision": updated_month["revision"], "clear_deadline": True, "completed": None,
                "reason": "Re-scope transfer", "sources": [src_clear],
            },
        )
        rev_b = self.call("plan_read", {"action": "view", "id": plan_b})["revision"]
        self.call(
            "plan_gantt",
            {
                "action": "gantt_transfer", "id": plan_a, "result_id": kr["id"],
                "target_plan_id": plan_b, "target_objective_id": goal_b["id"],
                "revision": cleared["revision"], "target_revision": rev_b,
                "reason": "Customer moved to Plan B", "sources": [src_agree], "actor": "manual",
            },
            expect_error=True,
        )
        preview = self.call(
            "plan_gantt",
            {
                "action": "gantt_transfer", "id": plan_a, "result_id": kr["id"],
                "target_plan_id": plan_b, "target_objective_id": goal_b["id"],
                "revision": cleared["revision"], "target_revision": rev_b,
                "reason": "Customer moved to Plan B", "sources": [src_agree],
                "due_month": "2026-12", "customer_decision": True,
            },
        )
        self.assertFalse(preview["applied"])
        self.assertTrue(preview["token"])
        applied = self.call(
            "plan_gantt",
            {
                "action": "gantt_transfer", "id": plan_a, "result_id": kr["id"],
                "target_plan_id": plan_b, "target_objective_id": goal_b["id"],
                "revision": cleared["revision"], "target_revision": rev_b,
                "reason": "Customer moved to Plan B", "sources": [src_agree],
                "due_month": "2026-12", "customer_decision": True, "token": preview["token"],
            },
        )
        self.assertTrue(applied["applied"])
        board_b = self.call("okr_read", {"action": "board", "plan_id": plan_b})
        self.assertEqual(board_b["objectives"][0]["results"][0]["id"], kr["id"])

    def test_okr_criteria_v2_ratios_and_scenario_owner_confirmed(self) -> None:
        plan = Planning(self.root).create_plan("OKR Ratio")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "Infra"))["id"]
        goal = KeyResults(self.root).create_objective("Quality", plan_id=plan, direction=area)
        kr = KeyResults(self.root).create("Success rate", objective_id=goal["id"], unit="%", target="80")
        src_def = self._note_source(area, "Charter", "Target >= 80% monthly across builds.")
        src_obs = self._note_source(area, "Metrics", "2026-11-30 Passed 9 of 10 builds (90%).")

        # Primary ratio criterion via criterion_add with period/mode/ratio/owner_confirmed.
        added = self.call(
            "okr_manage",
            {
                "action": "criterion_add", "id": kr["id"], "title": "Build pass ratio",
                "kind": "numeric", "primary": True, "operator": ">=", "target": 80,
                "period": "month", "mode": "once", "ratio": True, "owner_confirmed": True,
                "reason": "Owner defined ratio metric", "source": src_def,
                "revision": kr["revision"], "request_id": "crit-ratio-1",
            },
        )
        cid = added["criteria"][0]["id"]
        self.assertTrue(added["criteria"][0]["ratio"])

        # Measure primary ratio via okr_manage(action="measure") with numerator/denominator only.
        measured = self.call(
            "okr_manage",
            {
                "action": "measure", "id": kr["id"], "numerator": 9, "denominator": 10,
                "date": "2026-11-30", "source": src_obs, "revision": added["revision"],
            },
        )
        prim_obs = measured["criteria"][0]["history"][0]
        self.assertEqual((prim_obs["numerator"], prim_obs["denominator"], prim_obs["value"]), (9, 10, "90"))
        self.call("okr_manage", {"action": "measure", "id": kr["id"], "date": "2026-11-30", "source": src_obs, "revision": measured["revision"]}, expect_error=True)

        # Secondary ratio criterion via criterion_target + criterion_measure.
        sec = self.call(
            "okr_manage",
            {
                "action": "criterion_add", "id": kr["id"], "title": "Canary rate",
                "kind": "numeric", "unit": "%", "operator": ">=", "target": 50,
                "period": "month", "mode": "every", "ratio": True,
                "revision": measured["revision"], "request_id": "crit-ratio-2",
            },
        )
        sec_id = next(c["id"] for c in sec["criteria"] if c["id"] != cid)
        targeted = self.call(
            "okr_manage",
            {
                "action": "criterion_target", "id": kr["id"], "criterion_id": sec_id,
                "operator": ">=", "target": 75, "period": "month", "mode": "once",
                "owner_confirmed": True, "reason": "Adjusted threshold", "source": src_def,
                "revision": sec["revision"],
            },
        )
        sec_row = next(c for c in targeted["criteria"] if c["id"] == sec_id)
        # Omitting ratio on criterion_target preserves existing ratio=True.
        self.assertTrue(sec_row["ratio"])
        self.assertEqual(sec_row["mode"], "once")
        sec_meas = self.call(
            "okr_manage",
            {
                "action": "criterion_measure", "id": kr["id"], "criterion_id": sec_id,
                "numerator": 9, "denominator": 10, "date": "2026-11-30", "source": src_obs,
                "revision": targeted["revision"],
            },
        )
        sec_after = next(c for c in sec_meas["criteria"] if c["id"] == sec_id)
        sec_obs = sec_after["history"][0]
        self.assertEqual((sec_obs["numerator"], sec_obs["denominator"], sec_obs["value"]), (9, 10, "90"))

        # task_manage(action="scenario"): rejects owner_confirmed=True and points protectedTotal>0 to schedule/Gantt.
        t = Planning(self.root).create_task("Manual task", direction=area, due="2026-12-10")
        sched = Schedule(self.root)
        prev = sched.preview(t["id"], "forecast", "2026-12-08", actor="manual")
        sched.apply(t["id"], "forecast", "2026-12-08", prev["revision"], actor="manual")
        scen_prev = self.call("task_manage", {"action": "scenario", "id": t["id"], "forecast": "2026-12-12"})
        self.assertEqual(scen_prev["protectedTotal"], 1)
        err_confirmed = self.call(
            "task_manage",
            {"action": "scenario", "id": t["id"], "forecast": "2026-12-12", "owner_confirmed": True},
            expect_error=True,
        )
        self.assertIn("action='schedule'", err_confirmed)
        err_protected = self.call(
            "task_manage",
            {"action": "scenario", "id": t["id"], "forecast": "2026-12-12", "revision": scen_prev["revision"]},
            expect_error=True,
        )
        self.assertIn("action='schedule'", err_protected)
