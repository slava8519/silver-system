from __future__ import annotations

from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from second_brain import mcp_server
from second_brain.core import op_log, storage
from second_brain.inbox.api import Inbox
from second_brain.interfaces.web import webserver
from second_brain.people.api import Teams
from second_brain.planning import api as planning
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
    from .vault_test_helpers import call_mcp
else:
    from cli_test_helpers import run_cli, run_cli_json
    from vault_test_helpers import call_mcp


class OpsInterfacesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = storage.initialize(self.base / "vault")
        self.state_home = self.base / "op_state"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

        self.dir_it = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        self.dir_personal = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]

    def _http(
        self,
        server: webserver.VaultHTTPServer,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        cookie: str | None = None,
        origin: bool = True,
        binding: bool = True,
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
                if origin:
                    headers["Origin"] = f"http://127.0.0.1:{server.server_port}"
                if binding:
                    headers["X-Brain-Vault"] = server.vault_binding
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, json.loads(raw)
        finally:
            conn.close()

    def test_privacy_cli_mcp_gateway_and_web_security_parity(self) -> None:
        # Setup private person link via Teams API (never reading People/*.md or Settings/Owner.md directly)
        teams = Teams(self.root)
        owner = teams.create_person("Александра Орлова", request_id="priv-owner")
        team = teams.create("Семья", request_id="priv-team")
        teams.set_context(revision=teams.context()["revision"], owner=owner["id"], team=team["id"])

        secret_quote = "Секретная личная причина закрытия XYZ."
        inbox_file = self.root / "Inbox/Личное.txt"
        inbox_file.write_text(secret_quote + "\n", encoding="utf-8")
        inbox_svc = Inbox(self.root)
        rev_in = inbox_svc.preview("Inbox/Личное.txt")["revision"]
        inbox_svc.process({
            "path": "Inbox/Личное.txt",
            "revision": rev_in,
            "person": {"id": owner["id"]},
            "facts": [{"kind": "observation", "direction": self.dir_personal, "visibility": "personal", "line": 1, "text": secret_quote}],
        })

        plan_svc = planning.Planning(self.root)
        priv_task = plan_svc.create_task("Личное дело", direction=self.dir_personal)
        priv_task_path = self.root / priv_task["path"]
        priv_task_path.write_text(
            priv_task_path.read_text(encoding="utf-8") + f"\nСвязано с [[{owner['path'].removesuffix('.md')}]]\n",
            encoding="utf-8",
        )
        prev = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=priv_task["id"],
            resolution="measured", date="2026-12-10", reason="Личное решение", dry_run=True,
        )
        closed = vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=priv_task["id"],
            resolution="measured", date="2026-12-10", reason="Личное решение",
            dry_run=False, preview_revision=prev["cascadeRevision"], request_id="priv-close-1", interface="web",
        )
        priv_op_id = closed["operation"]["opId"]
        self.assertTrue(vault_api.ops_show(self.root, priv_op_id, personal=False)["operation"]["private"])

        # CLI ops list / show strictly personal=False, no --personal flag, no --force on undo
        self.assertNotEqual(run_cli(self.root, "ops", "list", "--personal").returncode, 0)
        self.assertNotEqual(run_cli(self.root, "ops", "show", priv_op_id, "--personal").returncode, 0)
        self.assertNotEqual(run_cli(self.root, "ops", "undo", priv_op_id, "--force").returncode, 0)

        cli_list = run_cli_json(self.root, "ops", "list")
        self.assertNotIn(secret_quote, json.dumps(cli_list, ensure_ascii=False))
        self.assertNotIn("Александра Орлова", json.dumps(cli_list, ensure_ascii=False))
        cli_show = run_cli_json(self.root, "ops", "show", priv_op_id, "--diff")
        self.assertTrue(cli_show["diff"]["suppressed"])
        self.assertTrue(cli_show["ownerReviewRequired"])
        self.assertFalse(cli_show["canUndo"])
        self.assertNotIn(secret_quote, json.dumps(cli_show, ensure_ascii=False))

        # Direct MCP: vault_inspect(ops_list/ops_show) personal=False; ops_undo available; Gateway binding hides ops_undo!
        direct_mcp = mcp_server.SecondBrainMCPServer(self.root)
        self.addCleanup(direct_mcp.close)
        mcp_ops_list = call_mcp(direct_mcp, "vault_inspect", {"action": "ops_list"})
        self.assertEqual(mcp_ops_list["total"], 1)
        self.assertNotIn(secret_quote, json.dumps(mcp_ops_list, ensure_ascii=False))
        mcp_ops_show = call_mcp(direct_mcp, "vault_inspect", {"action": "ops_show", "op_id": priv_op_id, "diff": True})
        self.assertTrue(mcp_ops_show["diff"]["suppressed"])
        mcp_undo_prev = call_mcp(direct_mcp, "ops_undo", {"action": "undo", "op_id": priv_op_id})
        self.assertFalse(mcp_undo_prev["canUndo"])
        self.assertEqual(mcp_undo_prev["conflicts"][0]["code"], "owner_review_required")

        with patch("second_brain.interfaces.mcp.mcp_server.gateway_binding", return_value=Mock(restricted=False)):
            gw_mcp = mcp_server.SecondBrainMCPServer(self.root)
            self.addCleanup(gw_mcp.close)
            gw_tools = [t["name"] for t in gw_mcp.handle_message(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))["result"]["tools"]]
            self.assertNotIn("ops_undo", gw_tools)
            self.assertTrue(gw_mcp.call_tool("ops_undo", {"action": "undo", "op_id": priv_op_id})["isError"])

        # Web server security: /api/ops* requires OwnerSession even WITHOUT personal=1, Cache-Control: no-store, 202/503/409, RU/EN!
        httpd, _ = webserver.start_background(self.root, port=0, language="en")
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        st_unauth, h_unauth, _ = self._http(httpd, "GET", "/api/ops")
        self.assertEqual(st_unauth, 403)
        self.assertEqual(h_unauth.get("cache-control"), "no-store")
        st_unauth_show, _, _ = self._http(httpd, "GET", f"/api/ops/show?opId={priv_op_id}")
        self.assertEqual(st_unauth_show, 403)

        cookie = httpd.owner.cookie
        st_en, h_en, en_list = self._http(httpd, "GET", "/api/ops?lang=en&personal=1", cookie=cookie)
        self.assertEqual(st_en, 200)
        self.assertEqual(h_en.get("cache-control"), "no-store")
        self.assertEqual(en_list["total"], 1)

        # Authorized owner CAN view and undo private op via Web
        st_show, _, show_body = self._http(httpd, "GET", f"/api/ops/show?opId={priv_op_id}&diff=1&personal=1", cookie=cookie)
        self.assertEqual(st_show, 200)
        self.assertFalse(show_body["diff"]["suppressed"])
        self.assertTrue(show_body["canUndo"])

        # POST /api/plan/close-cascade dryRun returns cascadeRevision; POST /api/ops/undo returns 202 on applied_pending_history and 503 on storage unavailable
        pub_task = plan_svc.create_task("Публичная задача", direction=self.dir_it)
        st_p, _, cascade_prev = self._http(
            httpd, "POST", "/api/plan/close-cascade",
            {"targetKind": "task", "id": pub_task["id"], "resolution": "measured", "date": "2026-12-10", "reason": "done", "dryRun": True},
            cookie=cookie,
        )
        self.assertEqual(st_p, 200)
        self.assertTrue(cascade_prev["cascadeRevision"])
        st_apply, _, cascade_apply = self._http(
            httpd, "POST", "/api/plan/close-cascade",
            {
                "targetKind": "task", "id": pub_task["id"], "resolution": "measured", "date": "2026-12-10",
                "reason": "done", "dryRun": False, "cascadeRevision": cascade_prev["cascadeRevision"], "requestId": "web-cc-1",
            },
            cookie=cookie,
        )
        self.assertEqual(st_apply, 200)
        pub_op_id = cascade_apply["operation"]["opId"]

        st_uprev, _, web_u_prev = self._http(httpd, "POST", "/api/ops/undo", {"opId": pub_op_id}, cookie=cookie)
        self.assertEqual(st_uprev, 200)
        with patch("second_brain.core.op_log.commit_operation", side_effect=sqlite3.OperationalError("busy")):
            st_202, h_202, body_202 = self._http(
                httpd, "POST", "/api/ops/undo",
                {"opId": pub_op_id, "applyRevision": web_u_prev["previewRevision"], "requestId": "web-undo-202"},
                cookie=cookie,
            )
        self.assertEqual(st_202, 202)
        self.assertEqual(h_202.get("cache-control"), "no-store")
        self.assertTrue(body_202["appliedPendingHistory"])

        # Reconcile pending receipt, then verify 503 on OpLogStorageUnavailableError
        st_rec, _, rec_body = self._http(httpd, "POST", "/api/ops/recover", {"apply": True}, cookie=cookie)
        self.assertEqual(st_rec, 200)
        self.assertEqual(rec_body["actionsTaken"][0]["action"], "finalized_committed")

        with patch("second_brain.core.op_log.list_operations", side_effect=op_log.OpLogCorruptError("corrupt")):
            st_503, h_503, _ = self._http(httpd, "GET", "/api/ops", cookie=cookie)
        self.assertEqual(st_503, 503)
        self.assertEqual(h_503.get("cache-control"), "no-store")

    def test_http_close_cascade_with_binding_mismatch_returns_409_json(self) -> None:
        plan_svc = planning.Planning(self.root)
        task1 = plan_svc.create_task("До восстановления", direction=self.dir_it)
        vault_api.close_with_cascade(
            self.root, target_kind="task", target_id=task1["id"],
            resolution="measured", date="2026-12-10", reason="done", request_id="before-restore",
        )
        # Simulate backup restore into same path (new directory inode -> bindingMismatch)
        copy = self.base / "vault_copy"
        shutil.copytree(self.root, copy)
        shutil.rmtree(self.root)
        copy.rename(self.root)

        task2 = plan_svc.create_task("После восстановления", direction=self.dir_it)
        httpd, _ = webserver.start_background(self.root, port=0)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        st, hdrs, body = self._http(
            httpd, "POST", "/api/plan/close-cascade",
            {
                "targetKind": "task", "id": task2["id"], "resolution": "measured",
                "date": "2026-12-11", "reason": "after restore", "dryRun": False,
            },
            cookie=httpd.owner.cookie,
        )
        self.assertEqual(st, 409)
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertTrue(body.get("error"))


if __name__ == "__main__":
    unittest.main()
