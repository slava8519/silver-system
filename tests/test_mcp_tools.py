from contextlib import closing
import json
import urllib.error
import urllib.request
from second_brain import mcp_server
from second_brain.inbox import api as batch

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class MCPToolsTests(MCPServerFixture):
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
                "body": "2026-12-01 Labdanum tincture filtered at 15% concentration.\n"
                        "Blend forecast 2026-12-12.\nSee [Amber Accord](../Projects/Amber%20Accord.md).\n",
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
        forecast_source = {"path": ren_ok["to"], "line": note_line + 1, "quote": "Blend forecast 2026-12-12."}
        prev_fc = call(
            "task_manage",
            {
                "action": "schedule",
                "id": t1["id"],
                "field": "forecast",
                "value": "2026-12-12",
                "reason": "Extra maceration",
                "sources": [forecast_source],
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
                "sources": [forecast_source],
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
