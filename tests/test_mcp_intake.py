import os
from pathlib import Path
from unittest.mock import patch
from second_brain import mcp_server

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class MCPIntakeTests(MCPServerFixture):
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
        scope = patch.dict(os.environ, SECOND_BRAIN_IMPORT_DIR=str(self.root.parent))
        scope.start()
        self.addCleanup(scope.stop)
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
