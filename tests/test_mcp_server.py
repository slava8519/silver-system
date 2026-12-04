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
            self.assertEqual(init_res["result"]["capabilities"], {"tools": {"listChanged": False}})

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

            unknown_method = _rpc(proc, 4, "resources/list")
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

        # 9. vault_search (unified search on tasks/plans/reports + ask mode)
        s_task = call("vault_search", {"query": "Blend sample", "scopes": ["task"]})
        self.assertGreaterEqual(s_task["total"], 1)
        self.assertTrue(any(item["id"] == t1["id"] for item in s_task["items"]))
        s_ask = call("vault_search", {"query": "Labdanum tincture", "mode": "ask", "direction": direction["id"]})
        self.assertGreaterEqual(s_ask["total"], 1)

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
        missing = self.root.parent / "MissingVault"
        err = io.StringIO()
        with redirect_stderr(err):
            rc = mcp_server.main(["--vault", str(missing)])
        self.assertEqual(rc, 1)
        self.assertIn("Vault directory not found", err.getvalue())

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
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
