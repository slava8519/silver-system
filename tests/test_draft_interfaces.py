from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from second_brain import mcp_server
from second_brain.core import draft_store, storage
from second_brain.interfaces.web import webserver
from second_brain.planning.api import Cycles, Planning
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
    from .mcp_server_fixture import EXPECTED_TOOLS
    from .vault_test_helpers import call_mcp
else:
    from cli_test_helpers import run_cli, run_cli_json
    from mcp_server_fixture import EXPECTED_TOOLS
    from vault_test_helpers import call_mcp


class DraftInterfacesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "vault")
        self.state_home = self.base / "state_home"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.planning = Planning(self.root)
        self.cycles = Cycles(self.root)

    def _closed_plan(self, title: str, *, with_missing_task_warning: bool = False) -> str:
        task = self.planning.create_task(f"Задача {title}", due="2026-11-20")
        plan = self.planning.create_plan(title)
        self.planning.add_task(plan["id"], task["id"])
        stamp = datetime(2026, 11, 16, 10, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return stamp.astimezone(tz)

        with patch("second_brain.planning.cycles.datetime", Clock):
            self.cycles.close(plan["id"], self.cycles.preview(plan["id"])["revision"])
        if with_missing_task_warning:
            (self.root / task["path"]).unlink()
        return str(plan["id"])

    def _http(
        self,
        server: webserver.VaultHTTPServer,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        cookie: str | None = None,
    ) -> tuple[int, dict[str, str], dict]:
        conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        try:
            headers: dict[str, str] = {}
            body = None
            if cookie is not None:
                headers["Cookie"] = cookie
            if payload is not None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json"
                headers["Origin"] = f"http://127.0.0.1:{server.server_port}"
                headers["X-Brain-Vault"] = server.vault_binding
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, json.loads(raw)
        finally:
            conn.close()

    def test_cli_draft_lifecycle_owner_refusal_and_interactive_gate(self) -> None:
        plan1 = self._closed_plan("CLI 1", with_missing_task_warning=True)
        plan2 = self._closed_plan("CLI 2")

        # 1. owner_review flow via CLI: create -> weekly-review --save --draft-id -> list/show/diff -> validate -> commit refused
        created = run_cli_json(self.root, "draft", "create", "--scenario", "weekly-review", "--intent", "CLI обзор")
        did = created["draftId"]
        self.assertEqual((created["generation"], created["status"], created["approvalMode"]), (0, "open", "owner_review"))

        staged = run_cli_json(self.root, "weekly-review", plan1, "--save", "--draft-id", did, "--generation", "0")
        self.assertTrue(staged["staged"])
        self.assertFalse(staged["saved"])
        self.assertEqual(staged["generation"], 1)

        listed = run_cli_json(self.root, "draft", "list", "--status", "open", "--kind", "weekly_review")
        self.assertEqual(listed["total"], 1)
        shown = run_cli_json(self.root, "draft", "show", did)
        self.assertEqual(shown["generation"], 1)
        self.assertEqual(len(shown["reviewItems"]), 1)
        item_id = shown["reviewItems"][0]["itemId"]

        diffed = run_cli_json(self.root, "draft", "diff", did, "--limit", "10", "--offset", "0", "--diff-limit", "16384")
        self.assertIn("reviewRevision", diffed)
        self.assertFalse(diffed["diff"]["suppressed"])

        val_ro = run_cli_json(self.root, "draft", "validate", did, "--read-only")
        self.assertTrue(val_ro["ok"])
        self.assertEqual(val_ro["status"], "open")

        val_rw = run_cli_json(self.root, "draft", "validate", did)
        self.assertTrue(val_rw["ok"])
        self.assertEqual(val_rw["status"], "validated")

        # AI/owner_review CLI --confirm commit MUST be refused with owner_review_required
        refused = run_cli(
            self.root, "draft", "commit", did,
            "--review-revision", val_rw["reviewRevision"], "--request-id", "cli-refused-1", "--confirm",
        )
        self.assertEqual(refused.returncode, 1)
        self.assertIn("owner_review_required", refused.stderr + refused.stdout)

        # resolve-item + discard + prune preview
        resolved = run_cli_json(self.root, "draft", "resolve-item", did, item_id, "--status", "dismissed")
        self.assertEqual(resolved["status"], "dismissed")
        re_diff = run_cli_json(self.root, "draft", "diff", did)
        old_stamp = (datetime.now(timezone.utc) - timedelta(days=15)).isoformat(timespec="seconds")
        with patch("second_brain.core.op_log_db.utc_now", return_value=old_stamp):
            discarded = run_cli_json(
                self.root, "draft", "discard", did, "--review-revision", re_diff["reviewRevision"], "--reason", "отменено",
            )
        self.assertTrue(discarded["discarded"])
        self.assertEqual(discarded["status"], "discarded")

        prune_prev = run_cli_json(self.root, "draft", "prune")
        self.assertIn(did, prune_prev["candidateDraftIds"])
        prune_done = run_cli_json(self.root, "draft", "prune", "--apply", prune_prev["previewRevision"])
        self.assertTrue(prune_done["applied"])
        self.assertEqual(prune_done["prunedCount"], 1)

        # 2. interactive mode refused without Settings/Drafts.md, permitted when allow_interactive: true
        no_inter = run_cli(self.root, "draft", "create", "--scenario", "weekly-review", "--approval-mode", "interactive")
        self.assertEqual(no_inter.returncode, 1)
        self.assertIn("owner_review_required", no_inter.stderr + no_inter.stdout)

        (self.root / "Settings/Drafts.md").write_text("---\ntype: settings\nallow_interactive: true\n---\n", encoding="utf-8")
        d_inter = run_cli_json(self.root, "draft", "create", "--scenario", "weekly-review", "--approval-mode", "interactive")
        self.assertEqual(d_inter["approvalMode"], "interactive")
        run_cli_json(self.root, "weekly-review", plan2, "--save", "--draft-id", d_inter["draftId"], "--generation", "0")
        val_i = run_cli_json(self.root, "draft", "validate", d_inter["draftId"])
        committed = run_cli_json(
            self.root, "draft", "commit", d_inter["draftId"],
            "--review-revision", val_i["reviewRevision"], "--request-id", "cli-inter-commit-1", "--confirm",
        )
        self.assertTrue(committed["committed"])
        self.assertTrue((self.root / committed["path"]).is_file())

    def test_mcp_vault_inspect_draft_manage_and_report_tools(self) -> None:
        plan_id = self._closed_plan("MCP План", with_missing_task_warning=True)
        (self.root / "Settings/Drafts.md").write_text("---\ntype: settings\nallow_interactive: true\n---\n", encoding="utf-8")

        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)
        tools_res = server.handle_message(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
        self.assertEqual([t["name"] for t in tools_res["result"]["tools"]], EXPECTED_TOOLS)

        # draft_manage(create) refuses interactive from MCP even when Settings/Drafts.md allows it
        bad_mode = server.call_tool("draft_manage", {"action": "create", "scenario": "weekly-review", "approval_mode": "interactive"})
        self.assertTrue(bad_mode["isError"])
        self.assertIn("owner_review_required", bad_mode["content"][0]["text"])

        created = call_mcp(server, "draft_manage", {"action": "create", "scenario": "weekly-review", "intent": "MCP обзор"})
        did = created["draftId"]
        self.assertEqual(created["approvalMode"], "owner_review")

        # report_read rejects draft_id / generation
        rr_err = server.call_tool("report_read", {"action": "weekly_review", "plan_id": plan_id, "draft_id": did, "generation": 0})
        self.assertTrue(rr_err["isError"])

        # report_manage stages generation 1
        staged = call_mcp(server, "report_manage", {"action": "weekly_review", "plan_id": plan_id, "draft_id": did, "generation": 0})
        self.assertTrue(staged["staged"])
        self.assertEqual(staged["generation"], 1)

        # vault_inspect read-only actions: draft_list, draft_diff, draft_validate (persist=False; persist=True rejected)
        v_list = call_mcp(server, "vault_inspect", {"action": "draft_list", "status": "open"})
        self.assertEqual(v_list["total"], 1)
        v_diff = call_mcp(server, "vault_inspect", {"action": "draft_diff", "draft_id": did})
        self.assertEqual(v_diff["draftId"], did)
        v_val = call_mcp(server, "vault_inspect", {"action": "draft_validate", "draft_id": did})
        self.assertTrue(v_val["ok"])
        self.assertFalse(v_val["persisted"])
        self.assertEqual(v_val["status"], "open")
        self.assertTrue(server.call_tool("vault_inspect", {"action": "draft_validate", "draft_id": did, "persist": True})["isError"])

        # draft_manage validate (persist=True), resolve_item, commit refused (owner_review_required), discard, prune
        m_val = call_mcp(server, "draft_manage", {"action": "validate", "draft_id": did, "persist": True})
        self.assertEqual(m_val["status"], "validated")

        m_show = call_mcp(server, "draft_manage", {"action": "show", "draft_id": did})
        item_id = m_show["reviewItems"][0]["itemId"]
        m_res = call_mcp(server, "draft_manage", {"action": "resolve_item", "draft_id": did, "item_id": item_id, "status": "resolved"})
        self.assertTrue(m_res["resolved"])

        commit_err = server.call_tool("draft_manage", {
            "action": "commit", "draft_id": did, "review_revision": m_val["reviewRevision"],
            "request_id": "mcp-commit-1", "confirm": True,
        })
        self.assertTrue(commit_err["isError"])
        self.assertIn("owner_review_required", commit_err["content"][0]["text"])

        with patch("second_brain.interfaces.mcp.mcp_server.gateway_binding", return_value=Mock(restricted=False)):
            gw = mcp_server.SecondBrainMCPServer(self.root, lang="en")
            self.addCleanup(gw.close)
            gw_err = gw.call_tool("draft_manage", {
                "action": "commit", "draft_id": did, "review_revision": m_val["reviewRevision"],
                "request_id": "mcp-commit-2", "confirm": True,
            })
            self.assertTrue(gw_err["isError"])
            self.assertEqual(gw_err["_meta"]["second-brain/error"], "refused")
            self.assertIn("owner_review_required", gw_err["content"][0]["text"])

        m_disc = call_mcp(server, "draft_manage", {
            "action": "discard", "draft_id": did, "review_revision": m_val["reviewRevision"], "reason": "mcp discard",
        })
        self.assertEqual(m_disc["status"], "discarded")
        m_prune = call_mcp(server, "draft_manage", {"action": "prune", "older_than_days": 14})
        self.assertFalse(m_prune["applied"])

    def test_web_api_owner_session_no_store_revision_conflict_commit_discard_and_attention(self) -> None:
        plan1 = self._closed_plan("Web 1")
        plan2 = self._closed_plan("Web 2")
        d1 = vault_api.create_draft(self.root, scenario="weekly-review", intent="Web коммит")
        d2 = vault_api.create_draft(self.root, scenario="weekly-review", intent="Web отказ")
        vault_api.stage_weekly_review_draft(self.root, plan1, draft_id=d1["draftId"], generation=0)
        vault_api.stage_weekly_review_draft(self.root, plan2, draft_id=d2["draftId"], generation=0)

        httpd, _ = webserver.start_background(self.root, port=0, language="en")
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        cookie = httpd.owner.cookie

        # Unauthenticated GET /api/drafts* (even without personal=1) and POST -> 403 + Cache-Control: no-store
        for method, path, body in (
            ("GET", "/api/drafts", None),
            ("GET", f"/api/drafts/diff?draftId={d1['draftId']}", None),
            ("POST", "/api/drafts/validate", {"draftId": d1["draftId"], "persist": True}),
            ("POST", "/api/drafts/commit", {"draftId": d1["draftId"], "reviewRevision": "x", "requestId": "r1"}),
            ("POST", "/api/drafts/discard", {"draftId": d2["draftId"], "reviewRevision": "x"}),
        ):
            st, hdrs, _ = self._http(httpd, method, path, body, cookie=None)
            self.assertEqual(st, 403, f"{method} {path}")
            self.assertEqual(hdrs.get("cache-control"), "no-store")

        # Overview attention reports pendingDrafts
        st_att, _, att = self._http(httpd, "GET", "/api/overview/attention", cookie=cookie)
        self.assertEqual(st_att, 200)
        self.assertEqual(att["pendingDrafts"]["count"], 2)
        self.assertEqual(att["pendingDrafts"]["conflicts"], 0)
        self.assertIsNone(att["pendingDrafts"]["draftReadError"])

        # Authorized list, diff, validate, stale/mismatched reviewRevision -> 409
        st_list, hdrs_list, listed = self._http(httpd, "GET", "/api/drafts?lang=en", cookie=cookie)
        self.assertEqual(st_list, 200)
        self.assertEqual(hdrs_list.get("cache-control"), "no-store")
        self.assertEqual(listed["total"], 2)

        st_diff, hdrs_diff, diff1 = self._http(httpd, "GET", f"/api/drafts/diff?draftId={d1['draftId']}", cookie=cookie)
        self.assertEqual(st_diff, 200)
        self.assertEqual(hdrs_diff.get("cache-control"), "no-store")

        st_val, _, val1 = self._http(httpd, "POST", "/api/drafts/validate", {"draftId": d1["draftId"], "persist": True}, cookie=cookie)
        self.assertEqual(st_val, 200)
        self.assertEqual(val1["status"], "validated")

        # Wrong / foreign-session reviewRevision returns 409
        foreign_rev = vault_api.diff_draft(self.root, d1["draftId"], personal=True, session_scope="wrong-session")["reviewRevision"]
        st_409, hdrs_409, err_409 = self._http(
            httpd, "POST", "/api/drafts/commit?lang=en",
            {"draftId": d1["draftId"], "reviewRevision": foreign_rev, "requestId": "web-bad-rev"},
            cookie=cookie,
        )
        self.assertEqual(st_409, 409)
        self.assertEqual(hdrs_409.get("cache-control"), "no-store")
        self.assertIn("reviewRevision", err_409["error"])

        # Valid session-bound reviewRevision -> 200 commit + replay
        st_ok, hdrs_ok, committed = self._http(
            httpd, "POST", "/api/drafts/commit",
            {"draftId": d1["draftId"], "reviewRevision": diff1["reviewRevision"], "requestId": "web-ok-1"},
            cookie=cookie,
        )
        self.assertEqual(st_ok, 200)
        self.assertEqual(hdrs_ok.get("cache-control"), "no-store")
        self.assertTrue(committed["committed"])
        self.assertTrue((self.root / committed["path"]).is_file())

        st_rep, _, replayed = self._http(
            httpd, "POST", "/api/drafts/commit",
            {"draftId": d1["draftId"], "reviewRevision": diff1["reviewRevision"], "requestId": "web-ok-1"},
            cookie=cookie,
        )
        self.assertEqual(st_rep, 200)
        self.assertTrue(replayed["replayed"])

        # Discard d2 via Web API
        _, _, diff2 = self._http(httpd, "GET", f"/api/drafts/diff?draftId={d2['draftId']}", cookie=cookie)
        st_disc, hdrs_disc, disc2 = self._http(
            httpd, "POST", "/api/drafts/discard",
            {"draftId": d2["draftId"], "reviewRevision": diff2["reviewRevision"], "reason": "не актуально"},
            cookie=cookie,
        )
        self.assertEqual(st_disc, 200)
        self.assertEqual(hdrs_disc.get("cache-control"), "no-store")
        self.assertEqual(disc2["status"], "discarded")
        self.assertEqual(draft_store.get_draft(self.root, d2["draftId"])["status"], "discarded")


if __name__ == "__main__":
    unittest.main()
