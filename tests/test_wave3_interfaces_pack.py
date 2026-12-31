"""Wave 3 tests for unified CLI/MCP projections, MCP schemas, HTTP param helpers, packaging, and examples."""

from __future__ import annotations

from argparse import ArgumentTypeError
import ast
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from examples import _scaffold
from second_brain.core import api as core_api, storage
from second_brain.interfaces import projections
from second_brain.interfaces.cli import (
    context_skills_cli,
    glossary_cli,
    runner,
    stdin_json,
)
from second_brain.interfaces.mcp import mcp_compact_metrics, mcp_plan_budgets, mcp_schemas
from second_brain.interfaces.web import guide_web, http_params
from second_brain.people import api as people_api
from second_brain.vault import api as vault_api, skills_manifest, vault_starter
from second_brain.work import api as work_api


ROOT = Path(__file__).resolve().parents[1]


class ProjectionsAndCliTests(unittest.TestCase):
    def test_field_contracts_and_camel_case_mapping(self) -> None:
        self.assertEqual(projections.GROUP_KINDS, tuple(core_api.GROUP_KINDS))
        self.assertEqual(projections.PLACEMENTS, tuple(people_api.PLACEMENTS))
        self.assertEqual(projections.DRAFT_STATUSES, tuple(core_api.DRAFT_STATUSES))
        self.assertEqual(projections.APPROVAL_MODES, tuple(core_api.APPROVAL_MODES))
        self.assertEqual(projections.TASK_DATE_FIELDS, ("due", "forecast", "completed"))
        self.assertEqual(projections.snake_to_camel("external_id"), "externalId")
        self.assertEqual(projections.PERSON_EDIT_WEB_FIELDS["externalId"], "external_id")
        self.assertEqual(projections.TEAM_EDIT_WEB_FIELDS["groupKind"], "group_kind")
        self.assertEqual(
            projections.extract_edit_fields({"name": "A", "ignored": 1}, ("name", "role")),
            {"name": "A"},
        )

    def test_record_list_write_receipt_and_read_lines_batch(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = core_api.initialize(Path(raw) / "vault")
            direction = core_api.create(root, "direction", "IT Projects", "Desc")
            dir_id = core_api.read_record(direction)["id"]
            note_path = core_api.create(root, "note", "Release Note", "Line A\nLine B", direction=dir_id)
            rec = core_api.read_record(note_path)

            listed = projections.list_cards(root, direction=dir_id, kind="note", match_raw="release", limit=10, offset=0)
            self.assertIsInstance(listed, dict)
            assert isinstance(listed, dict)
            self.assertEqual(len(listed["items"]), 1)
            self.assertEqual(listed["items"][0]["id"], rec["id"])

            receipt = projections.build_record_write_receipt(
                {**rec, "path": note_path.relative_to(root).as_posix(), "projectUpdates": {"warnings": ["w1"]}},
                include_revision=True,
                body_arg="Line A\r\nLine B",
            )
            self.assertTrue(receipt["bodyMatches"])
            self.assertEqual(receipt["warnings"], ["w1"])

            rel = note_path.relative_to(root).as_posix()
            batch = projections.read_lines_batch(
                root,
                [(rel, rec["body_start"], rec["body_start"], 0), ("Notes/missing.md", 1, 1, 0)],
                numbered=True,
            )
            self.assertEqual(batch["total"], 2)
            self.assertEqual(batch["errors"], 1)
            self.assertIn("Line A", batch["items"][0]["text"])
            self.assertIn("error", batch["items"][1])

    def test_call_vault_op_and_format_error(self) -> None:
        self.assertEqual(projections.call_vault_op(lambda x: x + 1, 2), 3)
        with self.assertRaises(ValueError):
            projections.call_vault_op(lambda: (_ for _ in ()).throw(vault_api.OpLogVisibilityError("hidden")))
        with self.assertRaises(OSError):
            projections.call_vault_op(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        self.assertEqual(projections.format_error(ValueError("test msg"), "ru"), "test msg")
        self.assertTrue(projections.format_error(ValueError(""), "en"))

    def test_delivery_metric_compaction_parity(self) -> None:
        sample = {
            "id": "m1",
            "title": "Latency",
            "target": 100,
            "weight": 0.5,
            "ownerKey": "result/r1",
            "measurement": {"value": 90, "date": "2026-11-20", "source": {"path": "Notes/a.md", "line": 4, "extra": 1}},
            "trend": [{"month": "2026-11", "value": 90, "source": {"path": "Notes/a.md", "line": 4}}],
        }
        mcp_out = mcp_compact_metrics.compact_delivery_metric(sample)
        cli_out = projections.compact_delivery_metric(sample, include_extra_keys=False, always_include_measurement=True)
        self.assertIn("source", mcp_out["measurement"])
        self.assertEqual(mcp_out["measurement"]["source"], {"path": "Notes/a.md", "line": 4})
        self.assertNotIn("source", cli_out["measurement"])
        self.assertNotIn("weight", cli_out)
        self.assertEqual(mcp_out["weight"], 0.5)

    def test_stdin_json_helpers_and_compact_json_subparser_defaults(self) -> None:
        self.assertEqual(glossary_cli._DEFAULT_FIELDS_HINT, stdin_json.DEFAULT_FIELDS_HINT)
        self.assertEqual(context_skills_cli._DEFAULT_FIELDS_HINT, stdin_json.DEFAULT_FIELDS_HINT)
        self.assertEqual(stdin_json.diff_limit_arg("1024"), 1024)
        with self.assertRaises(ArgumentTypeError):
            stdin_json.diff_limit_arg("0")
        with self.assertRaises(ArgumentTypeError):
            stdin_json.diff_limit_arg("70000")

        stderr_buf = io.StringIO()
        with patch("sys.stderr", stderr_buf):
            stdin_json.warn_pending_history({"appliedPendingHistory": True, "opId": "op-1", "warning": "pending"})
        self.assertIn("applied_pending_history", stderr_buf.getvalue())
        self.assertIn("op-1", stderr_buf.getvalue())

        with patch("sys.stdin", io.StringIO('{"a": 1, "a": 2}')):
            with self.assertRaisesRegex(ValueError, "invalid_fields"):
                stdin_json.read_stdin_json_object()
        with patch("sys.stdin", io.StringIO('{"a": NaN}')):
            with self.assertRaisesRegex(ValueError, "invalid_fields"):
                stdin_json.read_stdin_json_object()

        parser = runner.command_line()
        for argv in (
            ["--vault", "/tmp/v", "check"],
            ["--vault", "/tmp/v", "refresh-all"],
            ["--vault", "/tmp/v", "read", "Notes/a.md", "1", "2"],
            ["--vault", "/tmp/v", "offplan-gantt"],
            ["--vault", "/tmp/v", "map"],
            ["--vault", "/tmp/v", "plan-list"],
            ["--vault", "/tmp/v", "okr-list"],
            ["--vault", "/tmp/v", "glossary", "check"],
        ):
            parsed = parser.parse_args(argv)
            self.assertTrue(getattr(parsed, "_compact_json", False), argv)
        for argv in (
            ["--vault", "/tmp/v", "init"],
            ["--vault", "/tmp/v", "rebuild"],
            ["--vault", "/tmp/v", "overview"],
        ):
            parsed = parser.parse_args(argv)
            self.assertFalse(getattr(parsed, "_compact_json", False), argv)


class McpSchemasAndBudgetsTests(unittest.TestCase):
    def test_pick_id_reject_mismatch(self) -> None:
        self.assertEqual(mcp_schemas.pick_id({"draft_id": "d1"}, "draft_id", "id", reject_mismatch=True), "d1")
        self.assertEqual(
            mcp_schemas.pick_id({"draft_id": "d1", "id": "d1"}, "draft_id", "id", reject_mismatch=True),
            "d1",
        )
        with self.assertRaisesRegex(ValueError, "single draft"):
            mcp_schemas.pick_id(
                {"draft_id": "d1", "id": "d2"},
                "draft_id",
                "id",
                reject_mismatch=True,
                mismatch_message="Provide a single draft identifier via 'draft_id'.",
            )
        with self.assertRaises(ValueError):
            mcp_schemas.pick_id({}, "draft_id", "id", reject_mismatch=True)

    def test_mcp_schema_enums_and_read_actions_match_domains(self) -> None:
        tools = {tool["name"]: tool["inputSchema"]["properties"] for tool in mcp_schemas.tool_definitions()}
        self.assertEqual(tools["people_read"]["action"]["enum"], list(mcp_schemas.PEOPLE_READ_ACTIONS))
        self.assertEqual(tools["people_manage"]["group_kind"]["enum"], [*core_api.GROUP_KINDS, None])
        self.assertEqual(tools["people_read"]["placement"]["enum"], [*people_api.PLACEMENTS, "all"])
        self.assertEqual(tools["people_read"]["status"]["enum"], [*core_api.PERSON_STATUSES, "all"])
        self.assertEqual(tools["report_read"]["action"]["enum"], list(mcp_schemas.REPORT_READ_ACTIONS))
        self.assertEqual(tools["inbox_read"]["action"]["enum"], list(mcp_schemas.INBOX_READ_ACTIONS))
        self.assertEqual(tools["plan_read"]["action"]["enum"], list(mcp_schemas.PLAN_READ_ACTIONS))
        self.assertEqual(tools["okr_read"]["action"]["enum"], list(mcp_schemas.OKR_READ_ACTIONS))
        self.assertEqual(tools["vault_inspect"]["status"]["enum"], list(core_api.DRAFT_STATUSES))
        self.assertEqual(tools["draft_manage"]["approval_mode"]["enum"], list(core_api.APPROVAL_MODES))
        self.assertEqual(tools["task_manage"]["entry_kind"]["enum"], list(work_api.ENTRY_KINDS))
        self.assertEqual(
            set(tools["plan_read"]["history_offsets"]["properties"]),
            set(projections.TASK_DATE_FIELDS),
        )

    def test_unified_utf8_byte_budget_loop(self) -> None:
        rules = [{"direction": f"d{i}", "instructions": "x" * 200} for i in range(6)]
        res = mcp_plan_budgets.budget_inbox_rules(
            {"items": rules, "total": 6, "truncated": False},
            compact=False,
            max_chars=600,
            offset=0,
        )
        self.assertTrue(res["budgetTruncated"])
        self.assertTrue(res["truncated"])
        self.assertEqual(res["nextOffset"], len(res["items"]))
        self.assertLess(len(res["items"]), 6)

        paged = mcp_plan_budgets.budget_paged_list(
            {"items": [{"id": f"r{i}", "text": "y" * 200} for i in range(6)], "total": 6, "truncated": False},
            offset=0,
            max_chars=600,
        )
        self.assertTrue(paged["budgetTruncated"])
        self.assertEqual(paged["nextOffset"], len(paged["items"]))


class WebHttpParamsAndGuideTests(unittest.TestCase):
    def test_http_params_validators_and_status(self) -> None:
        http_params.validate_keys({"id": "1", "opt": "x"}, required=("id",), optional=("opt",))
        with self.assertRaises(ValueError):
            http_params.validate_keys({"id": "1", "extra": 2}, required=("id",), optional=("opt",))
        with self.assertRaises(ValueError):
            http_params.validate_keys({"opt": "x"}, required=("id",), optional=("opt",))

        self.assertEqual(http_params.parse_page_params({"limit": "25", "offset": "5"}), (25, 5))
        for bad in ({"limit": 0}, {"limit": 101}, {"offset": -1}, {"limit": True}, {"limit": "abc"}):
            with self.assertRaises(ValueError):
                http_params.parse_page_params(bad)

        self.assertEqual(http_params.parse_int_param({"n": "7"}, "n", 1), 7)
        self.assertIsNone(http_params.parse_optional_int_param({"n": ""}, "n"))
        self.assertTrue(http_params.parse_flag_param({"f": "1"}, "f"))
        with self.assertRaises(ValueError):
            http_params.parse_flag_param({"f": "2"}, "f")
        self.assertTrue(http_params.parse_bool_query({"x": "true"}, "x"))
        self.assertFalse(http_params.parse_bool_query({"x": "0"}, "x"))
        self.assertTrue(http_params.parse_bool_field({"flag": True}, "flag"))
        with self.assertRaises(ValueError):
            http_params.parse_bool_field({"flag": "yes"}, "flag")
        self.assertEqual(http_params.mutation_status({"appliedPendingHistory": True}), 202)
        self.assertEqual(http_params.mutation_status({"status": "applied_pending_history"}), 202)
        self.assertEqual(http_params.mutation_status({"ok": True}), 200)

    def test_guide_web_theme_color_and_shared_data_dir(self) -> None:
        html = guide_web.handbook("guide", "ru", "/guide?page=guide")
        self.assertIn('<meta name="theme-color" content="#fdfdfc">', html)
        self.assertNotIn("#f8f8f3", html)


class PackagingAndScaffoldTests(unittest.TestCase):
    def test_vault_starter_has_zero_internal_imports_and_instruction_helpers(self) -> None:
        tree = ast.parse((ROOT / "second_brain/vault/vault_starter.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("second_brain"), alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                self.assertFalse((node.module or "").startswith("second_brain"))

        self.assertTrue(vault_starter.agents_instructions_linked(b"Use .agents/skills and second-brain"))
        self.assertFalse(vault_starter.agents_instructions_linked(b"Custom instructions only"))
        self.assertTrue(vault_starter.claude_instructions_linked(b"Header\n@AGENTS.md\n"))
        self.assertEqual(
            vault_starter.append_instruction_block(b"Line1\r\n", b"A\nB\n"),
            b"Line1\r\n\r\n\r\nA\r\nB\r\n",
        )

    def test_build_skills_manifest_payload_and_resolve_shared_data_dir(self) -> None:
        payload, manifest_doc, manifest_bytes = skills_manifest.build_skills_manifest_payload(
            lambda rel: (ROOT / rel).read_bytes()
        )
        self.assertEqual(manifest_doc["schema_version"], 1)
        self.assertEqual(set(payload), set(manifest_doc["files"]))
        self.assertTrue(manifest_bytes.endswith(b"\n"))

        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw).resolve()
            found = vault_api.resolve_shared_data_dir(
                "nonexistent-subdir-xyz",
                local_candidates=(base / "missing",),
                markers=("missing.txt",),
                fallback=base / "fallback",
            )
            self.assertEqual(found, base / "fallback")
            with self.assertRaises(FileNotFoundError):
                vault_api.resolve_shared_data_dir(
                    "nonexistent-subdir-xyz",
                    local_candidates=(base / "missing",),
                    markers=("missing.txt",),
                )

    def test_examples_scaffold_atomic_and_citations(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            target = Path(raw) / "sample-vault"
            with _scaffold.atomic_vault(target) as (staged, resolved):
                root = core_api.initialize(staged)
                note, ref = _scaffold.create_cited_note(root, "Source", "Fact line")
                self.assertEqual(ref["quote"], "Fact line")
                self.assertEqual(
                    _scaffold.markdown_link("Label [x]", note, root),
                    storage.markdown_link("Label [x]", note, root),
                )
            self.assertTrue(resolved.is_dir())
            with self.assertRaises(FileExistsError):
                with _scaffold.atomic_vault(target):
                    pass

            failed_target = Path(raw) / "failed-vault"
            with self.assertRaises(RuntimeError):
                with _scaffold.atomic_vault(failed_target) as (staged, _):
                    core_api.initialize(staged)
                    raise RuntimeError("abort")
            self.assertFalse(failed_target.exists())


if __name__ == "__main__":
    unittest.main()
