"""MCP preview requests must never silently select a write operation."""

from __future__ import annotations

import json
from unittest.mock import patch

from second_brain import mcp_server
from second_brain.core import state_store, storage

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


class MCPDryRunTests(MCPServerFixture):
    def setUp(self) -> None:
        super().setUp()
        self.server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(self.server.close)
        self.call = self._call_helper(self.server)

    def snapshot(self) -> dict[str, tuple[bytes, int]]:
        files = {}
        for path in self.root.rglob("*"):
            relative = path.relative_to(self.root).as_posix()
            if relative.startswith("People/") or relative == "Settings/Owner.md":
                continue
            if path.is_file():
                files[relative] = (path.read_bytes(), path.stat().st_mtime_ns)
        return files

    def test_create_refuses_preview_in_json_rpc_and_preserves_request_id(self) -> None:
        for direction in ("IT projects", "Personal", "Perfumery"):
            with self.subTest(direction=direction):
                card = self.call("record_write", {"action": "create", "type": "direction", "title": direction})
                args = {"action": "create", "direction": card["id"], "title": "Check sample",
                        "request_id": "sample-" + card["id"]}
                before = self.snapshot()
                reply = self.server.handle_message(json.dumps({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "task_manage", "arguments": {**args, "dry_run": True}},
                }))
                self.assertTrue(reply["result"]["isError"])
                self.assertIn("dry_run", reply["result"]["content"][0]["text"])
                self.assertEqual(self.snapshot(), before)
                created = self.call("task_manage", {**args, "dry_run": False})
                self.assertEqual(self.call("task_manage", args)["id"], created["id"])
                self.assertEqual(self.call("task_manage", {"action": "list", "direction": card["id"]})["total"], 1)

    def test_schedule_and_scenario_preview_only_without_revision(self) -> None:
        task = self.call("task_manage", {"action": "create", "title": "Trial", "due": "2027-01-05"})
        before = self.snapshot()
        for case in (
            {"action": "schedule", "field": "due", "value": "2027-01-06"},
            {"action": "schedule", "field": "forecast", "value": "2027-01-06"},
            {"action": "schedule", "field": "completed", "value": "2020-04-01", "actor": "manual",
             "reason": "Owner confirmation"},
            {"action": "scenario", "forecast": "2027-01-06"},
        ):
            with self.subTest(case=case):
                args = {**case, "id": task["id"]}
                preview = self.call("task_manage", args)
                with patch.object(storage, "write_lock", side_effect=AssertionError("unexpected write lock")):
                    check = self.call("task_manage", {**args, "dry_run": True})
                    self.assertEqual(check["revision"], preview["revision"])
                    error = self.call("task_manage", {**args, "revision": preview["revision"], "dry_run": True},
                                      expect_error=True)
                    self.assertIn("dry_run", error)
                    self.assertIn("revision", error)
                self.assertEqual(self.snapshot(), before)

    def test_due_apply_conflict_and_replay_still_work(self) -> None:
        task = self.call("task_manage", {"action": "create", "title": "Trial", "due": "2027-01-05"})
        base = {"action": "schedule", "id": task["id"], "field": "due"}
        first = {**base, "value": "2027-01-06"}
        second = {**base, "value": "2027-01-07"}
        first["revision"] = self.call("task_manage", {**first, "dry_run": True})["revision"]
        second["revision"] = self.call("task_manage", second)["revision"]
        applied = self.call("task_manage", {**first, "dry_run": False})
        self.assertTrue(applied["changed"])
        self.assertFalse(applied["replayed"])
        before = self.snapshot()
        self.call("task_manage", second, expect_error=True)
        self.assertTrue(self.call("task_manage", first)["replayed"])
        self.assertIn("dry_run", self.call("task_manage", {**first, "dry_run": True}, expect_error=True))
        history = self.call("task_manage", {**base, "history": True})
        self.assertEqual(history["total"], 1)
        self.assertEqual(history["items"][0]["after"], first["value"])
        self.assertEqual(self.snapshot(), before)

    def test_invalid_flags_cannot_default_to_apply_even_on_a_supported_action(self) -> None:
        note = self.call("record_write", {"action": "create", "type": "note", "title": "Keep"})
        delete = {"action": "delete", "id": note["id"], "revision": note["revision"]}
        create = {"action": "create", "title": "Unwanted"}
        before = self.snapshot()
        flags = [{"dry_run": value} for value in (None, 0, 1, 0.0, "true", "false", "", {}, [])]
        flags.extend([{"dryRun": True}, {"dry-run": True}, {"dry_run": False, "dryRun": True}])
        for name, args in (("record_lifecycle", delete), ("task_manage", create)):
            for flag in flags:
                with self.subTest(tool=name, flag=flag):
                    self.assertIn("dry_run", self.call(name, {**args, **flag}, expect_error=True))
        self.assertEqual(self.snapshot(), before)

    def test_implicit_and_explicit_writes_fail_before_dispatch(self) -> None:
        cases = (
            ("record_write", {"action": "create", "type": "note", "title": "Keep out"}),
            ("inbox_manage", {"action": "capture_text", "text": "Test"}),
            ("inbox_manage", {"action": "archive", "apply": True}),
            ("people_manage", {"action": "owner_context", "owner": None, "revision": "stale"}),
            ("project_updates", {"action": "archive_history", "auto_archive": True}),
            ("plan_gantt", {"action": "create", "title": "Week"}),
            ("plan_gantt", {"action": "close_apply", "revision": "stale"}),
            ("task_manage", {"action": "dependency", "predecessor": "previous"}),
            ("task_manage", {"action": "readiness", "value": 20}),
            ("task_manage", {"action": "set_resolution", "resolution": "cancelled"}),
            ("okr_manage", {"action": "create_objective", "title": "Goal"}),
            ("report_manage", {"action": "templates", "body": "Template"}),
            ("report_manage", {"action": "series", "title": "Series"}),
            ("report_manage", {"action": "weekly_review", "save": True}),
            ("vault_check", {"snapshot": "new"}),
            ("vault_check", {"action": "rebuild"}),
            ("open_web", {"restart": True}),
        )
        before = self.snapshot()
        for name, args in cases:
            with self.subTest(tool=name, args=args):
                self.assertIn("dry_run", self.call(name, {**args, "dry_run": True}, expect_error=True))
        self.assertEqual(self.snapshot(), before)

    def test_legacy_server_helpers_also_reject_unsupported_previews(self) -> None:
        for handler in (self.server.tool_vault_overview, self.server.tool_record_get,
                        self.server.tool_inbox_manage, self.server.tool_people_manage,
                        self.server.tool_plan_gantt, self.server.tool_okr_manage):
            with self.subTest(handler=handler.__name__), self.assertRaisesRegex(ValueError, "dry_run"):
                handler({"action": "create", "dry_run": True})

    def test_record_lifecycle_previews_do_not_create_move_or_delete_cards(self) -> None:
        note = self.call("record_write", {"action": "create", "type": "note", "title": "Keep"})
        direction = self.call("record_write", {"action": "create", "type": "direction", "title": "Projects"})
        card = {"id": note["id"], "revision": note["revision"]}
        before = self.snapshot()
        for args in (
            {**card, "action": "archive"},
            {**card, "action": "delete"},
            {**card, "action": "rename", "new_title": "Move"},
            {"action": "promote_to_project", "id": direction["id"], "revision": direction["revision"],
             "title": "Project preview"},
        ):
            with self.subTest(action=args["action"]):
                result = self.call("record_lifecycle", {**args, "dry_run": True})
                self.assertTrue(result["dryRun"])
                self.assertEqual(self.snapshot(), before)

    def test_org_sync_and_merge_previews_preserve_people(self) -> None:
        cards = [self.call("people_manage", {"action": "create", "name": name})
                 for name in ("Test One", "Test Two")]
        keep, other = (self.call("people_read", {"action": "show", "id": card["id"]}) for card in cards)
        before = self.snapshot()
        directory = self.call("people_read", {"action": "list"})
        merge = self.call("record_lifecycle", {
            "action": "merge_people", "keep_id": keep["id"], "keep_revision": keep["revision"],
            "merge_id": other["id"], "merge_revision": other["revision"], "dry_run": True,
        })
        self.assertTrue(merge["dryRun"])
        sync = {"action": "org_sync", "people": [{"name": "Test Three"}]}
        for options in ({}, {"dry_run": True}):
            preview = self.call("people_manage", {**sync, **options})
            self.assertTrue(preview["dryRun"])
            self.assertEqual(preview["summary"]["createPeople"], 1)
            self.assertEqual(self.call("people_read", {"action": "list"}), directory)
            self.assertEqual(self.snapshot(), before)

    def test_cascade_previews_on_all_three_tools_do_not_close_a_task(self) -> None:
        task = self.call("task_manage", {"action": "create", "title": "Stay open"})
        args = {"action": "close_with_cascade", "id": task["id"], "target_kind": "task",
                "resolution": "cancelled", "reason": "No longer needed", "date": "2020-04-01"}
        before = self.snapshot()
        for tool in ("task_manage", "plan_gantt", "okr_manage"):
            with self.subTest(tool=tool):
                preview = self.call(tool, {**args, "dry_run": True})
                self.assertTrue(preview["dryRun"])
                self.assertEqual([row["id"] for row in preview["tasks"]], [task["id"]])
                refusal = self.server.call_tool(tool, {**args, "dry_run": False},
                                                meta={"second-brain/approved": True})
                self.assertTrue(refusal["isError"])
                self.assertEqual(self.snapshot(), before)
        granted = self.call("task_manage", {**args, "dry_run": False, "owner_confirmed": True})
        self.assertFalse(granted["dryRun"])
        decision = state_store.read_state(self.root, "task", task["id"])["resolution"]
        self.assertEqual(decision["actor"], "ai")
        self.assertTrue(decision["ownerConfirmed"])

    def test_sourced_resolutions_never_infer_manual_authorship_or_confirmation(self) -> None:
        note = storage.create(self.root, "note", "Review", "The trial was cancelled.")
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        for tool, action in (("task_manage", "set_resolution"), ("task_manage", "close_with_cascade"),
                             ("plan_gantt", "close_with_cascade"), ("okr_manage", "close_with_cascade")):
            with self.subTest(tool=tool, action=action):
                task = self.call("task_manage", {"action": "create", "title": f"Trial {tool} {action}"})
                args = {"action": action, "id": task["id"], "resolution": "cancelled",
                        "reason": "No longer needed", "date": "2020-04-01"}
                if action == "close_with_cascade":
                    args["target_kind"] = "task"
                self.call(tool, args, expect_error=True)
                self.call(tool, {**args, "source": source, "revision": task["revision"]})
                decision = state_store.read_state(self.root, "task", task["id"])["resolution"]
                self.assertEqual(decision["actor"], "ai")
                self.assertFalse(decision["ownerConfirmed"])
