"""Parity and regression tests for unified client_contract, LOCAL_TOOLS, policy limits, and inspectors."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any
from unittest import TestCase
from unittest.mock import patch

from second_brain.gateway import api, catalog, client_contract
from second_brain.interfaces.mcp import mcp_schemas, tool_registry

ROOT = Path(__file__).resolve().parents[1]
REV = "a" * 64


def _external_manifest(revision: str = REV) -> dict[str, Any]:
    return {
        "profile": "external",
        "revision": revision,
        "groups": [{"id": "obs", "concurrency": 2, "perMinute": 20, "unitsPerMinute": 40}],
        "sources": [{
            "id": "catalog",
            "group": "obs",
            "tools": [{"name": "list_items", "cost": 2, "timeout": 10, "maxWindow": 600, "maxRows": 50}],
        }],
    }


def _canonical_args(home: Path, env: str, *, revision: str = REV, extra: list[str] | None = None) -> list[str]:
    env_tokens = [f"--environment={env}"] if env.startswith("-") else ["--environment", env]
    return [*client_contract.SERVE_PREFIX, "--home", str(home), "--revision", revision, *env_tokens, *(extra or [])]


class GatewayContractParityTests(TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / "gw-home"
        self.project = self.base / "isolated-project"
        self.project.mkdir()
        self.fake_home = self.base / "user-home"
        self.fake_home.mkdir()
        api.publish(self.home, self.project, _external_manifest(), expected="")

    def _checks(self) -> dict[str, Any]:
        with patch.dict(os.environ, {"HOME": str(self.fake_home), "PATH": ""}, clear=False):
            return api.project_checks(self.home, self.project)

    def test_client_contract_has_zero_internal_imports(self) -> None:
        src = (ROOT / "second_brain" / "gateway" / "client_contract.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        internal: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "second_brain" or alias.name.startswith("second_brain."):
                        internal.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0 or (node.module and (node.module == "second_brain" or node.module.startswith("second_brain."))):
                    internal.append(f"level={node.level}:{node.module}")
        self.assertEqual(internal, [])

    def test_local_tools_synced_with_mcp_schemas_and_tool_registry(self) -> None:
        schema_tools = {t["name"] for t in mcp_schemas.tool_definitions()}
        handlers = tool_registry.build_tool_handlers(
            self.project,
            default_lang="en",
            effective_lang=lambda: "en",
            server_diagnostics=lambda: {},
            open_web=lambda _args: {},
        )
        registry_tools = set(handlers.keys())
        self.assertEqual(schema_tools, registry_tools)
        self.assertEqual(api.LOCAL_TOOLS, schema_tools)
        for required_tool in ("context_bundle", "ops_undo", "draft_manage"):
            self.assertIn(required_tool, api.LOCAL_TOOLS)

        # Current catalog validates for both live publication and stored reads.
        current_manifest = {
            "version": 2,
            "profile": "sample",
            "revision": REV,
            "groups": [],
            "sources": [],
            "local": {"modes": ["daily", "investigation"], "tools": sorted(api.LOCAL_TOOLS)},
        }
        catalog.validate(current_manifest)
        catalog.validate(current_manifest, stored=True)

        # Historical 21-tool and 23-tool catalogs stay inspectable only when stored=True.
        v1_tools = sorted(api.LOCAL_TOOLS - {"personalization_read", "personalization_manage", "context_bundle", "ops_undo", "draft_manage"})
        v2_tools = sorted(api.LOCAL_TOOLS - {"context_bundle", "ops_undo", "draft_manage"})
        for old_tools in (v1_tools, v2_tools):
            old_manifest = {
                **current_manifest,
                "local": {"modes": ["daily"], "tools": old_tools},
            }
            with self.assertRaisesRegex(ValueError, "^invalid_manifest$"):
                catalog.validate(old_manifest, stored=False)
            catalog.validate(old_manifest, stored=True)

    def test_policy_limits_and_regexes_exported_and_reused_by_gateway(self) -> None:
        self.assertEqual(api.POLICY_LIMITS["concurrency"], api.MAX_CONCURRENCY)
        self.assertEqual(api.POLICY_LIMITS["perMinute"], api.MAX_PER_MINUTE)
        self.assertEqual(api.POLICY_LIMITS["unitsPerMinute"], api.MAX_UNITS_PER_MINUTE)
        self.assertEqual(api.POLICY_LIMITS["cost"], api.MAX_COST)
        self.assertEqual(api.POLICY_LIMITS["timeout"], api.MAX_TIMEOUT_SECONDS)
        self.assertEqual(api.POLICY_LIMITS["maxWindow"], api.MAX_WINDOW_SECONDS)
        self.assertEqual(api.POLICY_LIMITS["maxRows"], api.MAX_ROWS)
        self.assertEqual(api.POLICY_LIMITS["maxQualifiedToolNameLen"], api.MAX_QUALIFIED_TOOL_NAME_LEN)
        self.assertEqual(api.IDENTIFIER_RE.pattern, catalog.IDENTIFIER_RE.pattern)
        self.assertEqual(api.TOOL_NAME_RE.pattern, catalog.TOOL_NAME_RE.pattern)
        self.assertEqual(api.ENV_ID_RE.pattern, client_contract.ENV_ID_RE.pattern)

        # Boundary checks in catalog.validate match exported limits exactly.
        max_manifest = {
            "profile": "external",
            "revision": REV,
            "groups": [{
                "id": "obs",
                "concurrency": api.MAX_CONCURRENCY,
                "perMinute": api.MAX_PER_MINUTE,
                "unitsPerMinute": api.MAX_UNITS_PER_MINUTE,
            }],
            "sources": [{
                "id": "s",
                "group": "obs",
                "tools": [{
                    "name": "t",
                    "cost": api.MAX_COST,
                    "timeout": api.MAX_TIMEOUT_SECONDS,
                    "maxWindow": api.MAX_WINDOW_SECONDS,
                    "maxRows": api.MAX_ROWS,
                }],
            }],
        }
        catalog.validate(max_manifest)
        for section, field, bad_val in (
            ("group", "concurrency", api.MAX_CONCURRENCY + 1),
            ("group", "perMinute", api.MAX_PER_MINUTE + 1),
            ("group", "unitsPerMinute", api.MAX_UNITS_PER_MINUTE + 1),
            ("tool", "cost", api.MAX_COST + 1),
            ("tool", "timeout", api.MAX_TIMEOUT_SECONDS + 1),
            ("tool", "maxWindow", api.MAX_WINDOW_SECONDS + 1),
            ("tool", "maxRows", api.MAX_ROWS + 1),
        ):
            mutated = json.loads(json.dumps(max_manifest))
            target = mutated["groups"][0] if section == "group" else mutated["sources"][0]["tools"][0]
            target[field] = bad_val
            with self.subTest(section=section, field=field), self.assertRaisesRegex(ValueError, "^invalid_manifest$"):
                catalog.validate(mutated)

        # Verify gateway/second_brain_gateway/{policy,policy_v2}.py reference api limits & regexes.
        policy_src = (ROOT / "gateway" / "second_brain_gateway" / "policy.py").read_text(encoding="utf-8")
        policy_v2_src = (ROOT / "gateway" / "second_brain_gateway" / "policy_v2.py").read_text(encoding="utf-8")
        for needle in ("api.ENV_ID_RE", "api.MAX_TIMEOUT_SECONDS", "api.MAX_QUALIFIED_TOOL_NAME_LEN", "api.MAX_UNITS"):
            self.assertIn(needle, policy_src)
        for needle in (
            "api.IDENTIFIER_RE", "api.TOOL_NAME_RE", "api.MAX_UNITS", "api.MAX_CONCURRENCY",
            "api.MAX_PER_MINUTE", "api.MAX_WINDOW_SECONDS", "api.MAX_ROWS", "api.MAX_TIMEOUT_SECONDS",
        ):
            self.assertIn(needle, policy_v2_src)

    def test_codex_strict_toml_validation_rejects_unsafe_sandbox_and_drift(self) -> None:
        codex_dir = self.project / ".codex"
        agents_dir = codex_dir / "agents"
        agents_dir.mkdir(parents=True)
        cfg = codex_dir / "config.toml"
        role_toml = agents_dir / "gateway-catalog.toml"

        def write_codex(toml_body: str, *, inline_extra: str = "") -> dict[str, Any]:
            role_toml.write_text(toml_body, encoding="utf-8")
            cfg.write_text(
                f'[mcp_servers.second-brain-gateway-catalog]\ncommand = "{sys.executable}"\n'
                f'args = {json.dumps(_canonical_args(self.home, "Catalog_TEST"))}\n'
                'enabled_tools = ["catalog__list_items"]\n'
                '[agents.gateway-catalog]\ndescription = "Catalog role"\n'
                'config_file = "agents/gateway-catalog.toml"\n'
                f'{inline_extra}',
                encoding="utf-8",
            )
            return self._checks()["clients"]["Codex"]

        # Valid explicit read-only / never and valid omitted defaults both pass as role_subagent.
        for valid_body in (
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\n',
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\n'
            'sandbox_mode = "read-only"\napproval_policy = "never"\n',
        ):
            ok = write_codex(valid_body)
            self.assertEqual(ok["status"], "gateway")
            self.assertEqual(ok["isolation"], "role_subagent")
            self.assertEqual(ok["warnings"], ["files_only", "shared_parent_permissions"])

        # Unsafe sandbox_mode, approval_policy, extra keys, missing/wrong name, blank strings must fail closed.
        for bad_body in (
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\nsandbox_mode = "danger-full-access"\n',
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\nsandbox_mode = "workspace-write"\n',
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\napproval_policy = "on-request"\n',
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\nextra = "bad"\n',
            'description = "Catalog role"\ndeveloper_instructions = "Use catalog."\n',
            'name = "wrong-name"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\n',
            'name = "gateway-catalog"\ndescription = "   "\ndeveloper_instructions = "Use catalog."\n',
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "   "\n',
        ):
            with self.subTest(bad_body=bad_body):
                bad = write_codex(bad_body)
                self.assertEqual(bad["status"], "unchecked")
                self.assertEqual(bad["isolation"], "none")
                self.assertIn("unprotected_main_window", bad["warnings"])

        # Sneaking sandbox_mode into [agents.gateway-catalog] inline table is also rejected.
        bad_inline = write_codex(
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\n',
            inline_extra='sandbox_mode = "danger-full-access"\n',
        )
        self.assertEqual(bad_inline["status"], "unchecked")
        self.assertEqual(bad_inline["isolation"], "none")

        # Pure inline role (no file) with danger-full-access is also rejected.
        role_toml.unlink()
        cfg.write_text(
            f'[mcp_servers.second-brain-gateway-catalog]\ncommand = "{sys.executable}"\n'
            f'args = {json.dumps(_canonical_args(self.home, "Catalog_TEST"))}\n'
            'enabled_tools = ["catalog__list_items"]\n'
            '[agents.gateway-catalog]\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\n'
            'sandbox_mode = "danger-full-access"\n',
            encoding="utf-8",
        )
        bad_inline_only = self._checks()["clients"]["Codex"]
        self.assertEqual(bad_inline_only["status"], "unchecked")
        self.assertEqual(bad_inline_only["isolation"], "none")

    def test_claude_strict_md_validation_allows_colon_and_rejects_defects(self) -> None:
        agents_dir = self.project / ".claude" / "agents"
        agents_dir.mkdir(parents=True)
        agent_md = agents_dir / "gateway-catalog.md"
        args_json = json.dumps(_canonical_args(self.home, "Catalog_TEST"))
        dis_json = json.dumps(list(api.CLAUDE_DISALLOWED_TOOLS))

        def write_md(*, tools: list[str], body: str = "Read only.\n", indent: str = "", dis: str = dis_json) -> dict[str, Any]:
            agent_md.write_text(
                "---\n"
                f"{indent}name: gateway-catalog\n"
                f'{indent}description: "Read catalog"\n'
                f"{indent}omitClaudeMd: true\n"
                f"{indent}tools: {json.dumps(tools)}\n"
                f"{indent}disallowedTools: {dis}\n"
                f"{indent}mcpServers:\n"
                f"{indent}  - second-brain-gateway-catalog:\n"
                f"{indent}      type: stdio\n"
                f"{indent}      command: {json.dumps(sys.executable)}\n"
                f"{indent}      args: {args_json}\n"
                f"---\n{body}",
                encoding="utf-8",
            )
            return self._checks()["clients"]["Claude Code"]

        # Unified TOOL_RE permits ":" in tool suffix consistently.
        ok = write_md(tools=["mcp__second-brain-gateway-catalog__grafana:query_logs"])
        self.assertEqual(ok["status"], "gateway")
        self.assertEqual(ok["isolation"], "isolated_subagent")

        # Indented top-level YAML, empty body, duplicate tools, and missing disallowed tools all fail closed.
        for label, kwargs in (
            ("indented_yaml", {"tools": ["mcp__second-brain-gateway-catalog__catalog__list_items"], "indent": "  "}),
            ("empty_body", {"tools": ["mcp__second-brain-gateway-catalog__catalog__list_items"], "body": "   \n"}),
            ("duplicate_tools", {"tools": ["mcp__second-brain-gateway-catalog__catalog__list_items"] * 2}),
            ("missing_disallowed", {
                "tools": ["mcp__second-brain-gateway-catalog__catalog__list_items"],
                "dis": json.dumps(list(api.CLAUDE_DISALLOWED_TOOLS[:-1])),
            }),
        ):
            with self.subTest(case=label):
                bad = write_md(**kwargs)  # type: ignore[arg-type]
                self.assertEqual(bad["status"], "unchecked")
                self.assertEqual(bad["isolation"], "none")
                self.assertIn("unprotected_main_window", bad["warnings"])

    def test_antigravity_shared_workspace_subagent_always_includes_shared_parent_permissions(self) -> None:
        agents = self.project / ".agents"
        (agents / "hooks").mkdir(parents=True)
        (agents / "subagents").mkdir(parents=True)
        server, agent, tools = "second-brain-gateway-catalog", "gateway-catalog", ["catalog__list_items"]
        (agents / "mcp_config.json").write_text(json.dumps({
            "mcpServers": {
                server: {
                    "command": sys.executable,
                    "args": _canonical_args(self.home, "Catalog_TEST"),
                    "enabledTools": tools,
                }
            }
        }), encoding="utf-8")
        (agents / "hooks" / f"{agent}.py").write_bytes(api.render_antigravity_hook(server, agent, tools))
        (agents / "subagents" / f"{agent}.json").write_text(json.dumps({"name": agent}), encoding="utf-8")
        (agents / "hooks.json").write_text(json.dumps({
            "hooks": {
                "PreToolUse": [{
                    "matcher": f"^(?:call_mcp_tool|mcp_{re.escape(server)}_.*)$",
                    "hooks": [{"type": "command", "command": f"{sys.executable} -I .agents/hooks/{agent}.py", "timeout": 5}],
                }]
            }
        }), encoding="utf-8")
        info = self._checks()["clients"]["Antigravity"]
        self.assertEqual(info["status"], "gateway")
        self.assertEqual(info["isolation"], "shared_workspace_subagent")
        self.assertEqual(info["warnings"], ["files_only", "shared_parent_permissions", "hook_fallback_risk"])

    def test_parse_canonical_serve_options_and_is_vault_root_edge_cases(self) -> None:
        ok, seen, env_id, reason = api.parse_canonical_serve_options([
            "--home", str(self.home), "--revision", REV, "--environment=-qa", "--session-units", "42",
        ])
        self.assertTrue(ok)
        self.assertEqual((env_id, reason, seen["--session-units"]), ("-qa", "", "42"))
        for bad_tokens in (
            ["--home", str(self.home), "--revision", REV, "--environment="],
            ["--home", "--revision", REV, "--environment", "qa"],
            ["--home", str(self.home), "--revision", "--environment", "--environment", "qa"],
            ["--home", str(self.home), "--revision", REV, "--environment", "--home"],
            ["--home", str(self.home), "--revision", REV, "--environment", "qa", "--session-units", "--home"],
            ["--home", str(self.home), "--revision", REV, "--environment", "qa", "--session-units", "-5"],
        ):
            parsed_ok, _, _, _ = api.parse_canonical_serve_options(bad_tokens)
            self.assertFalse(parsed_ok, msg=str(bad_tokens))

        dangling_vault = self.base / "dangling-vault"
        dangling_vault.mkdir()
        (dangling_vault / "Home.md").symlink_to(self.base / "nonexistent-home.md")
        (dangling_vault / "Settings").mkdir()
        self.assertTrue(api.is_vault_root(dangling_vault))
        self.assertFalse(api.is_vault_root(self.project))
