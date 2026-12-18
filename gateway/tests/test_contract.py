"""Contract captured from the pre-migration direct stdio server on synthetic data."""
from __future__ import annotations

import os
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from catalog_table import GUIDE, render
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from second_brain.core import api as core
from second_brain.interfaces.mcp.tool_registry import build_tool_handlers
from second_brain_gateway.effects import ACTIONS, classify, reviewed_catalog, requires_approval


ROOT = Path(__file__).resolve().parents[2]


class ContractTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_catalog_dispatcher_and_review_agree(self) -> None:
        with TemporaryDirectory() as folder:
            vault = core.initialize(Path(folder) / "notes", language="ru")
            config = StdioServerParameters(
                command=sys.executable,
                args=["-s", "-m", "second_brain.mcp_server", "--vault", str(vault)],
                env={"PYTHONPATH": str(ROOT), "PYTHONSAFEPATH": "1"},
            )
            async with stdio_client(config) as streams, ClientSession(*streams) as client:
                await client.initialize()
                live = [t.model_dump(mode="json", by_alias=True, exclude_none=True)
                        for t in (await client.list_tools()).tools]
                self.assertEqual(live, reviewed_catalog())
                guide = GUIDE.read_text(encoding="utf-8")
                self.assertEqual(render(guide, live), guide)
                handlers = build_tool_handlers(vault, default_lang=None, effective_lang=lambda: "ru",
                                               server_diagnostics=dict, open_web=dict)
                self.assertEqual(set(handlers), {t["name"] for t in live})
                self.assertEqual((len(handlers), len(ACTIONS), sum(map(len, ACTIONS.values()))), (23, 18, 189))
                for name, actions in ACTIONS.items():
                    for action in actions:
                        self.assertIn(classify(name, {"action": action}), ("read", "write"))
                self.assertEqual(len((await client.list_resources()).resources), 4)
                self.assertEqual(len((await client.list_resource_templates()).resourceTemplates), 5)
                self.assertEqual(len((await client.list_prompts()).prompts), 6)

    def test_plan_presentations_separate_reads_from_mutations(self) -> None:
        for tool in ("plan_read", "plan_gantt"):
            for action in ("metrics", "report", "outcomes"):
                self.assertEqual(classify(tool, {"action": action}), "read")
        for action in ("set_metric", "edit_report", "save_report", "set_outcome"):
            self.assertEqual(classify("plan_gantt", {"action": action}), "write")
            with self.assertRaises(ValueError):
                classify("plan_read", {"action": action})

    def test_period_selection_is_read_only_for_both_report_tools(self) -> None:
        schemas = {row["name"]: row["inputSchema"] for row in reviewed_catalog()}
        for name in ("report_read", "report_manage"):
            field = schemas[name]["properties"]["date_field"]
            self.assertEqual(field["default"], "event")
            self.assertEqual(field["enum"], ["event", "reported"])
            for clock in field["enum"]:
                self.assertEqual(classify(name, {"action": "period_events", "date_field": clock}), "read")

    def test_inbox_recovery_effects_do_not_depend_on_arguments(self) -> None:
        for action in ("history_sources", "history_preview", "history_receipt"):
            for name in ("inbox_read", "inbox_manage"):
                with self.subTest(name=name, action=action):
                    self.assertEqual(classify(name, {"action": action, "revision": "r", "apply": True}), "read")
        for action in ("history_apply", "history_undo", "retry"):
            with self.subTest(action=action):
                self.assertEqual(classify("inbox_manage", {"action": action, "apply": False}), "write")
                with self.assertRaises(ValueError):
                    classify("inbox_read", {"action": action})
                with self.assertRaises(ValueError):
                    classify("inbox_manage", {"action": action, "dry_run": True})

    def test_new_fields_or_unclassified_actions_fail_closed(self) -> None:
        for addition in ("action", "field"):
            catalog = deepcopy(reviewed_catalog())
            properties = next(t for t in catalog if t["name"] == "task_manage")["inputSchema"]["properties"]
            if addition == "action":
                properties["action"]["enum"].append("new")
            else:
                properties["replace"] = {"type": "boolean"}
            with patch("second_brain_gateway.effects.tool_definitions", return_value=catalog):
                with self.assertRaisesRegex(ValueError, "unreviewed_contract"):
                    reviewed_catalog()

    def test_distinguish_omission_false_null_and_explicit_write(self) -> None:
        for tool, action, field, value in (
            ("project_updates", "archive_history", "apply", "revision"),
            ("project_updates", "archive_history", "auto_archive", True),
            ("people_manage", "owner_context", "team", None),
            ("people_manage", "org_sync", "dry_run", False),
            ("report_manage", "templates", "body", ""),
            ("report_manage", "series", "title", ""),
            ("report_manage", "weekly_review", "save", True),
            ("task_manage", "readiness", "value", 0),
            ("task_manage", "scenario", "revision", "revision"),
            ("task_manage", "dependency", "predecessor", "id"),
            ("inbox_manage", "archive", "apply", True),
            ("vault_check", "check", "snapshot", "new"),
        ):
            with self.subTest(tool=tool, action=action, field=field):
                self.assertEqual(classify(tool, {"action": action}), "read")
                self.assertEqual(classify(tool, {"action": action, field: value}), "write")
        self.assertEqual(classify("inbox_read", {"action": "prepare_chunk"}), "write")
        self.assertEqual(classify("vault_check", {}), "read")
        self.assertEqual(classify("vault_inspect", {}), "read")
        for field in ("due", "forecast", "completed"):
            args = dict(action="schedule", value=None, field=field)
            self.assertEqual(classify("task_manage", args), "read")
            self.assertEqual(classify("task_manage", dict(args, revision="rev")), "write")
        for value in (None, False, [], {}, "unknown", ""):
            with self.assertRaises(ValueError):
                classify("task_manage", {"action": value})
        for tool in ("okr_manage", "task_manage", "plan_gantt"):
            args = dict(action="close_with_cascade", revision="rev", actor="manual", owner_confirmed=True)
            self.assertTrue(requires_approval(tool, args))
            self.assertEqual(classify(tool, dict(args, dry_run=True)), "read")
            self.assertEqual(classify(tool, args), "write")
