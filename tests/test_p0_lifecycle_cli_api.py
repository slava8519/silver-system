"""Smoke and integration tests for P0.4 facades, CLI, HTTP API, and MCP lifecycle interfaces."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from typing import Any

from second_brain.__main__ import command_line, run
from second_brain.core import storage
from second_brain.core.api import ConflictError
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer, tool_definitions
from second_brain.okr import api as okr_api
from second_brain.planning import api as planning_api
from second_brain.vault import api as vault_api


class P0LifecycleInterfacesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Vault"
        storage.initialize(self.root)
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
        self.proj = self.cli("create", "project", "Core Service", "--direction", self.dir_it)["id"]

    def cli(self, *args: str) -> Any:
        return run(self.parser.parse_args(["--vault", str(self.root), *args]))

    def http(self, path: str, data: dict[str, Any] | None = None, status: int = 200, *, lang: str | None = None) -> dict[str, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            url = path + (("&" if "?" in path else "?") + f"lang={lang}" if lang else "")
            conn.request(
                "GET" if data is None else "POST",
                url,
                body=None if data is None else json.dumps(data),
                headers={
                    "Content-Type": "application/json",
                    "Origin": f"http://127.0.0.1:{self.httpd.server_port}",
                    "X-Brain-Vault": self.httpd.vault_binding,
                },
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

    def test_domain_facades_export_p0_symbols(self) -> None:
        for name in (
            "move_key_result", "prepare_move_key_result",
            "rename_criterion", "prepare_rename_criterion",
            "delete_criterion", "prepare_delete_criterion",
            "prepare_rename",
        ):
            self.assertTrue(hasattr(okr_api, name), f"Missing okr.api.{name}")
        for name in (
            "activate_plan", "prepare_activate_plan",
            "rename_plan", "prepare_rename_plan",
            "prepare_close", "validate_period",
            "validate_plan_status", "validate_plan_bounds",
        ):
            self.assertTrue(hasattr(planning_api, name), f"Missing planning.api.{name}")
        for name in ("delete_okr_card", "archive_okr_card", "prepare_okr_removal", "sync_card_filename"):
            self.assertTrue(hasattr(vault_api, name), f"Missing vault.api.{name}")

    def test_plan_create_activate_list_and_okr_options_across_interfaces(self) -> None:
        active = self.cli("plan-create", "Active Q1", "--period", "2027-Q1", "--status", "active", "--request-id", "p-act")
        self.assertEqual((active["status"], active["period"]), ("active", "2027-Q1"))

        draft_cli = self.cli(
            "plan-create", "Draft Q2", "--period", "2027-Q2",
            "--start", "2027-04-01", "--end", "2027-06-30", "--status", "draft", "--request-id", "p-draft-cli",
        )
        self.assertEqual((draft_cli["status"], draft_cli["period"], draft_cli["start"], draft_cli["end"]),
                         ("draft", "2027-Q2", "2027-04-01", "2027-06-30"))

        draft_http = self.http("/api/plan/create", {
            "title": "Draft HTTP", "period": "2027-Q3", "start": "2027-07-01",
            "end": "2027-09-30", "status": "draft", "requestId": "p-draft-http",
        })
        self.assertEqual((draft_http["status"], draft_http["period"], draft_http["start"], draft_http["end"]),
                         ("draft", "2027-Q3", "2027-07-01", "2027-09-30"))

        draft_mcp = self.mcp_call("plan_gantt", {
            "action": "create", "title": "Draft MCP", "period": "2027-Q4",
            "start": "2027-10-01", "end": "2027-12-31", "status": "draft", "request_id": "p-draft-mcp",
        })
        self.assertEqual((draft_mcp["status"], draft_mcp["period"], draft_mcp["start"], draft_mcp["end"]),
                         ("draft", "2027-Q4", "2027-10-01", "2027-12-31"))

        # resolve_active_plan_id ignores draft plans when a single active plan exists.
        self.assertEqual(planning_api.resolve_active_plan_id(self.root), active["id"])

        # Draft plans cannot be closed before activation.
        with self.assertRaises(ConflictError):
            self.cli("plan-close", draft_cli["id"])

        # plan-list and MCP plan_read/plan_gantt filter by draft/active/closed.
        self.assertEqual(len(self.cli("plan-list", "--status", "draft")["items"]), 3)
        self.assertEqual(len(self.cli("plan-list", "--status", "active")["items"]), 1)
        self.assertEqual(len(self.mcp_call("plan_read", {"action": "list", "status": "draft"})["items"]), 3)

        # /api/plan/okr-options includes both active and draft plans + objectives.
        goal_draft = self.cli("okr-objective-create", "Draft Goal", "--plan", draft_cli["id"],
                              "--direction", self.dir_it, "--request-id", "g-draft")
        goal_active = self.cli("okr-objective-create", "Active Goal", "--plan", active["id"],
                               "--direction", self.dir_it, "--request-id", "g-active")
        options = self.http("/api/plan/okr-options")
        by_id = {p["id"]: p for p in options["plans"]}
        self.assertEqual((by_id[draft_cli["id"]]["status"], by_id[draft_cli["id"]]["period"]), ("draft", "2027-Q2"))
        self.assertEqual({o["id"] for o in options["objectives"]}, {goal_draft["id"], goal_active["id"]})

        # Activate via CLI, HTTP, and MCP.
        act_cli = self.cli("plan-activate", draft_cli["id"], "--revision", draft_cli["revision"],
                           "--request-id", "act-1", "--as-of", "2027-04-01")
        self.assertEqual((act_cli["status"], act_cli["activatedAt"]), ("active", "2027-04-01"))
        # Re-activating without matching requestId fails with 409 on HTTP.
        err = self.http("/api/plan/activate", {
            "id": draft_cli["id"], "revision": act_cli["revision"], "requestId": "act-other",
        }, status=409, lang="en")
        self.assertEqual(err["error"], "The plan is already active.")

        act_http = self.http("/api/plan/activate", {
            "id": draft_http["id"], "revision": draft_http["revision"], "requestId": "act-2", "asOf": "2027-07-01",
        })
        self.assertEqual(act_http["status"], "active")

        act_mcp = self.mcp_call("plan_gantt", {
            "action": "activate", "plan_id": draft_mcp["id"],
            "revision": draft_mcp["revision"], "request_id": "act-3", "as_of": "2027-10-01",
        })
        self.assertEqual(act_mcp["status"], "active")

    def test_plan_rename_and_delete_with_sync_filename(self) -> None:
        plan = self.cli("plan-create", "Draft Plan Old", "--period", "2027-Q1", "--status", "draft", "--request-id", "p1")
        goal = self.cli("okr-objective-create", "Goal A", "--plan", plan["id"],
                        "--direction", self.dir_it, "--request-id", "g1")
        task = self.cli("task-create", "Shared Task", "--project", self.proj)
        kr = self.cli("okr-create", "KR A", "--objective-id", goal["id"], "--task", task["id"], "--request-id", "kr1")

        # Preview plan-rename via CLI with --sync-filename.
        prev = self.cli("plan-rename", plan["id"], "--title", "Draft Plan New", "--period", "2027-Q2",
                        "--sync-filename", "--preview")
        self.assertTrue(prev["preview"])
        self.assertTrue(prev["syncFilename"])
        renamed = self.cli("plan-rename", plan["id"], "--title", "Draft Plan New", "--period", "2027-Q2",
                           "--sync-filename", "--token", prev["token"])
        self.assertEqual((renamed["title"], renamed["period"]), ("Draft Plan New", "2027-Q2"))
        self.assertEqual(renamed["to"], "Plans/Draft Plan New.md")

        # HTTP plan-rename & MCP plan_gantt(action="rename").
        renamed_http = self.http("/api/plan/rename", {
            "id": plan["id"], "title": "Draft Plan HTTP", "syncFilename": True, "revision": renamed["revision"],
        })
        self.assertEqual(renamed_http["to"], "Plans/Draft Plan HTTP.md")
        renamed_mcp = self.mcp_call("plan_gantt", {
            "action": "rename", "plan_id": plan["id"], "title": "Draft Plan MCP",
            "sync_filename": True, "revision": renamed_http["revision"],
        })
        self.assertEqual(renamed_mcp["to"], "Plans/Draft Plan MCP.md")

        # Delete draft plan via preview -> token (preserves shared task & project).
        del_prev = self.http("/api/plan/delete", {"id": plan["id"], "revision": renamed_mcp["revision"], "preview": True})
        self.assertTrue(del_prev["preview"])
        deleted = self.http("/api/plan/delete", {
            "id": plan["id"], "revision": renamed_mcp["revision"], "token": del_prev["token"],
        })
        self.assertEqual(deleted["action"], "delete")
        self.assertEqual(self.cli("task-show", task["id"])["id"], task["id"])
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

        # Archive draft plan via CLI & MCP.
        p2 = self.cli("plan-create", "Archive CLI", "--status", "draft", "--request-id", "p2")
        p2_prev = self.cli("plan-delete", p2["id"], "--revision", p2["revision"], "--archive", "--preview")
        p2_arc = self.cli("plan-delete", p2["id"], "--revision", p2["revision"], "--archive", "--token", p2_prev["token"])
        self.assertEqual(p2_arc["action"], "archive")

        p3 = self.cli("plan-create", "Delete MCP", "--status", "draft", "--request-id", "p3")
        p3_prev = self.mcp_call("plan_gantt", {"action": "delete", "plan_id": p3["id"], "revision": p3["revision"], "preview": True})
        p3_del = self.mcp_call("plan_gantt", {"action": "delete", "plan_id": p3["id"], "revision": p3["revision"], "token": p3_prev["token"]})
        self.assertEqual(p3_del["action"], "delete")
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

    def test_okr_move_rename_sync_and_delete_across_interfaces(self) -> None:
        plan = self.cli("plan-create", "Draft Q1", "--period", "2027-Q1", "--status", "draft", "--request-id", "p-move")
        g1 = self.cli("okr-objective-create", "Goal IT", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "g1")
        g2 = self.cli("okr-objective-create", "Goal Perf", "--plan", plan["id"], "--direction", self.dir_perf, "--request-id", "g2")
        task = self.cli("task-create", "Keep Task", "--project", self.proj)
        kr = self.cli("okr-create", "Moveable KR", "--objective-id", g1["id"], "--task", task["id"], "--request-id", "kr-m")

        # Cross-direction move requires allow_direction_change=True.
        err = self.http("/api/plan/okr/move", {
            "id": kr["id"], "targetObjectiveId": g2["id"], "revision": kr["revision"],
        }, status=400, lang="en")
        self.assertIn("allow_direction_change=True", err["error"])

        # Move via CLI with --allow-direction-change and --preview -> --token.
        prev = self.cli("okr-move", kr["id"], "--to-objective", g2["id"], "--allow-direction-change",
                        "--index", "0", "--revision", kr["revision"], "--preview")
        moved = self.cli("okr-move", kr["id"], "--to-objective", g2["id"], "--allow-direction-change",
                         "--index", "0", "--revision", kr["revision"], "--token", prev["token"])
        self.assertEqual((moved["toObjectiveId"], moved["directionChanged"]), (g2["id"], True))

        # Move back via HTTP, then move again via MCP.
        moved_http = self.http("/api/plan/okr/move", {
            "resultId": kr["id"], "planId": plan["id"], "targetObjectiveId": g1["id"],
            "allowDirectionChange": True, "revision": moved["revision"],
        })
        self.assertEqual(moved_http["toObjectiveId"], g1["id"])
        moved_mcp = self.mcp_call("okr_manage", {
            "action": "move_kr", "id": kr["id"], "target_objective_id": g2["id"],
            "allow_direction_change": True, "revision": moved_http["revision"],
        })
        self.assertEqual(moved_mcp["toObjectiveId"], g2["id"])

        # okr-rename --sync-filename works in draft for Plans/OKR/*.md.
        ren_cli = self.cli("okr-rename", "key_result", kr["id"], "KR Renamed CLI",
                           "--revision", moved_mcp["revision"], "--sync-filename")
        self.assertEqual(ren_cli["to"], "Plans/OKR/KR Renamed CLI.md")
        ren_http = self.http("/api/plan/okr/rename", {
            "id": kr["id"], "kind": "key_result", "title": "KR Renamed HTTP",
            "revision": ren_cli["revision"], "syncFilename": True,
        })
        self.assertEqual(ren_http["to"], "Plans/OKR/KR Renamed HTTP.md")
        ren_mcp = self.mcp_call("okr_manage", {
            "action": "rename", "id": kr["id"], "kind": "key_result", "title": "KR Renamed MCP",
            "revision": ren_http["revision"], "sync_filename": True,
        })
        self.assertEqual(ren_mcp["to"], "Plans/OKR/KR Renamed MCP.md")

        # sync_filename on a task is rejected cleanly.
        self.http("/api/plan/okr/rename", {
            "id": task["id"], "kind": "task", "title": "Task New", "resultId": kr["id"],
            "revision": self.cli("task-show", task["id"])["revision"], "syncFilename": True,
        }, status=400)

        # Cascade-delete objective g2 in draft preserves shared task.
        g2_fresh = self.cli("okr-show", g2["id"])
        del_prev = self.cli("okr-delete", g2["id"], "--revision", g2_fresh["revision"], "--cascade-results", "--preview")
        deleted = self.cli("okr-delete", g2["id"], "--revision", g2_fresh["revision"], "--cascade-results", "--token", del_prev["token"])
        self.assertEqual(deleted["action"], "delete")
        self.assertEqual(self.cli("task-show", task["id"])["id"], task["id"])
        self.assertEqual(self.cli("check", "--links")["status"], "ok")

        # Active plan KR with measurement cannot be deleted; syncFilename on active is rejected.
        act = self.cli("plan-activate", plan["id"], "--revision", self.cli("plan-summary", plan["id"])["revision"],
                       "--request-id", "act-move")
        kr2 = self.cli("okr-create", "Active KR", "--objective-id", g1["id"], "--unit", "%", "--target", "80", "--request-id", "kr2")
        self.http("/api/plan/okr/rename", {
            "id": kr2["id"], "kind": "key_result", "title": "Should Fail Sync",
            "revision": kr2["revision"], "syncFilename": True,
        }, status=409)
        note = self.cli("create", "note", "Metrics", "--body", "2026-11-10 reached 85%")
        note_line = str(storage.read_record(self.root / note["path"])["body_start"])
        self.cli("okr-measure", kr2["id"], "--value", "85", "--date", "2026-11-10",
                 "--source", note["path"], "--line", note_line, "--revision", kr2["revision"])
        kr2_fresh = self.cli("okr-show", kr2["id"])
        self.http("/api/plan/okr/delete", {
            "id": kr2["id"], "revision": kr2_fresh["revision"], "preview": True,
        }, status=409)
        self.assertEqual(act["status"], "active")

    def test_okr_criterion_rename_and_delete_across_interfaces(self) -> None:
        plan = self.cli("plan-create", "Draft Crit", "--period", "2027-Q1", "--status", "draft", "--request-id", "p-crit")
        goal = self.cli("okr-objective-create", "Goal Crit", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "g-crit")
        kr = self.cli("okr-create", "Metric KR", "--objective-id", goal["id"], "--unit", "%", "--target", "90", "--request-id", "kr-crit")

        c1 = self.cli("okr-criterion-add", kr["id"], "Primary Crit", "--kind", "numeric", "--primary",
                      "--operator", ">=", "--target", "90", "--revision", kr["revision"], "--request-id", "c1")
        c1_id = c1["criterion"]["id"]
        c2 = self.cli("okr-criterion-add", kr["id"], "Secondary Crit", "--kind", "numeric", "--unit", "ms",
                      "--operator", "<=", "--target", "200", "--revision", c1["revision"], "--request-id", "c2")
        c2_id = c2["criterion"]["id"]

        # Rename criterion via CLI, HTTP, and MCP.
        ren_cli = self.cli("okr-criterion-rename", kr["id"], c2_id, "--title", "Latency p99",
                           "--short-label", "p99", "--revision", c2["revision"])
        self.assertEqual((ren_cli["criterion"]["title"], ren_cli["criterion"]["shortLabel"]), ("Latency p99", "p99"))

        ren_http = self.http("/api/plan/okr/criterion-rename", {
            "id": kr["id"], "criterionId": c2_id, "title": "Latency p99 HTTP", "shortLabel": "",
            "revision": ren_cli["revision"],
        })
        c2_http = next(c for c in ren_http["criteria"] if c["id"] == c2_id)
        self.assertEqual(c2_http["title"], "Latency p99 HTTP")
        self.assertIsNone(c2_http.get("shortLabel"))

        ren_mcp = self.mcp_call("okr_manage", {
            "action": "criterion_rename", "id": kr["id"], "criterion_id": c2_id,
            "title": "Latency p99 MCP", "short_label": "p99 MCP", "revision": ren_http["revision"],
        })
        c2_mcp = next(c for c in ren_mcp["criteria"] if c["id"] == c2_id)
        self.assertEqual((c2_mcp["title"], c2_mcp["shortLabel"]), ("Latency p99 MCP", "p99 MCP"))

        # Delete clean primary criterion via HTTP (clears unit/target on KR card).
        del_prev = self.http("/api/plan/okr/criterion-delete", {
            "id": kr["id"], "criterionId": c1_id, "revision": ren_mcp["revision"], "preview": True,
        })
        self.assertTrue(del_prev["primary"])
        del_http = self.http("/api/plan/okr/criterion-delete", {
            "id": kr["id"], "criterionId": c1_id, "revision": ren_mcp["revision"], "token": del_prev["token"],
        })
        self.assertIsNone(del_http["unit"])
        self.assertIsNone(del_http["target"])

        # Add a measurement on c2 -> delete must fail with 409; clean criterion delete via CLI/MCP works.
        note = self.cli("create", "note", "Latency Log", "--body", "2026-11-12 latency 150 ms")
        note_line = str(storage.read_record(self.root / note["path"])["body_start"])
        obs = self.cli("okr-criterion-measure", kr["id"], c2_id, "--value", "150", "--date", "2026-11-12",
                       "--source", note["path"], "--line", note_line, "--revision", del_http["revision"])
        self.http("/api/plan/okr/criterion-delete", {
            "id": kr["id"], "criterionId": c2_id, "revision": obs["revision"], "preview": True,
        }, status=409)

        c3 = self.cli("okr-criterion-add", kr["id"], "Temp Crit", "--kind", "boolean",
                      "--revision", obs["revision"], "--request-id", "c3")
        c3_id = c3["criterion"]["id"]
        c3_prev = self.cli("okr-criterion-delete", kr["id"], c3_id, "--revision", c3["revision"], "--preview")
        c3_del = self.cli("okr-criterion-delete", kr["id"], c3_id, "--revision", c3["revision"], "--token", c3_prev["token"])
        self.assertEqual(c3_del["deletedCriterionId"], c3_id)

        c4 = self.cli("okr-criterion-add", kr["id"], "Temp MCP", "--kind", "boolean",
                      "--revision", c3_del["revision"], "--request-id", "c4")
        c4_id = c4["criterion"]["id"]
        c4_prev = self.mcp_call("okr_manage", {
            "action": "criterion_delete", "id": kr["id"], "criterion_id": c4_id,
            "revision": c4["revision"], "preview": True,
        })
        c4_del = self.mcp_call("okr_manage", {
            "action": "criterion_delete", "id": kr["id"], "criterion_id": c4_id,
            "revision": c4["revision"], "token": c4_prev["token"],
        })
        self.assertEqual(c4_del["deletedCriterionId"], c4_id)

    def test_mcp_schema_contracts_and_strict_allowlists(self) -> None:
        tools = {t["name"]: t for t in tool_definitions()}
        pg = tools["plan_gantt"]["inputSchema"]["properties"]
        self.assertTrue({"activate", "rename", "delete"} <= set(pg["action"]["enum"]))
        self.assertTrue({"start", "end", "status", "period", "sync_filename", "archive", "preview", "token", "as_of"} <= pg.keys())
        self.assertEqual(tools["plan_read"]["inputSchema"]["properties"]["status"]["enum"], ["draft", "active", "closed"])

        om = tools["okr_manage"]["inputSchema"]["properties"]
        self.assertTrue({"delete", "move_kr", "criterion_rename", "criterion_delete"} <= set(om["action"]["enum"]))
        self.assertTrue({
            "sync_filename", "target_objective_id", "allow_direction_change", "index",
            "cascade_results", "reassign_to", "archive", "criterion_id", "title", "short_label", "preview", "token",
        } <= om.keys())

        self.http("/api/plan/activate", {"id": "x", "revision": "r", "requestId": "k", "extra": 1}, status=400)
        self.mcp_call("plan_gantt", {"action": "activate", "unknown_field": 1}, expect_error=True)


if __name__ == "__main__":
    unittest.main()
