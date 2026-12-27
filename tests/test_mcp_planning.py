from second_brain import mcp_server

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class MCPPlanningTests(MCPServerFixture):
    def test_outcome_requires_evidence_and_respects_manual_decisions(self):
        from second_brain.core import storage
        from second_brain.okr.api import KeyResults
        from second_brain.planning.api import Planning, set_outcome
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)
        call = self._call_helper(server)
        plan = Planning(self.root).create_plan("Trials")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "Perfumery"))["id"]
        goal = KeyResults(self.root).create_objective("Launch", plan_id=plan, direction=area)
        scope = {"id": plan, "owner_key": "objective/" + goal["id"]}
        read = {"action": "outcomes", **scope}
        initial = call("plan_read", read)
        write = {"action": "set_outcome", **scope, "mode": "deadline",
                 "revision": initial["revision"], "due_quarter": "2027-Q1", "reason": "Agreed launch"}
        call("plan_read", write, expect_error=True)
        call("plan_gantt", write, expect_error=True)
        call("plan_gantt", {**write, "actor": "manual"}, expect_error=True)
        claim = "Launch agreed for Q1 2027."
        note = storage.create(self.root, "note", "Review", claim, direction=area)
        line = note.read_text(encoding="utf-8").splitlines().index(claim) + 1
        write["sources"] = [{"path": note.relative_to(self.root).as_posix(), "line": line, "quote": claim}]
        call("plan_gantt", {**write, "due_quarter": "2027-Q5"}, expect_error=True)
        call("plan_gantt", {**write, "sources": [{**write["sources"][0], "quote": "Wrong quote"}]}, expect_error=True)
        saved = call("plan_gantt", write)
        self.assertTrue(saved["changed"])
        current = call("plan_read", {**read, "max_chars": 1600, "compact": True})
        self.assertEqual(current["revision"], saved["revision"])
        outcome = current["items"][0]["outcome"]
        self.assertEqual((outcome["dueQuarter"], outcome["actor"]), ("2027-Q1", "ai"))
        self.assertEqual(outcome["sources"][0]["quote"], claim)
        self.assertNotIn("history", outcome)
        latest = set_outcome(self.root, plan, scope["owner_key"], revision=saved["revision"],
                             mode="metric", reason="Use measured sales instead")
        call("plan_gantt", {**write, "revision": latest["revision"]}, expect_error=True)
        full = call("plan_read", {**read, "compact": False})
        self.assertEqual(full["revision"], latest["revision"])
        self.assertEqual([e["mode"] for e in full["items"][0]["outcome"]["history"]], ["deadline", "metric"])

    def test_metric_placement_and_budgeted_monthly_report(self):
        from second_brain.core import storage
        from second_brain.okr.api import KeyResults
        from second_brain.planning.api import Planning
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)
        call = self._call_helper(server)
        keys = KeyResults(self.root)
        plan = Planning(self.root).create_plan("Trials")["id"]
        direction = storage.read_record(storage.create(self.root, "direction", "Perfumery"))["id"]
        goal = keys.create_objective("Launch", plan_id=plan, direction=direction)
        results = [keys.create(title, objective_id=goal["id"], target="3", unit="samples")
                   for title in ("Cedar", "Iris", "Orange")]
        kr = results[0]["id"]
        metrics = call("plan_read", {"action": "metrics", "id": plan, "result_id": kr})
        metric, = metrics["items"]
        placed = call("plan_gantt", {"action": "set_metric", "id": plan, "result_id": kr,
                      "criterion_id": metric["id"], "owner": "objective", "points": [], "revision": metrics["revision"],
                      "short_label": "Cedar trials"})
        self.assertTrue(placed["changed"])
        reread = call("plan_read", {"action": "metrics", "id": plan, "result_id": kr})
        self.assertEqual(reread["items"][0]["shortLabel"], "Cedar trials")
        scope = {"id": plan, "date": "2026-11-18", "legacy": True}
        first = call("plan_read", {**scope, "action": "report", "limit": 1})
        self.assertEqual(first["nextOffset"], 1)
        self.assertEqual(first["objectives"][0]["metrics"][0]["id"], metric["id"])
        report = call("plan_read", {**scope, "action": "report", "result_id": kr})
        claim = "Two samples passed."
        note = storage.create(self.root, "note", "Sample results", claim, direction=direction)
        line = note.read_text(encoding="utf-8").splitlines().index(claim) + 1
        cell = {"resultId": kr, "month": "2026-11", "field": "done", "text": claim}
        edit = {**scope, "action": "edit_report", "revision": report["revision"], "cells": [cell]}
        call("plan_read", edit, expect_error=True)
        call("plan_gantt", edit, expect_error=True)
        cell["sources"] = [{"path": note.relative_to(self.root).as_posix(), "line": line, "quote": claim}]
        saved = call("plan_gantt", edit)
        snapshot = call("plan_gantt", {**scope, "action": "save_report", "revision": saved["revision"]})
        frozen = call("plan_read", {"action": "report", "id": plan, "result_id": kr,
                                     "snapshot_id": snapshot["snapshotId"], "compact": False})
        self.assertTrue(frozen["readOnly"])
        part = frozen["objectives"][0]["results"][0]["cells"][1]["done"]
        self.assertEqual(part["sources"][0]["quote"], claim)
        self.assertTrue(part["edited"])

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
        detail = call("plan_read", {"action": "task_show", "id": t_child["id"]})
        call("task_manage", {
            "action": "gantt_edit", "id": t_child["id"], "revision": detail["revision"], "field": "latest",
            "text": "Stage 1 checked.", "date": "2026-12-01",
            "sources": [{"path": evidence_note["path"], "line": line3, "quote": "2026-12-01 Readiness is 50% after stage 1."}],
        })
        context = call("plan_read", {
            "action": "task_show", "id": t_parent["id"], "plan_id": plan["id"], "work_events": True, "limit": 1,
        })
        self.assertEqual(context["items"][0]["taskId"], t_child["id"])
        self.assertEqual(context["items"][0]["sources"][0]["line"], line3)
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
        self.assertEqual(plan_work["total"], 2)
        self.assertEqual({row["taskId"] for row in plan_work["items"]}, {t_child["id"], t_parent["id"]})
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
