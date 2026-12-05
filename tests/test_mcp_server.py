from contextlib import closing, redirect_stderr
import http.client
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

from second_brain import batch, capture, mcp_server, people, planning, storage


EXPECTED_TOOLS = [
    "vault_overview",
    "vault_search",
    "read_lines",
    "record_get",
    "record_write",
    "record_lifecycle",
    "inbox_manage",
    "people_manage",
    "project_updates",
    "plan_gantt",
    "task_manage",
    "okr_manage",
    "report_manage",
    "vault_check",
    "inbox_read",
    "people_read",
    "plan_read",
    "okr_read",
    "report_read",
    "vault_inspect",
    "open_web",
]


def _rpc(proc, msg_id, method, params=None):
    payload = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        payload["params"] = params
    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, f"EOF waiting for response to {method}"
    return json.loads(line)


def _notify(proc, method, params=None):
    payload = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        payload["params"] = params
    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
    proc.stdin.flush()


class MCPServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve() / "Vault"
        storage.initialize(self.root, language="en")

    def tearDown(self):
        self._tmp.cleanup()

    def test_stdio_subprocess_roundtrip_and_shutdown(self):
        # Populate one direction, note, unmanaged file, plan, and task so live stdio tools return rich data.
        dir_path = storage.create(self.root, "direction", "Product Platform", "Core platform work.")
        direction = storage.read_record(dir_path)
        storage.create(
            self.root,
            "note",
            "Release Notes",
            "Platform telemetry shipped in October.",
            direction=direction["id"],
        )
        (self.root / "Notes" / "Scratchpad.md").write_text("# Scratchpad\nUnindexed freeform note.\n", encoding="utf-8")
        plan = planning.Planning(self.root).create_plan("Q4 Plan", request_id="plan-req-1")
        task = planning.Planning(self.root).create_task("Ship MCP", direction=direction["id"], due="2026-12-20")
        planning.Planning(self.root).add_task(plan["id"], task["id"])

        proc = subprocess.Popen(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), "mcp", "--lang", "en"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        web_origin = None
        try:
            init_res = _rpc(
                proc,
                1,
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0"},
                },
            )
            self.assertEqual(init_res["id"], 1)
            self.assertEqual(init_res["result"]["protocolVersion"], "2025-03-26")
            self.assertEqual(init_res["result"]["serverInfo"]["name"], "second-brain")
            self.assertEqual(
                init_res["result"]["capabilities"],
                {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
            )
            self.assertIn("open_web", init_res["result"]["instructions"])

            # Notification must NOT produce a response line.
            _notify(proc, "notifications/initialized")

            ping_res = _rpc(proc, 2, "ping")
            self.assertEqual(ping_res["result"], {})

            tools_res = _rpc(proc, 3, "tools/list")
            tools = tools_res["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], EXPECTED_TOOLS)
            for tool in tools:
                self.assertTrue(tool["description"])
                self.assertEqual(tool["inputSchema"]["type"], "object")

            # Parse error and unknown method must return JSON-RPC errors without crashing.
            proc.stdin.write("{broken json\n")
            proc.stdin.flush()
            bad_json = json.loads(proc.stdout.readline())
            self.assertEqual(bad_json["error"]["code"], -32700)

            unknown_method = _rpc(proc, 4, "unknown/method")
            self.assertEqual(unknown_method["error"]["code"], -32601)

            # Search across managed and unmanaged notes, then read exact lines.
            search_res = _rpc(
                proc,
                5,
                "tools/call",
                {"name": "vault_search", "arguments": {"query": "Unindexed", "scopes": ["unmanaged"]}},
            )
            self.assertFalse(search_res["result"]["isError"])
            hits = search_res["result"]["structuredContent"]["items"]
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["path"], "Notes/Scratchpad.md")

            read_res = _rpc(
                proc,
                6,
                "tools/call",
                {"name": "read_lines", "arguments": {"path": "Notes/Scratchpad.md", "start": 1, "end": 2}},
            )
            self.assertFalse(read_res["result"]["isError"])
            self.assertIn("Unindexed freeform note.", read_res["result"]["structuredContent"]["text"])

            # Error inside tool call must return isError=True and keep server alive.
            err_res = _rpc(
                proc,
                7,
                "tools/call",
                {"name": "record_get", "arguments": {"id": "non-existent-id"}},
            )
            self.assertTrue(err_res["result"]["isError"])
            self.assertTrue(err_res["result"]["content"][0]["text"])

            # Start background Web UI via open_web and verify HTTP 200 + presentation URL.
            web_res = _rpc(
                proc,
                8,
                "tools/call",
                {"name": "open_web", "arguments": {"view": "plan", "id": plan["id"], "present": True}},
            )
            self.assertFalse(web_res["result"]["isError"])
            web_info = web_res["result"]["structuredContent"]
            self.assertTrue(web_info["running"])
            web_origin = web_info["origin"]
            self.assertEqual(web_info["url"], f"{web_origin}/#plan/{plan['id']}?present=1")

            with closing(urllib.request.urlopen(web_info["url"], timeout=5)) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                html = resp.read().decode("utf-8")
                self.assertIn("workspace.js", html)

            # Verify static asset Cache-Control + ETag + 304 Not Modified, and API no-store.
            conn = http.client.HTTPConnection("127.0.0.1", web_info["port"], timeout=5)
            try:
                conn.request("GET", "/app.css")
                css = conn.getresponse()
                css_body = css.read()
                self.assertEqual(css.status, 200)
                self.assertEqual(css.getheader("Cache-Control"), "private, max-age=300")
                etag = css.getheader("ETag")
                self.assertTrue(etag)
                self.assertIn(b"body", css_body)

                conn.request("GET", "/app.css", headers={"If-None-Match": etag})
                css_304 = conn.getresponse()
                self.assertEqual(css_304.read(), b"")
                self.assertEqual(css_304.status, 304)
                self.assertEqual(css_304.getheader("Cache-Control"), "private, max-age=300")
                self.assertEqual(css_304.getheader("ETag"), etag)

                conn.request("GET", "/api/workspace")
                api = conn.getresponse()
                api.read()
                self.assertEqual(api.status, 200)
                self.assertEqual(api.getheader("Cache-Control"), "no-store")
            finally:
                conn.close()

            # Close stdin to trigger graceful shutdown of both MCP server and background Web UI.
            proc.stdin.close()
            rc = proc.wait(timeout=10)
            self.assertEqual(rc, 0)
            self.assertEqual(proc.stderr.read(), "")

            with self.assertRaises((urllib.error.URLError, ConnectionError, OSError)):
                urllib.request.urlopen(f"{web_origin}/api/workspace", timeout=2)
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()

    def test_all_15_tools_end_to_end(self):
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)

        def call(name, arguments=None, *, expect_error=False):
            res = server.call_tool(name, arguments or {})
            self.assertEqual(res["isError"], expect_error, res)
            if not expect_error:
                self.assertIn("structuredContent", res)
                self.assertEqual(json.loads(res["content"][0]["text"]), res["structuredContent"])
                return res["structuredContent"]
            return res["content"][0]["text"]

        # 1. record_write + record_get (direction, project, note + idempotency + optimistic revision)
        direction = call(
            "record_write",
            {
                "action": "create",
                "type": "direction",
                "title": "Perfumery",
                "body": "Ingredient sourcing and formula trials.",
                "request_id": "dir-req-1",
            },
        )
        direction_dup = call(
            "record_write",
            {
                "action": "create",
                "type": "direction",
                "title": "Perfumery",
                "body": "Ingredient sourcing and formula trials.",
                "request_id": "dir-req-1",
            },
        )
        self.assertEqual(direction["id"], direction_dup["id"])

        project = call(
            "record_write",
            {
                "action": "create",
                "type": "project",
                "title": "Amber Accord",
                "direction": direction["id"],
                "status": "in progress",
                "body": "Formulating base resin blend.\n",
                "request_id": "proj-req-1",
            },
        )
        note = call(
            "record_write",
            {
                "action": "create",
                "type": "note",
                "title": "Lab Log",
                "direction": direction["id"],
                "body": "2026-12-01 Labdanum tincture filtered at 15% concentration.\nSee [Amber Accord](../Projects/Amber%20Accord.md).\n",
                "request_id": "note-req-1",
            },
        )
        note_edited = call(
            "record_write",
            {
                "action": "edit",
                "id": note["id"],
                "revision": note["revision"],
                "next_step": "Evaluate after 7 days",
            },
        )
        self.assertNotEqual(note_edited["revision"], note["revision"])
        stale_err = call(
            "record_write",
            {"action": "edit", "id": note["id"], "revision": note["revision"], "status": "stale"},
            expect_error=True,
        )
        self.assertTrue(stale_err)

        got_brief = call("record_get", {"id": project["id"], "brief": True})
        self.assertEqual(got_brief["id"], project["id"])
        got_full = call("record_get", {"id": note["id"]})
        self.assertIn("Labdanum tincture", got_full["body"])
        listed = call("record_get", {"type": "note", "direction": direction["id"], "match": "Lab"})
        self.assertEqual(listed["total"], 1)

        # 2. vault_overview (brief, states, folders)
        ov_brief = call("vault_overview", {"mode": "brief"})
        self.assertEqual(ov_brief["counts"]["project"], 1)
        ov_states = call("vault_overview", {"mode": "states", "direction": direction["id"]})
        self.assertEqual(ov_states["total"], 1)
        ov_folders = call("vault_overview", {"mode": "folders", "limit": 20})
        self.assertGreater(ov_folders["total"], 0)

        # Find exact line number via vault_search (like an MCP client does).
        note_hit = call("vault_search", {"query": "Labdanum tincture filtered", "scopes": ["note"]})["items"][0]
        note_line = note_hit["start"]
        note_quote = note_hit["text"]

        # 3. project_updates (write brief + event, read, archive_history preview)
        pu_brief = call(
            "project_updates",
            {
                "action": "write",
                "id": project["id"],
                "revision": project["revision"],
                "field": "brief",
                "text": "Labdanum tincture filtered at 15%.",
                "sources": [{"path": note["path"], "line": note_line, "quote": note_quote}],
            },
        )
        self.assertEqual(pu_brief["brief"]["text"], "Labdanum tincture filtered at 15%.")
        pu_event = call(
            "project_updates",
            {
                "action": "write",
                "id": project["id"],
                "revision": pu_brief["revision"],
                "field": "event",
                "date": "2026-12-01",
                "text": "Filtered batch",
                "sources": [{"path": note["path"], "line": note_line, "quote": note_quote}],
            },
        )
        self.assertEqual(pu_event["total"], 1)
        pu_read = call("project_updates", {"action": "read", "id": project["id"]})
        self.assertEqual(pu_read["total"], 1)
        pu_arch = call("project_updates", {"action": "archive_history", "id": project["id"]})
        self.assertIn("archives", pu_arch)

        # 4. inbox_manage (capture_text, list, new, read, rules, triage + resolve, archive)
        cap = call("inbox_manage", {"action": "capture_text", "title": "Meeting Sync", "text": "2026-12-02 Agreed on bottle cap vendor.\n"})
        self.assertTrue(cap["path"].startswith("Inbox/"))
        inbox_list = call("inbox_manage", {"action": "list"})
        self.assertEqual(inbox_list["total"], 1)
        inbox_new = call("inbox_manage", {"action": "new"})
        self.assertEqual(inbox_new["total"], 1)
        inbox_read = call("inbox_manage", {"action": "read", "path": cap["path"], "start": 1, "limit": 10})
        self.assertEqual(inbox_read["lines"][0]["n"], 1)
        ov_arrivals = call("vault_overview", {"mode": "arrivals"})
        self.assertGreaterEqual(ov_arrivals["total"], 1)
        rules_res = call("inbox_manage", {"action": "rules"})
        self.assertIn("items", rules_res)

        # Create a triage question via Batch.apply and resolve it via MCP inbox_manage.
        batch.Batch(self.root).apply(
            {
                "path": cap["path"],
                "revision": inbox_read["revision"],
                "actions": [{"kind": "triage", "line": 1, "quote": "2026-12-02 Agreed on bottle cap vendor.", "reason": "Which direction?"}],
            }
        )
        triage_res = call("inbox_manage", {"action": "triage"})
        self.assertEqual(triage_res["total"], 1)
        q_id = triage_res["items"][0]["id"]
        resolved = call("inbox_manage", {"action": "resolve", "id": q_id, "clarification": "Perfumery"})
        self.assertEqual(resolved["status"], "ready")
        arch_inbox = call("inbox_manage", {"action": "archive", "apply": False})
        self.assertEqual(arch_inbox["archived"], 0)

        # 5. people_manage (create person + team, list, show, teams, team_show, team_member, owner_context)
        p1 = call("people_manage", {"action": "create", "name": "Alice Perfumer", "request_id": "p1"})
        p2 = call("people_manage", {"action": "create", "name": "Alice Duplicate", "request_id": "p2"})
        team = call("people_manage", {"action": "create", "kind": "team", "name": "Scent Team", "request_id": "t1"})
        plist = call("people_manage", {"action": "list", "match": "Alice"})
        self.assertEqual(plist["total"], 2)
        pshow1 = call("people_manage", {"action": "show", "id": p1["id"]})
        pshow2 = call("people_manage", {"action": "show", "id": p2["id"]})
        t_member = call(
            "people_manage",
            {"action": "team_member", "id": team["id"], "person": p1["id"], "present": True, "revision": team["revision"]},
        )
        self.assertEqual(t_member["total"], 1)
        teams_list = call("people_manage", {"action": "teams", "person": p1["id"]})
        self.assertEqual(teams_list["total"], 1)
        t_show = call("people_manage", {"action": "team_show", "id": team["id"]})
        self.assertEqual(t_show["members"][0]["id"], p1["id"])
        ctx = call("people_manage", {"action": "owner_context"})
        ctx_set = call(
            "people_manage",
            {"action": "owner_context", "owner": p1["id"], "team": team["id"], "revision": ctx["revision"]},
        )
        self.assertEqual(ctx_set["owner"]["id"], p1["id"])

        # 6. record_lifecycle (find_references, dry_run, rename, merge_people, archive, delete)
        refs = call("record_lifecycle", {"action": "find_references", "id": project["id"]})
        self.assertGreaterEqual(refs["total"], 1)
        ren_dry = call(
            "record_lifecycle",
            {"action": "rename", "id": note_edited["id"], "revision": note_edited["revision"], "new_title": "Lab Journal", "dry_run": True},
        )
        self.assertTrue(ren_dry["dryRun"])
        ren_ok = call(
            "record_lifecycle",
            {"action": "rename", "id": note_edited["id"], "revision": note_edited["revision"], "new_title": "Lab Journal"},
        )
        self.assertEqual(ren_ok["title"], "Lab Journal")
        merged = call(
            "record_lifecycle",
            {
                "action": "merge_people",
                "keep_id": p1["id"],
                "merge_id": p2["id"],
                "keep_revision": pshow1["revision"],
                "merge_revision": pshow2["revision"],
            },
        )
        self.assertEqual(merged["keepId"], p1["id"])
        # Archive an unreferenced standalone note.
        temp_note = call("record_write", {"action": "create", "type": "note", "title": "Temp Note", "body": "Discardable."})
        arch_note = call(
            "record_lifecycle",
            {"action": "archive", "id": temp_note["id"], "revision": temp_note["revision"]},
        )
        self.assertTrue(arch_note["to"].startswith("Archive/"))

        # 7. plan_gantt + task_manage + okr_manage
        plan = call("plan_gantt", {"action": "create", "title": "December Sprint", "request_id": "plan-dec"})
        t1 = call(
            "task_manage",
            {"action": "create", "title": "Blend sample", "project": project["id"], "due": "2026-12-10", "request_id": "t1"},
        )
        t2 = call(
            "task_manage",
            {"action": "create", "title": "Stability check", "kind": "milestone", "project": project["id"], "due": "2026-12-20", "request_id": "t2"},
        )
        call("task_manage", {"action": "add_to_plan", "plan_id": plan["id"], "task_id": t1["id"]})
        call("task_manage", {"action": "add_to_plan", "plan_id": plan["id"], "task_id": t2["id"]})
        t_list = call("task_manage", {"action": "list", "project": project["id"]})
        self.assertEqual(t_list["total"], 2)
        t1_show = call("task_manage", {"action": "show", "id": t1["id"]})
        self.assertEqual(t1_show["id"], t1["id"])

        # Schedule preview + apply forecast, dependency link + scenario preview, readiness, gantt_edit
        prev_fc = call(
            "task_manage",
            {
                "action": "schedule",
                "id": t1["id"],
                "field": "forecast",
                "value": "2026-12-12",
                "reason": "Extra maceration",
                "sources": [{"path": ren_ok["to"], "line": note_line, "quote": note_quote}],
            },
        )
        app_fc = call(
            "task_manage",
            {
                "action": "schedule",
                "id": t1["id"],
                "field": "forecast",
                "value": "2026-12-12",
                "revision": prev_fc["revision"],
                "reason": "Extra maceration",
                "sources": [{"path": ren_ok["to"], "line": note_line, "quote": note_quote}],
            },
        )
        self.assertEqual(app_fc["forecast"], "2026-12-12")
        sched_hist = call("task_manage", {"action": "schedule", "id": t1["id"], "history": True})
        self.assertGreaterEqual(sched_hist["total"], 1)

        dep_add = call("task_manage", {"action": "dependency", "id": t2["id"], "predecessor": t1["id"]})
        self.assertEqual(dep_add["predecessors"][0]["id"], t1["id"])
        scen = call("task_manage", {"action": "scenario", "id": t1["id"], "forecast": "2026-12-15"})
        self.assertIn("rows", scen)

        t1_after_fc = call("task_manage", {"action": "show", "id": t1["id"]})
        r_set = call(
            "task_manage",
            {
                "action": "readiness",
                "id": t1["id"],
                "value": 15,
                "date": "2026-12-01",
                "kind": "fact",
                "revision": t1_after_fc["revision"],
                "source": {"path": ren_ok["to"], "line": note_line, "quote": note_quote},
            },
        )
        self.assertEqual(r_set["readiness"]["value"], "15")
        r_read = call("task_manage", {"action": "readiness", "id": t1["id"]})
        self.assertEqual(r_read["readiness"]["value"], "15")
        plan_r = call("task_manage", {"action": "readiness", "plan_id": plan["id"]})
        self.assertEqual(plan_r["planTotal"], 2)

        t1_after_r = call("task_manage", {"action": "show", "id": t1["id"]})
        g_edit = call(
            "task_manage",
            {
                "action": "gantt_edit",
                "id": t1["id"],
                "revision": t1_after_r["revision"],
                "field": "brief",
                "text": "Base resin blend at 15%.",
                "sources": [{"path": ren_ok["to"], "line": note_line, "quote": note_quote}],
            },
        )
        self.assertEqual(g_edit["brief"]["text"], "Base resin blend at 15%.")

        # OKR operations
        obj = call(
            "okr_manage",
            {"action": "create_objective", "title": "Ship Amber Formula", "plan_id": plan["id"], "direction": direction["id"], "request_id": "obj1"},
        )
        kr = call(
            "okr_manage",
            {
                "action": "create_kr",
                "title": "Sample readiness",
                "objective_id": obj["id"],
                "unit": "%",
                "target": "100",
                "task_ids": [t1["id"]],
                "request_id": "kr1",
            },
        )
        kr_link = call("okr_manage", {"action": "link", "id": kr["id"], "task_id": t2["id"], "revision": kr["revision"]})
        kr_weight = call("okr_manage", {"action": "weight", "id": kr["id"], "task_id": t1["id"], "weight": 0.5, "revision": kr_link["revision"]})
        kr_measure = call(
            "okr_manage",
            {
                "action": "measure",
                "id": kr["id"],
                "value": "15",
                "date": "2026-12-01",
                "source": {"path": ren_ok["to"], "line": note_line, "quote": note_quote},
                "revision": kr_weight["revision"],
            },
        )
        self.assertEqual(kr_measure["measurement"]["value"], "15")
        kr_unlink = call("okr_manage", {"action": "unlink", "id": kr["id"], "task_id": t2["id"], "revision": kr_measure["revision"]})
        self.assertEqual(len(kr_unlink["tasks"]), 1)
        okr_board = call("okr_manage", {"action": "board", "plan_id": plan["id"]})
        self.assertEqual(len(okr_board["objectives"]), 1)
        okr_list = call("okr_manage", {"action": "list", "direction": direction["id"]})
        self.assertEqual(okr_list["total"], 1)
        okr_show = call("okr_manage", {"action": "show", "id": kr["id"]})
        self.assertEqual(okr_show["id"], kr["id"])
        okr_prog = call("okr_manage", {"action": "progress", "plan_id": plan["id"]})
        self.assertIn("progress", okr_prog)

        # plan_gantt views, project membership, feedback, close_preview + close_apply
        p_list = call("plan_gantt", {"action": "list"})
        self.assertEqual(p_list["total"], 1)
        p_view = call("plan_gantt", {"action": "view", "id": plan["id"]})
        self.assertEqual(p_view["id"], plan["id"])
        pg_view = call("plan_gantt", {"action": "project_gantt", "id": project["id"]})
        self.assertEqual(pg_view["scope"], "project")
        set_proj = call(
            "plan_gantt",
            {"action": "set_project", "id": plan["id"], "project_id": project["id"], "present": True, "revision": p_view["revision"]},
        )
        self.assertEqual(set_proj["projectId"], project["id"])
        self.assertTrue(set_proj["explicitlyIncluded"])
        fb = call("plan_gantt", {"action": "feedback", "id": plan["id"]})
        self.assertIn("items", fb)

        c_prev = call("plan_gantt", {"action": "close_preview", "id": plan["id"]})
        c_done = call("plan_gantt", {"action": "close_apply", "id": plan["id"], "revision": c_prev["revision"]})
        self.assertEqual(c_done["status"], "closed")

        # 8. report_manage (templates, series, save draft, edit, finalize, list, show, weekly_review)
        tmpl_list = call("report_manage", {"action": "templates", "language": "en"})
        self.assertGreater(tmpl_list["total"], 0)
        tmpl_id = tmpl_list["items"][0]["id"]
        tmpl_show = call("report_manage", {"action": "templates", "id": tmpl_id, "language": "en"})
        ser = call(
            "report_manage",
            {"action": "series", "title": "Weekly Lab", "template_id": tmpl_id, "cadence": "weekly", "start": "2026-12-01"},
        )
        ser_list = call("report_manage", {"action": "series"})
        self.assertEqual(ser_list["total"], 1)
        ser_get = call("report_manage", {"action": "series", "id": ser["id"]})
        self.assertEqual(ser_get["id"], ser["id"])

        rep_draft = call(
            "report_manage",
            {
                "action": "save",
                "title": "Lab Status #1",
                "template_id": tmpl_id,
                "template_version": tmpl_show["version"],
                "body": "## Highlights\nFiltered labdanum tincture at 15%.",
                "sources": [{"path": ren_ok["to"], "line": note_line, "quote": note_quote}],
                "draft": True,
                "request_id": "rep-1",
            },
        )
        rep_edited = call(
            "report_manage",
            {
                "action": "edit",
                "id": rep_draft["id"],
                "revision": rep_draft["revision"],
                "body": "## Highlights\nFiltered labdanum tincture at 15% and scheduled stability check.",
                "sources": [{"path": ren_ok["to"], "line": note_line, "quote": note_quote}],
            },
        )
        rep_final = call("report_manage", {"action": "finalize", "id": rep_edited["id"], "revision": rep_edited["revision"]})
        self.assertEqual(rep_final["editorialStatus"], "final")
        rep_list = call("report_manage", {"action": "list"})
        self.assertEqual(rep_list["total"], 1)
        rep_show = call("report_manage", {"action": "show", "id": rep_final["id"], "brief": True})
        self.assertEqual(rep_show["id"], rep_final["id"])
        wr = call("report_manage", {"action": "weekly_review", "plan_id": plan["id"]})
        self.assertEqual(wr["planId"], plan["id"])

        # 9. vault_search (unified search on tasks/plans/reports + direction filter; mode='ask' removed)
        s_task = call("vault_search", {"query": "Blend sample", "scopes": ["task"]})
        self.assertGreaterEqual(s_task["total"], 1)
        self.assertTrue(any(item["id"] == t1["id"] for item in s_task["items"]))
        s_dir = call("vault_search", {"query": "Labdanum tincture", "direction": direction["id"]})
        self.assertGreaterEqual(s_dir["total"], 1)
        call("vault_search", {"query": "Labdanum tincture", "mode": "ask"}, expect_error=True)

        # 10. vault_check (check + refresh_all)
        chk = call("vault_check", {"action": "check"})
        self.assertEqual(chk["status"], "ok")
        ref = call("vault_check", {"action": "refresh_all"})
        self.assertTrue(ref["indexRebuilt"])

        # 11. open_web (reuse same port, check okr & project-gantt views + live HTTP)
        w1 = call("open_web", {"view": "plan", "id": plan["id"], "present": True, "lang": "en"})
        w2 = call("open_web", {"view": "project-gantt", "id": project["id"], "present": True})
        w3 = call("open_web", {"view": "okr", "id": plan["id"]})
        self.assertEqual(w1["port"], w2["port"])
        self.assertEqual(w2["port"], w3["port"])
        self.assertIn(f"#plan/{plan['id']}?present=1", w1["url"])
        self.assertIn(f"#project-gantt/{project['id']}?present=1", w2["url"])
        self.assertIn(f"#okr?plan={plan['id']}", w3["url"])

        with closing(urllib.request.urlopen(w1["url"], timeout=5)) as resp:
            self.assertEqual(resp.status, 200)

        # Unknown tool returns isError=True cleanly.
        unknown_err = call("does_not_exist", {}, expect_error=True)
        self.assertIn("Unknown tool", unknown_err)

    def test_console_entrypoint_main_validates_vault(self):
        missing_parent = self.root.parent / "NoSuchParent" / "MissingVault"
        err = io.StringIO()
        with redirect_stderr(err):
            rc = mcp_server.main(["--vault", str(missing_parent)])
        self.assertEqual(rc, 1)
        self.assertIn("Vault directory not found", err.getvalue())

        not_a_dir = self.root.parent / "regular-file.txt"
        not_a_dir.write_text("file", encoding="utf-8")
        err2 = io.StringIO()
        with redirect_stderr(err2):
            rc2 = mcp_server.main(["--vault", str(not_a_dir)])
        self.assertEqual(rc2, 1)
        self.assertIn("not a directory", err2.getvalue())

        # A not-yet-created vault under an existing parent starts cleanly so vault_check(action="init") works.
        new_vault = self.root.parent / "FreshViaMCP"
        req = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "vault_check", "arguments": {"action": "init", "language": "en"}},
        }) + "\n"
        out = io.StringIO()
        mcp_server.serve_stdio(new_vault, lang="en", stdin=io.StringIO(req), stdout=out)
        resp = json.loads(out.getvalue().strip())
        self.assertFalse(resp["result"]["isError"], resp)
        self.assertTrue((new_vault / "Directions").is_dir())
        self.assertTrue((new_vault / "Home.md").is_file())

    def test_security_rejections_delete_and_module_entrypoint(self):
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)

        note = server.call_tool(
            "record_write",
            {"action": "create", "type": "note", "title": "Ephemeral", "body": "To be deleted."},
        )["structuredContent"]
        # read_lines rejects path traversal and internal index paths.
        for bad_path in ("../secret.md", ".second-brain/unified.sqlite3", "Settings/Owner.md"):
            err = server.call_tool("read_lines", {"path": bad_path, "start": 1, "end": 5})
            self.assertTrue(err["isError"], bad_path)

        # record_lifecycle delete dry_run + actual delete.
        del_dry = server.call_tool(
            "record_lifecycle",
            {"action": "delete", "id": note["id"], "revision": note["revision"], "dry_run": True},
        )
        self.assertFalse(del_dry["isError"])
        self.assertTrue(del_dry["structuredContent"]["dryRun"])
        del_ok = server.call_tool(
            "record_lifecycle",
            {"action": "delete", "id": note["id"], "revision": note["revision"]},
        )
        self.assertFalse(del_ok["isError"])
        self.assertFalse(del_ok["structuredContent"]["dryRun"])
        self.assertFalse((self.root / note["path"]).exists())

        # Direct python -m second_brain.mcp_server entrypoint (used by second-brain-mcp script).
        proc = subprocess.Popen(
            [sys.executable, "-m", "second_brain.mcp_server", "--vault", str(self.root), "--lang", "en"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            init_res = _rpc(proc, 1, "initialize", {"protocolVersion": "2024-11-05"})
            self.assertEqual(init_res["result"]["protocolVersion"], "2024-11-05")
            _notify(proc, "notifications/initialized")
            ping_res = _rpc(proc, 2, "ping")
            self.assertEqual(ping_res["result"], {})
            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(proc.stderr.read(), "")
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()

    def _call_helper(self, server):
        def call(name, arguments=None, *, expect_error=False):
            res = server.call_tool(name, arguments or {})
            self.assertEqual(res["isError"], expect_error, res)
            if not expect_error:
                self.assertIn("structuredContent", res)
                self.assertEqual(json.loads(res["content"][0]["text"]), res["structuredContent"])
                return res["structuredContent"]
            return res["content"][0]["text"]

        return call

    def test_inbox_people_and_map_actions(self):
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)
        call = self._call_helper(server)

        d1 = call("record_write", {"action": "create", "type": "direction", "title": "IT Platform", "request_id": "d1"})
        d2 = call("record_write", {"action": "create", "type": "direction", "title": "Perfumery", "request_id": "d2"})
        proj = call(
            "record_write",
            {
                "action": "create",
                "type": "project",
                "title": "Telemetry Core",
                "direction": d1["id"],
                "status": "draft",
                "request_id": "p-it",
            },
        )
        # Moving project between directions is supported via record_write edit.
        proj_moved = call(
            "record_write",
            {"action": "edit", "id": proj["id"], "revision": proj["revision"], "direction": d2["id"]},
        )
        self.assertEqual(proj_moved["direction"], d2["id"])
        proj = call(
            "record_write",
            {"action": "edit", "id": proj["id"], "revision": proj_moved["revision"], "direction": d1["id"]},
        )
        self.assertEqual(proj["direction"], d1["id"])

        # 1. inbox_manage: save_rule (create, conflict on stale revision, update)
        call(
            "inbox_manage",
            {
                "action": "save_rule",
                "direction": d1["id"],
                "instructions": "Route platform decisions and roles.",
                "project_fields": ["summary"],
            },
            expect_error=True,
        )
        rule_created = call(
            "inbox_manage",
            {
                "action": "save_rule",
                "direction": d1["id"],
                "instructions": "Route platform decisions and roles.",
                "project_fields": ["status", "event", "summary"],
                "person_visibilities": ["shared", "personal"],
                "revision": None,
            },
        )
        self.assertTrue(rule_created["revision"])
        self.assertEqual(rule_created["project_fields"], ["status", "event", "summary"])
        # Stale revision conflict when updating rule.
        call(
            "inbox_manage",
            {
                "action": "save_rule",
                "direction": d1["id"],
                "instructions": "Stale update.",
                "revision": None,
            },
            expect_error=True,
        )
        rule_updated = call(
            "inbox_manage",
            {
                "action": "save_rule",
                "direction": d1["id"],
                "instructions": "Route IT Platform facts, roles, and events.",
                "revision": rule_created["revision"],
            },
        )
        self.assertEqual(rule_updated["person_visibilities"], ["shared", "personal"])

        # 2. inbox_manage: capture_file (happy path, duplicate detection, invalid paths)
        external_dir = Path(self._tmp.name) / "external"
        external_dir.mkdir()
        img_file = external_dir / "diagram.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")
        link_file = external_dir / "link.png"
        link_file.symlink_to(img_file)

        call("inbox_manage", {"action": "capture_file", "file_path": str(external_dir / "missing.png")}, expect_error=True)
        call("inbox_manage", {"action": "capture_file", "file_path": str(external_dir)}, expect_error=True)
        call("inbox_manage", {"action": "capture_file", "file_path": str(link_file)}, expect_error=True)

        cap_file = call("inbox_manage", {"action": "capture_file", "file_path": str(img_file)})
        self.assertEqual(cap_file["path"], "Inbox/diagram.png")
        # Transcribe attachment via apply + verify original attachment transcript handling.
        tr_apply = call(
            "inbox_manage",
            {
                "action": "apply",
                "path": cap_file["path"],
                "revision": cap_file["revision"],
                "actions": [{"kind": "transcript", "line": 0, "quote": "", "text": "Server uptime SLA 99.9%"}],
            },
        )
        self.assertEqual(tr_apply["transcript"]["path"], f"Inbox/Transcripts/{cap_file['revision']}.md")
        # Duplicate file capture after archive reports alreadyProcessed=True.
        call("inbox_manage", {"action": "capture_file", "file_path": str(img_file)})

        # 3. inbox_manage: process (with remaining="queue") + original (full, column, remaining=True)
        long_quote = "Ivan leads Telemetry Core rollout."
        extra_line = "2026-12-03 Telemetry Core status active after load test."
        meeting = call(
            "inbox_manage",
            {
                "action": "capture_text",
                "title": "Sync Call",
                "text": f"{long_quote}\nIvan prefers morning standups.\n{extra_line}\n",
            },
        )
        read_m = call("inbox_manage", {"action": "read", "path": meeting["path"], "start": 1, "limit": 10})
        # Validation errors for process.
        call("inbox_manage", {"action": "process", "path": meeting["path"], "revision": read_m["revision"], "person": {}, "facts": []}, expect_error=True)
        call("inbox_manage", {"action": "process", "path": meeting["path"], "revision": "0" * 64, "person": {"name": "Ivan", "new": True}, "facts": [{"kind": "role", "direction": d1["id"], "visibility": "shared", "line": 1, "text": long_quote}]}, expect_error=True)
        call("inbox_manage", {"action": "process", "path": meeting["path"], "revision": read_m["revision"], "person": {"name": "Ivan", "new": True}, "facts": [{"kind": "role", "direction": d1["id"], "visibility": "shared", "line": 1, "text": "Not in line"}]}, expect_error=True)

        proc_res = call(
            "inbox_manage",
            {
                "action": "process",
                "path": meeting["path"],
                "revision": read_m["revision"],
                "person": {"name": "Ivan Petrov", "new": True, "aliases": ["Vanya"], "key": "ivan-1"},
                "facts": [
                    {"kind": "role", "direction": d1["id"], "visibility": "shared", "line": 1, "text": long_quote},
                    {"kind": "observation", "direction": d1["id"], "visibility": "personal", "line": 2, "text": "Ivan prefers morning standups."},
                ],
                "remaining": "queue",
            },
        )
        self.assertTrue(proc_res["remainingQueued"])
        src_id = proc_res["source"]["id"]

        orig_full = call("inbox_manage", {"action": "original", "source_id": src_id, "start": 1, "limit": 10, "column": 1})
        self.assertEqual(orig_full["total"], 3)
        orig_col = call("inbox_manage", {"action": "original", "id": src_id, "start": 1, "limit": 1, "column": 6})
        self.assertEqual(orig_col["lines"][0]["column"], 6)
        orig_rem = call("inbox_manage", {"action": "original", "source_id": src_id, "remaining": True, "limit": 10})
        self.assertEqual([row["n"] for row in orig_rem["lines"]], [3])

        # 4. inbox_manage: apply remaining line -> triage -> resolve -> apply clarification
        call(
            "inbox_manage",
            {"action": "apply", "path": meeting["path"], "revision": src_id, "actions": "not-a-list"},
            expect_error=True,
        )
        applied_triage = call(
            "inbox_manage",
            {
                "action": "apply",
                "path": meeting["path"],
                "revision": src_id,
                "actions": [{"kind": "triage", "line": 3, "quote": extra_line, "reason": "Confirm status active?"}],
            },
        )
        self.assertEqual(len(applied_triage["triage"]), 1)
        triage_q = call("inbox_manage", {"action": "triage"})["items"][0]
        resolved_q = call("inbox_manage", {"action": "resolve", "id": triage_q["id"], "clarification": "Confirmed, status active"})
        self.assertEqual(resolved_q["status"], "ready")

        proj_fresh = call("record_get", {"id": proj["id"], "brief": True})
        applied_final = call(
            "inbox_manage",
            {
                "action": "apply",
                "path": meeting["path"],
                "revision": src_id,
                "triage_id": triage_q["id"],
                "clarification_revision": resolved_q["clarification_revision"],
                "actions": [
                    {
                        "kind": "project",
                        "line": 3,
                        "quote": extra_line,
                        "direction": d1["id"],
                        "rule_revision": rule_updated["revision"],
                        "project": proj["id"],
                        "expected_revision": proj_fresh["revision"],
                        "field": "status",
                        "value": "active",
                    },
                    {
                        "kind": "project_event",
                        "line": 3,
                        "quote": extra_line,
                        "direction": d1["id"],
                        "rule_revision": rule_updated["revision"],
                        "project": proj["id"],
                        "expected_revision": proj_fresh["revision"],
                        "date": "2026-12-03",
                        "text": "Telemetry Core status active after load test",
                        "summary": "Load test passed; rollout active.",
                    },
                ],
            },
        )
        self.assertEqual(len(applied_final["applied"]), 2)
        self.assertEqual(applied_final["check"]["status"], "ok")
        # After queue finishes, remaining=True must reject cleanly.
        call("inbox_manage", {"action": "original", "source_id": src_id, "remaining": True}, expect_error=True)

        # Verify process with existing person ID + remaining="finish", plus apply clarification_revision conflict.
        m2 = call(
            "inbox_manage",
            {
                "action": "capture_text",
                "title": "Followup Call",
                "text": "Ivan leads on-call rotation.\n2026-12-04 Telemetry Core next step verify alert routing.\n",
            },
        )
        r2 = call("inbox_manage", {"action": "read", "path": m2["path"], "start": 1, "limit": 10})
        person_id = proc_res["personId"]
        p2_res = call(
            "inbox_manage",
            {
                "action": "process",
                "path": m2["path"],
                "revision": r2["revision"],
                "person": {"id": person_id},
                "facts": [{"kind": "role", "direction": d1["id"], "visibility": "shared", "line": 1, "text": "Ivan leads on-call rotation."}],
                "remaining": "finish",
            },
        )
        self.assertFalse(p2_res["remainingQueued"])
        # Clarification revision mismatch after correction must fail cleanly.
        m3 = call(
            "inbox_manage",
            {"action": "capture_text", "title": "Ambiguous Note", "text": "Maybe update status tomorrow.\n"},
        )
        r3 = call("inbox_manage", {"action": "read", "path": m3["path"], "start": 1, "limit": 10})
        t3 = call(
            "inbox_manage",
            {
                "action": "apply",
                "path": m3["path"],
                "revision": r3["revision"],
                "actions": [{"kind": "triage", "line": 1, "quote": "Maybe update status tomorrow.", "reason": "Keep as context?"}],
            },
        )["triage"][0]
        res3 = call("inbox_manage", {"action": "resolve", "id": t3["id"], "clarification": "Skip for now"})
        res3_corr = call(
            "inbox_manage",
            {"action": "resolve", "id": t3["id"], "clarification": "Skip entirely", "revision": res3["clarification_revision"]},
        )
        call(
            "inbox_manage",
            {
                "action": "apply",
                "path": m3["path"],
                "revision": r3["revision"],
                "triage_id": t3["id"],
                "clarification_revision": res3["clarification_revision"],
                "actions": [{"kind": "context", "line": 1, "quote": "Maybe update status tomorrow."}],
            },
            expect_error=True,
        )
        applied_m3 = call(
            "inbox_manage",
            {
                "action": "apply",
                "path": m3["path"],
                "revision": r3["revision"],
                "triage_id": t3["id"],
                "clarification_revision": res3_corr["clarification_revision"],
                "actions": [{"kind": "context", "line": 1, "quote": "Maybe update status tomorrow."}],
            },
        )
        self.assertEqual(applied_m3["context"], 1)

        # 5. people_manage: evidence, correct, team_rename
        p_shared = call("people_manage", {"action": "show", "id": person_id, "personal": False})
        p_all = call("people_manage", {"action": "show", "id": person_id, "personal": True})
        shared_fact = p_shared["facts"][0]
        personal_fact = next(f for f in p_all["facts"] if f["visibility"] == "personal")

        ev_shared = call("people_manage", {"action": "evidence", "id": person_id, "fact_id": shared_fact["id"]})
        self.assertEqual(ev_shared["text"], long_quote)
        # Personal fact must NOT be exposed when personal=False.
        call("people_manage", {"action": "evidence", "id": person_id, "fact_id": personal_fact["id"]}, expect_error=True)
        call(
            "people_manage",
            {
                "action": "correct",
                "id": person_id,
                "fact_id": personal_fact["id"],
                "revision": p_all["revision"],
                "text": "Should fail without personal=True",
            },
            expect_error=True,
        )
        ev_personal = call("people_manage", {"action": "evidence", "id": person_id, "fact_id": personal_fact["id"], "personal": True})
        self.assertEqual(ev_personal["text"], "Ivan prefers morning standups.")
        corr_personal = call(
            "people_manage",
            {
                "action": "correct",
                "id": person_id,
                "fact_id": personal_fact["id"],
                "revision": p_all["revision"],
                "text": "Ivan prefers 10am standups.",
                "personal": True,
            },
        )
        self.assertNotEqual(corr_personal["revision"], p_all["revision"])
        p_all = call("people_manage", {"action": "show", "id": person_id, "personal": True})

        # Stale revision on correct.
        call(
            "people_manage",
            {
                "action": "correct",
                "id": person_id,
                "fact_id": shared_fact["id"],
                "revision": "0" * 64,
                "text": "Updated role",
            },
            expect_error=True,
        )
        # Multiline text rejected on correct.
        call(
            "people_manage",
            {
                "action": "correct",
                "id": person_id,
                "fact_id": shared_fact["id"],
                "revision": p_all["revision"],
                "text": "Line 1\nLine 2",
            },
            expect_error=True,
        )
        corrected = call(
            "people_manage",
            {
                "action": "correct",
                "id": person_id,
                "fact_id": shared_fact["id"],
                "revision": p_all["revision"],
                "text": "Ivan leads Telemetry Core rollout (confirmed).",
            },
        )
        self.assertNotEqual(corrected["revision"], p_all["revision"])
        p_hist = call("people_manage", {"action": "show", "id": person_id, "history": True})
        self.assertEqual(p_hist["facts"][0]["text"], "Ivan leads Telemetry Core rollout (confirmed).")
        self.assertGreaterEqual(len(p_hist["facts"][0]["history"]), 1)
        # Evidence still verifies the original quote after correction.
        ev_after = call("people_manage", {"action": "evidence", "id": person_id, "fact_id": shared_fact["id"]})
        self.assertEqual(ev_after["text"], long_quote)

        team = call("people_manage", {"action": "create", "kind": "team", "name": "Core Eng", "request_id": "tm-1"})
        ctx = call("people_manage", {"action": "owner_context"})
        call("people_manage", {"action": "owner_context", "owner": person_id, "team": team["id"], "revision": ctx["revision"]})
        call("people_manage", {"action": "team_rename", "id": team["id"], "name": "Bad", "revision": "0" * 64}, expect_error=True)
        renamed_team = call("people_manage", {"action": "team_rename", "id": team["id"], "name": "Platform Guild", "revision": team["revision"]})
        self.assertEqual(renamed_team["name"], "Platform Guild")
        ctx_after = call("people_manage", {"action": "owner_context"})
        self.assertEqual(ctx_after["team"]["name"], "Platform Guild")

        # 6. vault_search: directions + with_owner_context on unified search; mode='ask' rejected
        call("vault_search", {"query": "Telemetry", "mode": "ask"}, expect_error=True)
        call("vault_search", {"query": "Telemetry", "direction": d1["id"], "directions": [d1["id"]]}, expect_error=True)
        call("vault_search", {"query": "Telemetry", "directions": []}, expect_error=True)
        search_ctx = call(
            "vault_search",
            {"query": "Telemetry Core", "directions": [d1["id"], d2["id"]], "with_owner_context": True},
        )
        self.assertGreaterEqual(search_ctx["total"], 1)
        self.assertEqual(search_ctx["ownerContext"]["owner"]["id"], person_id)

        # 7. vault_overview: mode="map" (home, search, focus, group, source, and strict rejections)
        call("vault_overview", {"mode": "brief", "map_action": "home"}, expect_error=True)
        call("vault_overview", {"mode": "map", "direction": d1["id"]}, expect_error=True)
        call("vault_overview", {"mode": "map", "map_action": "home", "line": 1}, expect_error=True)

        map_home = call("vault_overview", {"mode": "map"})
        self.assertGreaterEqual(map_home["total"], 2)
        map_search = call("vault_overview", {"mode": "map", "map_action": "search", "query": "Telemetry"})
        self.assertGreaterEqual(map_search["total"], 1)
        map_focus = call("vault_overview", {"mode": "map", "map_action": "focus", "id": d1["id"]})
        self.assertEqual(map_focus["focus"]["id"], d1["id"])
        map_group = call("vault_overview", {"mode": "map", "map_action": "group", "group": "projects", "id": d1["id"]})
        self.assertEqual(map_group["total"], 1)
        map_unassigned = call("vault_overview", {"mode": "map", "map_action": "group", "group": "unassigned"})
        self.assertIn("items", map_unassigned)
        src = map_group["items"][0]["source"]
        map_src = call(
            "vault_overview",
            {"mode": "map", "map_action": "source", "id": src["id"], "line": src["line"], "revision": src["revision"]},
        )
        self.assertIn("direction:", map_src["text"])
        call(
            "vault_overview",
            {"mode": "map", "map_action": "source", "id": src["id"], "line": src["line"], "revision": "0" * 64},
            expect_error=True,
        )

        # 8. vault_check: rebuild
        rebuilt = call("vault_check", {"action": "rebuild"})
        self.assertEqual(rebuilt["index"], "rebuilt")

    def test_plan_task_okr_and_report_new_actions(self):
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)
        call = self._call_helper(server)

        direction = call("record_write", {"action": "create", "type": "direction", "title": "Reliability", "request_id": "d-rel"})
        project = call(
            "record_write",
            {"action": "create", "type": "project", "title": "DR Drills", "direction": direction["id"], "request_id": "p-dr"},
        )
        evidence_note = call(
            "record_write",
            {
                "action": "create",
                "type": "note",
                "title": "Drill Protocol",
                "direction": direction["id"],
                "body": (
                    "2026-12-01 Recovery took 12 min; 2 of 2 checks passed.\n"
                    "2026-12-02 Failover verified: yes.\n"
                    "2026-12-01 Readiness is 50% after stage 1.\n"
                    "2026-11-30 Baseline recovery was 18 min.\n"
                ),
                "request_id": "n-drill",
            },
        )
        line1 = call("vault_search", {"query": "Recovery took 12 min", "scopes": ["note"]})["items"][0]["start"]
        line2 = call("vault_search", {"query": "Failover verified", "scopes": ["note"]})["items"][0]["start"]
        line3 = call("vault_search", {"query": "Readiness is 50%", "scopes": ["note"]})["items"][0]["start"]
        line4 = call("vault_search", {"query": "Baseline recovery was 18 min", "scopes": ["note"]})["items"][0]["start"]

        plan = call("plan_gantt", {"action": "create", "title": "Q4 Reliability", "request_id": "pl-q4"})
        t_parent = call("task_manage", {"action": "create", "title": "Run primary drill", "project": project["id"], "due": "2026-12-10", "request_id": "tp"})
        t_child = call("task_manage", {"action": "create", "title": "Verify secondary", "project": project["id"], "due": "2026-12-12", "request_id": "tc"})
        call("task_manage", {"action": "add_to_plan", "plan_id": plan["id"], "task_id": t_parent["id"]})
        call("task_manage", {"action": "add_to_plan", "plan_id": plan["id"], "task_id": t_child["id"]})

        # Set readiness on tasks so weighted progress works.
        t_parent_show = call("task_manage", {"action": "show", "id": t_parent["id"]})
        call(
            "task_manage",
            {
                "action": "readiness",
                "id": t_parent["id"],
                "value": 50,
                "date": "2026-12-01",
                "kind": "fact",
                "revision": t_parent_show["revision"],
                "source": {"path": evidence_note["path"], "line": line3, "quote": "2026-12-01 Readiness is 50% after stage 1."},
            },
        )

        # 1. plan_gantt: set_project + project_history + activity
        p_view = call("plan_gantt", {"action": "view", "id": plan["id"]})
        call(
            "plan_gantt",
            {"action": "set_project", "id": plan["id"], "project_id": project["id"], "present": True, "revision": p_view["revision"]},
        )
        proj_hist = call("plan_gantt", {"action": "project_history", "id": plan["id"], "pending": False})
        self.assertEqual(proj_hist["total"], 1)
        act_proj = call("plan_gantt", {"action": "activity", "view": "projects", "direction": direction["id"]})
        self.assertEqual(act_proj["total"], 1)
        act_plans = call("plan_gantt", {"action": "activity", "view": "plans", "project_id": project["id"]})
        self.assertEqual(act_plans["total"], 1)

        # 2. okr_manage: standalone KR -> assign to objective; create_initiative; rename; context_project; criteria
        obj = call(
            "okr_manage",
            {"action": "create_objective", "title": "Fast Recovery", "plan_id": plan["id"], "direction": direction["id"], "request_id": "obj-1"},
        )
        standalone_kr = call(
            "okr_manage",
            {
                "action": "create_kr",
                "title": "Recovery Time",
                "objective": "Fast Recovery",
                "direction": direction["id"],
                "unit": "min",
                "target": "15",
                "request_id": "kr-standalone",
            },
        )
        act_unassigned = call("plan_gantt", {"action": "activity", "view": "unassigned", "direction": direction["id"]})
        self.assertEqual(act_unassigned["total"], 1)

        assigned_kr = call(
            "okr_manage",
            {"action": "assign", "id": standalone_kr["id"], "objective_id": obj["id"], "revision": standalone_kr["revision"]},
        )
        self.assertEqual(assigned_kr["objectiveId"], obj["id"])

        ctx_added = call(
            "okr_manage",
            {"action": "context_project", "id": assigned_kr["id"], "project_id": project["id"], "present": True, "revision": assigned_kr["revision"]},
        )
        self.assertEqual(len(ctx_added["contextProjects"]), 1)
        ctx_removed = call(
            "okr_manage",
            {"action": "context_project", "id": assigned_kr["id"], "project_id": project["id"], "present": False, "revision": ctx_added["revision"]},
        )
        self.assertEqual(len(ctx_removed["contextProjects"]), 0)

        init_res = call(
            "okr_manage",
            {
                "action": "create_initiative",
                "id": assigned_kr["id"],
                "title": "Automate failover script",
                "project_id": project["id"],
                "revision": ctx_removed["revision"],
                "request_id": "init-1",
            },
        )
        # Idempotent retry with same request_id + stale/current check.
        init_dup = call(
            "okr_manage",
            {
                "action": "create_initiative",
                "id": assigned_kr["id"],
                "title": "Automate failover script",
                "project_id": project["id"],
                "revision": init_res["resultRevision"],
                "request_id": "init-1",
            },
        )
        self.assertEqual(init_res["id"], init_dup["id"])

        # Rename objective, key_result, and task (initiative).
        obj_ren = call(
            "okr_manage",
            {"action": "rename", "kind": "objective", "id": obj["id"], "title": "Rapid Recovery", "revision": obj["revision"]},
        )
        self.assertEqual(obj_ren["title"], "Rapid Recovery")
        kr_ren = call(
            "okr_manage",
            {"action": "rename", "kind": "key_result", "id": assigned_kr["id"], "title": "RTO under 15 min", "revision": init_res["resultRevision"]},
        )
        self.assertEqual(kr_ren["title"], "RTO under 15 min")
        call(
            "okr_manage",
            {"action": "rename", "kind": "task", "id": init_res["id"], "title": "Missing result_id", "revision": init_res["revision"]},
            expect_error=True,
        )
        task_ren = call(
            "okr_manage",
            {
                "action": "rename",
                "kind": "task",
                "id": init_res["id"],
                "result_id": assigned_kr["id"],
                "title": "Automate DR failover",
                "revision": init_res["revision"],
            },
        )
        self.assertEqual(task_ren["title"], "Automate DR failover")

        # Criteria: numeric primary with baseline, boolean criterion, measure, target, show.
        call(
            "okr_manage",
            {
                "action": "criterion_add",
                "id": assigned_kr["id"],
                "title": "Bad baseline",
                "kind": "numeric",
                "unit": "min",
                "operator": "<=",
                "target": 15,
                "baseline": True,
                "revision": kr_ren["revision"],
            },
            expect_error=True,
        )
        kr_with_num = call(
            "okr_manage",
            {
                "action": "criterion_add",
                "id": assigned_kr["id"],
                "title": "RTO target",
                "kind": "numeric",
                "primary": True,
                "operator": "<=",
                "target": 15,
                "revision": kr_ren["revision"],
                "request_id": "crit-num",
            },
        )
        num_cid = kr_with_num["criteria"][0]["id"]
        kr_with_bool = call(
            "okr_manage",
            {
                "action": "criterion_add",
                "id": assigned_kr["id"],
                "title": "Failover verified",
                "kind": "boolean",
                "revision": kr_with_num["revision"],
                "request_id": "crit-bool",
            },
        )
        bool_cid = next(c["id"] for c in kr_with_bool["criteria"] if c["id"] != num_cid)

        kr_m_num = call(
            "okr_manage",
            {
                "action": "criterion_measure",
                "id": assigned_kr["id"],
                "criterion_id": num_cid,
                "value": 20,
                "date": "2026-11-25",
                "source": {"path": evidence_note["path"], "line": line1, "quote": "Recovery took 12 min"},
                "baseline": True,
                "revision": kr_with_bool["revision"],
            },
            expect_error=True,
        )
        kr_m_base = call(
            "okr_manage",
            {
                "action": "criterion_measure",
                "id": assigned_kr["id"],
                "criterion_id": num_cid,
                "value": 18,
                "date": "2026-11-30",
                "source": {"path": evidence_note["path"], "line": line4, "quote": "Baseline recovery was 18 min"},
                "baseline": True,
                "revision": kr_with_bool["revision"],
            },
        )
        kr_m_num = call(
            "okr_manage",
            {
                "action": "criterion_measure",
                "id": assigned_kr["id"],
                "criterion_id": num_cid,
                "value": 12,
                "date": "2026-12-01",
                "source": {"path": evidence_note["path"], "line": line1, "quote": "Recovery took 12 min"},
                "revision": kr_m_base["revision"],
            },
        )
        kr_m_bool = call(
            "okr_manage",
            {
                "action": "criterion_measure",
                "id": assigned_kr["id"],
                "criterion_id": bool_cid,
                "value": True,
                "date": "2026-12-02",
                "source": {"path": evidence_note["path"], "line": line2, "quote": "2026-12-02 Failover verified: yes."},
                "revision": kr_m_num["revision"],
            },
        )
        self.assertTrue(kr_m_bool["criteriaMet"])

        kr_targ = call(
            "okr_manage",
            {
                "action": "criterion_target",
                "id": assigned_kr["id"],
                "criterion_id": num_cid,
                "operator": "<=",
                "target": 10,
                "revision": kr_m_bool["revision"],
            },
        )
        self.assertFalse(kr_targ["criteriaMet"])

        crit_show = call(
            "okr_manage",
            {"action": "criterion_show", "id": assigned_kr["id"], "criterion_id": num_cid, "history": "targets"},
        )
        self.assertEqual(crit_show["criterion"]["target"], "10")
        self.assertEqual(crit_show["total"], 1)
        crit_base = call(
            "okr_manage",
            {"action": "criterion_show", "id": assigned_kr["id"], "criterion_id": num_cid, "history": "baselines"},
        )
        self.assertEqual(crit_base["total"], 1)
        kr_row_show = call("task_manage", {"action": "show", "id": assigned_kr["id"], "kind": "key_result", "plan_id": plan["id"]})
        self.assertEqual(kr_row_show["kind"], "key_result")

        # okr_manage show with section paging.
        kr_tasks_sec = call("okr_manage", {"action": "show", "id": assigned_kr["id"], "section": "tasks", "limit": 5})
        self.assertEqual(kr_tasks_sec["tasksTotal"], 1)
        kr_crit_sec = call("okr_manage", {"action": "show", "id": assigned_kr["id"], "section": "criteria", "limit": 5})
        self.assertEqual(kr_crit_sec["total"], 2)

        # Link t_parent to assigned_kr and set weight.
        kr_linked = call("okr_manage", {"action": "link", "id": assigned_kr["id"], "task_id": t_parent["id"], "revision": kr_targ["revision"]})
        kr_w1 = call("okr_manage", {"action": "weight", "id": assigned_kr["id"], "task_id": t_parent["id"], "weight": 0.6, "revision": kr_linked["revision"]})
        call("okr_manage", {"action": "weight", "id": assigned_kr["id"], "task_id": init_res["id"], "weight": 0.4, "revision": kr_w1["revision"]})

        # 3. plan_gantt: tree, set_parent, set_scope
        tree_full = call("plan_gantt", {"action": "tree", "id": plan["id"]})
        self.assertGreaterEqual(tree_full["total"], 3)
        tree_kr = call("plan_gantt", {"action": "tree", "id": plan["id"], "result_id": assigned_kr["id"]})
        self.assertGreaterEqual(tree_kr["total"], 2)

        # Validation errors for set_parent & set_scope.
        call("plan_gantt", {"action": "set_parent", "id": plan["id"], "task_id": t_child["id"], "revision": tree_full["revision"]}, expect_error=True)
        call("plan_gantt", {"action": "set_scope", "id": plan["id"], "kind": "task", "row_id": t_child["id"], "revision": tree_full["revision"]}, expect_error=True)

        nested = call(
            "plan_gantt",
            {"action": "set_parent", "id": plan["id"], "task_id": t_child["id"], "parent_id": t_parent["id"], "revision": tree_full["revision"]},
        )
        self.assertEqual(nested["parentId"], t_parent["id"])
        unnested = call(
            "plan_gantt",
            {"action": "set_parent", "id": plan["id"], "task_id": t_child["id"], "parent_id": None, "revision": nested["revision"]},
        )
        self.assertIsNone(unnested["parentId"])

        excluded = call(
            "plan_gantt",
            {
                "action": "set_scope",
                "id": plan["id"],
                "kind": "task",
                "row_id": t_parent["id"],
                "reason": "Moved to next quarter",
                "revision": unnested["revision"],
            },
        )
        self.assertEqual(excluded["reason"], "Moved to next quarter")
        restored = call(
            "plan_gantt",
            {
                "action": "set_scope",
                "id": plan["id"],
                "kind": "task",
                "row_id": t_parent["id"],
                "reason": None,
                "revision": excluded["revision"],
            },
        )
        self.assertIsNone(restored["reason"])

        # 4. task_manage: show for plan summary rows (objective, key_result, plan, group) + changes + work_events + manual
        call("task_manage", {"action": "show", "id": obj["id"], "kind": "objective"}, expect_error=True)
        call("task_manage", {"action": "show", "id": t_parent["id"], "kind": "task", "plan_id": plan["id"]}, expect_error=True)

        obj_row = call("task_manage", {"action": "show", "id": obj["id"], "kind": "objective", "plan_id": plan["id"]})
        self.assertEqual(obj_row["kind"], "objective")
        obj_edited = call(
            "task_manage",
            {
                "action": "gantt_edit",
                "id": obj["id"],
                "kind": "objective",
                "plan_id": plan["id"],
                "revision": obj_row["revision"],
                "field": "brief",
                "text": "RTO dropped to 12 min. • Done: DR drill passed",
                "sources": [{"path": evidence_note["path"], "line": line1, "quote": "Recovery took 12 min"}],
            },
        )
        self.assertIn("DR drill passed", obj_edited["brief"]["text"])
        obj_changes = call("task_manage", {"action": "show", "id": obj["id"], "kind": "objective", "plan_id": plan["id"], "changes": True})
        self.assertEqual(obj_changes["total"], 1)
        grp_row = call("task_manage", {"action": "show", "id": f"project/{project['id']}", "kind": "group", "plan_id": plan["id"]})
        self.assertFalse(grp_row["stored"])
        t_parent_fresh = call("task_manage", {"action": "show", "id": t_parent["id"]})
        call(
            "task_manage",
            {
                "action": "gantt_edit",
                "id": t_parent["id"],
                "revision": t_parent_fresh["revision"],
                "field": "latest",
                "date": "2026-12-01",
                "text": "Completed stage 1 check",
                "sources": [{"path": evidence_note["path"], "line": line3, "quote": "2026-12-01 Readiness is 50% after stage 1."}],
            },
        )
        plan_work = call("task_manage", {"action": "show", "id": plan["id"], "kind": "plan", "plan_id": plan["id"], "work_events": True})
        self.assertEqual(plan_work["total"], 1)
        task_manual = call("task_manage", {"action": "show", "id": t_parent["id"], "manual": True})
        self.assertEqual(task_manual["latestTotal"], 0)

        # 5. report_manage: source verification
        tmpl = call("report_manage", {"action": "templates", "language": "en"})["items"][0]
        issue = call(
            "report_manage",
            {
                "action": "save",
                "title": "DR Summary",
                "template_id": tmpl["id"],
                "template_version": tmpl["version"],
                "body": "## Highlights\nDR verified.",
                "sources": [{"path": evidence_note["path"], "line": line1, "quote": "Recovery took 12 min"}],
                "request_id": "rep-dr-1",
            },
        )
        rep_src = call("report_manage", {"action": "source", "id": issue["id"], "index": 0})
        self.assertTrue(rep_src["available"])
        self.assertEqual(rep_src["line"], line1)
        self.assertTrue(rep_src["lines"])
        call("report_manage", {"action": "source", "id": issue["id"], "index": 1}, expect_error=True)

    def test_stdio_new_actions_roundtrip(self):
        # Verify the newly added actions work cleanly over real newline-delimited stdio JSON-RPC.
        dir_rec = storage.read_record(storage.create(self.root, "direction", "Ops", "Operations"))
        ext = Path(self._tmp.name) / "shot.png"
        ext.write_bytes(b"\x89PNG\r\n\x1a\nstdio-shot")

        proc = subprocess.Popen(
            [sys.executable, "-m", "second_brain.mcp_server", "--vault", str(self.root), "--lang", "en"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            init_res = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-03-26"})
            self.assertEqual(init_res["result"]["protocolVersion"], "2025-03-26")
            _notify(proc, "notifications/initialized")

            tools = _rpc(proc, 2, "tools/list")["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], EXPECTED_TOOLS)

            r_rule = _rpc(
                proc,
                3,
                "tools/call",
                {
                    "name": "inbox_manage",
                    "arguments": {
                        "action": "save_rule",
                        "direction": dir_rec["id"],
                        "instructions": "Collect ops facts.",
                        "person_visibilities": ["shared"],
                    },
                },
            )
            self.assertFalse(r_rule["result"]["isError"], r_rule)

            r_file = _rpc(
                proc,
                4,
                "tools/call",
                {"name": "inbox_manage", "arguments": {"action": "capture_file", "file_path": str(ext)}},
            )
            self.assertFalse(r_file["result"]["isError"], r_file)
            self.assertEqual(r_file["result"]["structuredContent"]["path"], "Inbox/shot.png")

            r_map = _rpc(
                proc,
                5,
                "tools/call",
                {"name": "vault_overview", "arguments": {"mode": "map", "map_action": "home"}},
            )
            self.assertFalse(r_map["result"]["isError"], r_map)
            self.assertEqual(r_map["result"]["structuredContent"]["total"], 1)

            r_reb = _rpc(
                proc,
                6,
                "tools/call",
                {"name": "vault_check", "arguments": {"action": "rebuild"}},
            )
            self.assertFalse(r_reb["result"]["isError"], r_reb)
            self.assertEqual(r_reb["result"]["structuredContent"]["index"], "rebuilt")

            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(proc.stderr.read(), "")
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()

    def test_open_web_restart_and_port_fallback(self):
        import socket

        # Reserve a free port, release it, then bind MCP web server to that exact port.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            fixed_port = probe.getsockname()[1]

        srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru", web_port=fixed_port)
        try:
            first = srv.call_tool("open_web", {"view": "overview"})
            self.assertFalse(first["isError"], first)
            info1 = first["structuredContent"]
            self.assertEqual(info1["port"], fixed_port)
            self.assertNotIn("restarted", info1)
            self.assertNotIn("portFallback", info1)
            first_httpd = srv._httpd

            # Reuse without restart keeps the same httpd instance.
            reused = srv.call_tool("open_web", {"view": "inbox"})
            self.assertFalse(reused["isError"], reused)
            self.assertIs(srv._httpd, first_httpd)
            self.assertNotIn("restarted", reused["structuredContent"])

            # Restart replaces the background httpd while keeping the configured port.
            restarted = srv.call_tool("open_web", {"view": "overview", "restart": True})
            self.assertFalse(restarted["isError"], restarted)
            info2 = restarted["structuredContent"]
            self.assertTrue(info2["restarted"])
            self.assertEqual(info2["port"], fixed_port)
            self.assertIsNot(srv._httpd, first_httpd)
            with closing(urllib.request.urlopen(info2["url"], timeout=5)) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            srv.close()

        # When the configured port is already occupied by another process, fall back to an ephemeral port.
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = blocker.getsockname()[1]
        srv2 = mcp_server.SecondBrainMCPServer(self.root, lang="ru", web_port=busy_port)
        try:
            fallback = srv2.call_tool("open_web", {"view": "overview"})
            self.assertFalse(fallback["isError"], fallback)
            info = fallback["structuredContent"]
            self.assertTrue(info["running"])
            self.assertTrue(info["portFallback"])
            self.assertEqual(info["requestedPort"], busy_port)
            self.assertNotEqual(info["port"], busy_port)
            self.assertIn(str(busy_port), info["warning"])
            with closing(urllib.request.urlopen(info["url"], timeout=5)) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            srv2.close()
            blocker.close()

    def test_tool_annotations_and_attention_overview(self):
        tools = {t["name"]: t for t in mcp_server._tool_definitions()}
        self.assertEqual(list(tools.keys()), EXPECTED_TOOLS)
        for name, tool in tools.items():
            ann = tool.get("annotations")
            self.assertIsInstance(ann, dict, f"Missing annotations on {name}")
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIn(key, ann, f"Missing {key} on {name}")
            self.assertFalse(ann["openWorldHint"], name)
        for ro in (
            "vault_overview",
            "vault_search",
            "read_lines",
            "record_get",
            "inbox_read",
            "people_read",
            "plan_read",
            "okr_read",
            "report_read",
            "vault_inspect",
        ):
            self.assertTrue(tools[ro]["annotations"]["readOnlyHint"], ro)
            self.assertFalse(tools[ro]["annotations"]["destructiveHint"], ro)
            self.assertTrue(tools[ro]["annotations"]["idempotentHint"], ro)
        self.assertTrue(tools["open_web"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["record_lifecycle"]["annotations"]["destructiveHint"])

        dir_rec = storage.read_record(storage.create(self.root, "direction", "Ops", "Operations"))
        plan = planning.Planning(self.root).create_plan("Q4 Plan", request_id="att-plan-1")
        task = planning.Planning(self.root).create_task("Overdue task", direction=dir_rec["id"], due="2020-01-01")
        planning.Planning(self.root).add_task(plan["id"], task["id"])

        srv = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        try:
            cap = srv.call_tool("inbox_manage", {"action": "capture_text", "title": "inbox-note", "text": "New inbox note"})
            self.assertFalse(cap["isError"], cap)
            att = srv.call_tool("vault_overview", {"mode": "attention"})
            self.assertFalse(att["isError"], att)
            data = att["structuredContent"]
            self.assertEqual(data["inboxNew"], 1)
            self.assertEqual(data["overdueCount"], 1)
            self.assertEqual(data["upcoming"][0]["id"], task["id"])
            self.assertEqual(data["server"]["name"], "second-brain")
            self.assertEqual(data["server"]["vault"], str(self.root))
            self.assertTrue(data["server"]["startedAt"])
            self.assertFalse(data["server"]["webRunning"])
            self.assertIsNone(data["server"]["webUrl"])

            web = srv.call_tool("open_web", {"view": "overview"})
            self.assertFalse(web["isError"], web)
            att2 = srv.call_tool("vault_overview", {"mode": "attention"})["structuredContent"]
            self.assertTrue(att2["server"]["webRunning"])
            self.assertEqual(att2["server"]["webPort"], web["structuredContent"]["port"])
            self.assertEqual(att2["server"]["webUrl"], web["structuredContent"]["origin"] + "/")
        finally:
            srv.close()

    def test_batch_read_lines_and_arrivals_original_path(self):
        dir_rec = storage.read_record(storage.create(self.root, "direction", "Ops", "Operations"))
        note_a = storage.create(self.root, "note", "Alpha", "Line A1\nLine A2")
        note_b = storage.create(self.root, "note", "Beta", "Line B1\nLine B2")
        rel_a = note_a.relative_to(self.root).as_posix()
        rel_b = note_b.relative_to(self.root).as_posix()

        # Capture + process one inbox note so Sources/Originals and Sources/Arrivals both exist.
        srv = mcp_server.SecondBrainMCPServer(self.root, lang="ru")
        try:
            captured = srv.call_tool(
                "inbox_manage",
                {"action": "capture_text", "title": "sync-note", "text": "Meeting sync\nDecision made."},
            )["structuredContent"]
            person = srv.call_tool("people_manage", {"action": "create", "kind": "person", "name": "Alice"})["structuredContent"]
            inbox_path = captured["path"]
            preview = srv.call_tool("inbox_manage", {"action": "read", "path": inbox_path})["structuredContent"]
            proc_res = srv.call_tool(
                "inbox_manage",
                {
                    "action": "process",
                    "path": inbox_path,
                    "revision": preview["revision"],
                    "person": {"id": person["id"]},
                    "facts": [
                        {
                            "kind": "role",
                            "visibility": "shared",
                            "direction": dir_rec["id"],
                            "line": 1,
                            "text": "Meeting sync",
                        }
                    ],
                },
            )
            self.assertFalse(proc_res["isError"], proc_res)

            arrivals_days = srv.call_tool("vault_overview", {"mode": "arrivals"})["structuredContent"]
            day = arrivals_days["items"][0]["day"]
            arrivals = srv.call_tool("vault_overview", {"mode": "arrivals", "day": day})["structuredContent"]
            entry = arrivals["items"][0]
            self.assertTrue(entry.get("receivedAt"))
            self.assertTrue(entry["originalPath"].startswith("Sources/Originals/"))
            self.assertEqual(entry["originalPath"], entry["path"])

            # Batch read succeeds on valid files and isolates disallowed Sources/Arrivals with a clear hint.
            res = srv.call_tool(
                "read_lines",
                {
                    "items": [
                        {"path": rel_a, "start": 1, "end": 5},
                        {"path": entry["originalPath"], "start": 1, "end": 2},
                        {"path": entry["dateSource"], "start": 1, "end": 5},
                    ]
                },
            )
            self.assertFalse(res["isError"], res)
            batch_data = res["structuredContent"]
            self.assertEqual(batch_data["total"], 3)
            self.assertEqual(batch_data["errors"], 1)
            self.assertIn("Alpha", batch_data["items"][0]["text"])
            self.assertIn("Meeting sync", batch_data["items"][1]["text"])
            self.assertIn("Sources/Originals/", batch_data["items"][2]["error"])

            # Validation guards: mixing single + batch, >10 items, and >240 line budget.
            self.assertTrue(srv.call_tool("read_lines", {"path": rel_a, "start": 1, "end": 1, "items": [{"path": rel_b, "start": 1, "end": 1}]})["isError"])
            self.assertTrue(srv.call_tool("read_lines", {"items": [{"path": rel_a, "start": 1, "end": 1}] * 11})["isError"])
            self.assertTrue(srv.call_tool("read_lines", {"items": [{"path": rel_a, "start": 1, "end": 120}, {"path": rel_b, "start": 1, "end": 120}, {"path": rel_a, "start": 1, "end": 1}]})["isError"])
        finally:
            srv.close()

    def test_mcp_resources_and_prompts_stdio_roundtrip(self):
        dir_rec = storage.read_record(storage.create(self.root, "direction", "Product", "Product dir"))
        note_path = storage.create(self.root, "note", "Design Doc", "Architecture details.\nSecond line.", direction=dir_rec["id"])
        note_rec = storage.read_record(note_path)
        note_rel = note_path.relative_to(self.root).as_posix()
        plan = planning.Planning(self.root).create_plan("Q4 Plan", request_id="res-plan-1")
        setup_srv = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        try:
            obj_res = setup_srv.call_tool(
                "okr_manage",
                {"action": "create_objective", "plan_id": plan["id"], "title": "Ship MCP v2", "direction": dir_rec["id"], "request_id": "res-obj-1"},
            )
            self.assertFalse(obj_res["isError"], obj_res)
            obj = obj_res["structuredContent"]
            kr_res = setup_srv.call_tool(
                "okr_manage",
                {"action": "create_kr", "objective_id": obj["id"], "title": "100% MCP resources covered", "request_id": "res-kr-1"},
            )
            self.assertFalse(kr_res["isError"], kr_res)
            kr = kr_res["structuredContent"]
            person = setup_srv.call_tool("people_manage", {"action": "create", "kind": "person", "name": "Bob"})["structuredContent"]
            captured = setup_srv.call_tool(
                "inbox_manage",
                {"action": "capture_text", "title": "bob-note", "text": "Bob leads QA.\nPrivate coaching note."},
            )["structuredContent"]
            preview = setup_srv.call_tool("inbox_manage", {"action": "read", "path": captured["path"]})["structuredContent"]
            proc_res = setup_srv.call_tool(
                "inbox_manage",
                {
                    "action": "process",
                    "path": captured["path"],
                    "revision": preview["revision"],
                    "person": {"id": person["id"]},
                    "facts": [
                        {
                            "kind": "role",
                            "visibility": "shared",
                            "direction": dir_rec["id"],
                            "line": 1,
                            "text": "Bob leads QA.",
                        },
                        {
                            "kind": "observation",
                            "visibility": "personal",
                            "direction": dir_rec["id"],
                            "line": 2,
                            "text": "Private coaching note.",
                        },
                    ],
                },
            )
            self.assertFalse(proc_res["isError"], proc_res)
            setup_srv.call_tool("inbox_manage", {"action": "capture_text", "title": "pending-item", "text": "Pending inbox item"})
        finally:
            setup_srv.close()

        proc = subprocess.Popen(
            [sys.executable, "-m", "second_brain.mcp_server", "--vault", str(self.root), "--lang", "en"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            init = _rpc(proc, 1, "initialize", {"protocolVersion": "2025-03-26"})
            self.assertIn("resources", init["result"]["capabilities"])
            self.assertIn("prompts", init["result"]["capabilities"])
            _notify(proc, "notifications/initialized")

            res_list = _rpc(proc, 2, "resources/list")["result"]["resources"]
            uris = [r["uri"] for r in res_list]
            self.assertEqual(uris, ["vault://overview", "vault://attention", "vault://owner", "vault://inbox/new"])

            tpl_list = _rpc(proc, 3, "resources/templates/list")["result"]["resourceTemplates"]
            tpl_uris = [t["uriTemplate"] for t in tpl_list]
            self.assertIn("vault://record/{id}", tpl_uris)
            self.assertIn("vault://person/{id}", tpl_uris)
            self.assertIn("vault://plan/{id}", tpl_uris)
            self.assertIn("vault://okr/{id}", tpl_uris)
            self.assertIn("vault://file/{path}", tpl_uris)

            # Read static + dynamic resources.
            att = json.loads(_rpc(proc, 4, "resources/read", {"uri": "vault://attention"})["result"]["contents"][0]["text"])
            self.assertEqual(att["inboxNew"], 1)
            self.assertEqual(att["server"]["name"], "second-brain")

            ov = json.loads(_rpc(proc, 5, "resources/read", {"uri": "vault://overview"})["result"]["contents"][0]["text"])
            self.assertIn("counts", ov)

            owner = json.loads(_rpc(proc, 6, "resources/read", {"uri": "vault://owner"})["result"]["contents"][0]["text"])
            self.assertIn("owner", owner)

            inbox_new = json.loads(_rpc(proc, 7, "resources/read", {"uri": "vault://inbox/new"})["result"]["contents"][0]["text"])
            self.assertEqual(inbox_new["total"], 1)

            rec = json.loads(_rpc(proc, 8, "resources/read", {"uri": f"vault://record/{note_rec['id']}"})["result"]["contents"][0]["text"])
            self.assertEqual(rec["id"], note_rec["id"])

            # Person resource MUST exclude personal observations!
            p_text = _rpc(proc, 9, "resources/read", {"uri": f"vault://person/{person['id']}"})["result"]["contents"][0]["text"]
            self.assertIn("Bob leads QA.", p_text)
            self.assertNotIn("Private coaching note.", p_text)

            pl = json.loads(_rpc(proc, 10, "resources/read", {"uri": f"vault://plan/{plan['id']}"})["result"]["contents"][0]["text"])
            self.assertEqual(pl["id"], plan["id"])

            ok_node = json.loads(_rpc(proc, 11, "resources/read", {"uri": f"vault://okr/{kr['id']}"})["result"]["contents"][0]["text"])
            self.assertEqual(ok_node["id"], kr["id"])
            ok_board = json.loads(_rpc(proc, 12, "resources/read", {"uri": f"vault://okr/{plan['id']}"})["result"]["contents"][0]["text"])
            self.assertEqual(ok_board["plan"]["id"], plan["id"])

            file_res = _rpc(proc, 13, "resources/read", {"uri": f"vault://file/{note_rel}?start=1&end=20"})["result"]["contents"][0]
            self.assertEqual(file_res["mimeType"], "text/markdown")
            self.assertIn("Architecture details.", file_res["text"])

            # Security & missing resource checks.
            missing = _rpc(proc, 14, "resources/read", {"uri": "vault://record/does-not-exist"})
            self.assertEqual(missing["error"]["code"], -32002)
            blocked_state = _rpc(proc, 15, "resources/read", {"uri": "vault://file/Settings/State/secret.json"})
            self.assertEqual(blocked_state["error"]["code"], -32602)
            blocked_person = _rpc(proc, 16, "resources/read", {"uri": f"vault://file/{person['path']}"})
            self.assertEqual(blocked_person["error"]["code"], -32602)

            # Prompts list & get.
            prompts = _rpc(proc, 17, "prompts/list")["result"]["prompts"]
            self.assertEqual(
                [p["name"] for p in prompts],
                ["morning-brief", "triage-inbox", "weekly-review", "prepare-report", "project-status", "check-vault"],
            )
            mb = _rpc(proc, 18, "prompts/get", {"name": "morning-brief", "arguments": {"direction": "Product"}})["result"]
            self.assertEqual(mb["messages"][0]["role"], "user")
            self.assertIn("vault_overview(mode='attention')", mb["messages"][0]["content"]["text"])
            self.assertIn("Product", mb["messages"][0]["content"]["text"])

            pr = _rpc(proc, 19, "prompts/get", {"name": "prepare-report", "arguments": {"series_or_topic": "Weekly Digest"}})["result"]
            self.assertIn("Weekly Digest", pr["messages"][0]["content"]["text"])

            missing_arg = _rpc(proc, 20, "prompts/get", {"name": "project-status", "arguments": {}})
            self.assertEqual(missing_arg["error"]["code"], -32602)
            unknown_prompt = _rpc(proc, 21, "prompts/get", {"name": "no-such-prompt"})
            self.assertEqual(unknown_prompt["error"]["code"], -32602)

            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(proc.stderr.read(), "")
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()

    def test_vault_check_init_and_verify_citations(self):
        # 1. vault_check(action="init") initializes an empty folder without CLI.
        empty_vault = Path(self._tmp.name).resolve() / "EmptyVault"
        empty_vault.mkdir()
        init_srv = mcp_server.SecondBrainMCPServer(empty_vault, lang="ru")
        try:
            res = init_srv.call_tool("vault_check", {"action": "init", "language": "en"})
            self.assertFalse(res["isError"], res)
            payload = res["structuredContent"]
            self.assertTrue(payload["initialized"])
            self.assertEqual(payload["language"], "en")
            self.assertTrue((empty_vault / "Directions").is_dir())
            self.assertTrue((empty_vault / "Home.md").is_file())
        finally:
            init_srv.close()

        # 1b. vault_check(action="init", with_skills=True) installs bundled skills in one step,
        # and read-only tools work cleanly while rejecting mutating flags/actions.
        with_skills_vault = Path(self._tmp.name).resolve() / "SkillsVault"
        sk_srv = mcp_server.SecondBrainMCPServer(with_skills_vault, lang="en")
        try:
            init_res = sk_srv.call_tool("vault_check", {"action": "init", "language": "en", "with_skills": True})
            self.assertFalse(init_res["isError"], init_res)
            self.assertEqual(init_res["structuredContent"]["skills"]["skillsCount"], 12)
            self.assertTrue((with_skills_vault / ".agents/skills/brain-start/SKILL.md").is_file())
            self.assertTrue((with_skills_vault / ".agents/second-brain-manifest.json").is_file())
            self.assertTrue((with_skills_vault / "AGENTS.md").is_file())
            self.assertTrue((with_skills_vault / "CLAUDE.md").is_file())
            # Repeat install_skills is idempotent (0 filesChanged).
            repeat = sk_srv.call_tool("vault_check", {"action": "install_skills"})
            self.assertFalse(repeat["isError"], repeat)
            self.assertEqual(repeat["structuredContent"]["filesChanged"], 0)
            # Read-only tools succeed for reads and reject writes.
            self.assertFalse(sk_srv.call_tool("inbox_read", {"action": "new"})["isError"])
            self.assertTrue(sk_srv.call_tool("inbox_read", {"action": "capture_text", "text": "x"})["isError"])
            self.assertFalse(sk_srv.call_tool("people_read", {"action": "owner_context"})["isError"])
            self.assertTrue(sk_srv.call_tool("people_read", {"action": "owner_context", "owner": "x", "revision": "r"})["isError"])
            self.assertFalse(sk_srv.call_tool("plan_read", {"action": "list"})["isError"])
            self.assertTrue(sk_srv.call_tool("plan_read", {"action": "task_scenario", "id": "x", "revision": "r"})["isError"])
            self.assertFalse(sk_srv.call_tool("okr_read", {"action": "list"})["isError"])
            self.assertTrue(sk_srv.call_tool("okr_read", {"action": "create_kr"})["isError"])
            self.assertFalse(sk_srv.call_tool("report_read", {"action": "templates"})["isError"])
            self.assertTrue(sk_srv.call_tool("report_read", {"action": "templates", "body": "x"})["isError"])
            self.assertFalse(sk_srv.call_tool("vault_inspect", {"action": "check"})["isError"])
            self.assertTrue(sk_srv.call_tool("vault_inspect", {"action": "check", "snapshot": "new"})["isError"])
            self.assertFalse(sk_srv.call_tool("vault_inspect", {"action": "migrate_state_preview"})["isError"])
        finally:
            sk_srv.close()

        # 2. vault_check(action="verify_citations") verifies both path+line+quote and id+line+ref citations.
        dir_rec = storage.read_record(storage.create(self.root, "direction", "Platform", "Core platform"))
        note_path = storage.create(
            self.root,
            "note",
            "SLA Policy",
            "Latency target is under 120ms.\nFailover completes in 30 seconds.",
            direction=dir_rec["id"],
        )
        note_rec = storage.read_record(note_path)
        note_rel = note_path.relative_to(self.root).as_posix()
        lines = note_path.read_text(encoding="utf-8").splitlines()
        latency_line = next(i for i, text in enumerate(lines, 1) if "120ms" in text)
        failover_line = next(i for i, text in enumerate(lines, 1) if "30 seconds" in text)

        from second_brain.citations import _line_ref
        valid_ref = _line_ref(lines[latency_line - 1])
        stale_ref = "0" * 64

        srv = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        try:
            person = srv.call_tool("people_manage", {"action": "create", "kind": "person", "name": "Cara"})["structuredContent"]
            verify = srv.call_tool(
                "vault_check",
                {
                    "action": "verify_citations",
                    "citations": [
                        {"path": note_rel, "line": latency_line, "quote": "under 120ms"},
                        {"path": note_rel, "line": failover_line, "quote": "wrong quote text"},
                        {"id": note_rec["id"], "line": latency_line, "ref": valid_ref},
                        {"id": note_rec["id"], "line": latency_line, "ref": stale_ref},
                        {"path": person["path"], "line": 1, "quote": "Cara"},
                    ],
                },
            )
            self.assertFalse(verify["isError"], verify)
            data = verify["structuredContent"]
            self.assertEqual(data["total"], 5)
            self.assertEqual(data["verified"], 2)
            self.assertEqual(data["failed"], 3)
            self.assertFalse(data["allVerified"])

            # Item 0: path + line + matching quote
            self.assertTrue(data["items"][0]["available"])
            self.assertTrue(data["items"][0]["quoteMatched"])
            # Item 1: path + line + mismatched quote
            self.assertFalse(data["items"][1]["available"])
            self.assertFalse(data["items"][1]["quoteMatched"])
            # Item 2: card id + line + valid SHA-256 line ref
            self.assertTrue(data["items"][2]["available"])
            self.assertEqual(data["items"][2]["id"], note_rec["id"])
            self.assertTrue(data["items"][2]["lines"])
            # Item 3: card id + stale ref fails gracefully
            self.assertFalse(data["items"][3]["available"])
            self.assertIn("error", data["items"][3])
            # Item 4: unconfirmed People card header line blocked by privacy boundary
            self.assertFalse(data["items"][4]["available"])

            # Clean all-verified check
            ok_only = srv.call_tool(
                "vault_check",
                {
                    "action": "verify_citations",
                    "citations": [
                        {"path": note_rel, "line": latency_line, "quote": "under 120ms"},
                        {"id": note_rec["id"], "line": latency_line, "ref": valid_ref},
                    ],
                },
            )["structuredContent"]
            self.assertTrue(ok_only["allVerified"])
            self.assertEqual(ok_only["verified"], 2)
            self.assertEqual(ok_only["failed"], 0)

            # Reject empty or >20 citations
            self.assertTrue(srv.call_tool("vault_check", {"action": "verify_citations", "citations": []})["isError"])
            self.assertTrue(
                srv.call_tool(
                    "vault_check",
                    {"action": "verify_citations", "citations": [{"path": note_rel, "line": 1}] * 21},
                )["isError"]
            )
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
