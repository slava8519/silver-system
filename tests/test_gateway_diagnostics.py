"""Unit tests for Gateway client diagnostics, parsers, isolation checks, and user-bin detection."""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest import TestCase
from unittest.mock import patch

from second_brain.gateway import api, client_inspect, client_parsers

REV = "a" * 64
ALT_REV = "b" * 64
CLAUDE_DISALLOWED = [
    "Bash", "Edit", "Write", "MultiEdit", "Read", "Glob", "Grep",
    "WebFetch", "WebSearch", "NotebookEdit", "Agent", "Task",
]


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
    return ["-I", "-m", "second_brain_gateway", "serve", "--home", str(home), "--revision", revision, *env_tokens, *(extra or [])]


class GatewayDiagnosticsTests(TestCase):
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

    def _checks(self, path_env: str = "") -> dict[str, Any]:
        with patch.dict(os.environ, {"HOME": str(self.fake_home), "PATH": path_env}, clear=False):
            return api.project_checks(self.home, self.project)

    def test_found_in_user_bin_and_on_path_without_executing(self) -> None:
        empty = self._checks()
        self.assertFalse(empty["onPath"])
        self.assertFalse(empty["foundInUserBin"])
        user_bin = self.fake_home / ".local" / "bin"
        user_bin.mkdir(parents=True)
        marker = self.base / "executed.marker"
        candidate = user_bin / "second-brain-gateway"
        candidate.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 99\n", encoding="utf-8")
        candidate.chmod(0o644)
        self.assertFalse(self._checks()["foundInUserBin"])
        candidate.chmod(0o755)
        res = self._checks()
        self.assertFalse(res["onPath"])
        self.assertTrue(res["foundInUserBin"])
        self.assertFalse(marker.exists())
        real_bin = self.base / "uv-tool" / "second-brain-gateway"
        real_bin.parent.mkdir()
        real_bin.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
        real_bin.chmod(0o755)
        candidate.unlink()
        candidate.symlink_to(real_bin)
        self.assertTrue(self._checks()["foundInUserBin"])
        self.assertTrue(self._checks(path_env=str(real_bin.parent))["onPath"])
        self.assertFalse(marker.exists())

    def test_multi_env_bindings_negative_flag_and_native_binary(self) -> None:
        mcp = self.project / ".mcp.json"
        mcp.write_text(json.dumps({
            "mcpServers": {
                "second-brain-gateway-qa": {
                    "command": sys.executable,
                    "args": _canonical_args(self.home, "-qa", extra=["--session-units", "20"]),
                },
                "second-brain-gateway-catalog-prod": {
                    "command": "/usr/local/bin/second-brain-gateway",
                    "args": ["serve", "--home", str(self.home), "--revision", REV, "--environment", "Catalog_PROD"],
                },
                "second-brain-gateway-disabled": {
                    "disabled": True,
                    "command": sys.executable,
                    "args": _canonical_args(self.home, "Catalog_PROD"),
                },
            }
        }), encoding="utf-8")
        res = self._checks()
        self.assertEqual(res["project"]["Claude Code"], "gateway")
        info = res["clients"]["Claude Code"]
        self.assertEqual(info["status"], "gateway")
        self.assertEqual(info["isolation"], "separate_project")
        self.assertEqual(info["verification"], "files_only")
        self.assertEqual(info["warnings"], ["files_only"])
        self.assertEqual(info["bindings"], [
            {"name": "second-brain-gateway-qa", "environment": "-qa", "revisionState": "match", "state": "gateway", "scope": "project"},
            {"name": "second-brain-gateway-catalog-prod", "environment": "Catalog_PROD", "revisionState": "match", "state": "gateway", "scope": "project"},
        ])
        mcp.write_text(json.dumps({
            "mcpServers": {
                "second-brain-gateway-a": {"command": sys.executable, "args": _canonical_args(self.home, "Catalog_PROD")},
                "second-brain-gateway-b": {"command": sys.executable, "args": _canonical_args(self.home, "Catalog_PROD")},
            }
        }), encoding="utf-8")
        dup = self._checks()["clients"]["Claude Code"]
        self.assertEqual(dup["status"], "unchecked")
        self.assertTrue(all(b["state"] == "unchecked" for b in dup["bindings"]))

    def test_strict_launch_rejects_foreign_home_bad_args_and_never_opens_foreign_db(self) -> None:
        foreign_home = self.base / "foreign-home"
        secret_name = "secret-env!"
        mcp = self.project / ".mcp.json"
        cases = [
            ("custom-name", sys.executable, _canonical_args(self.home, "demo"), False, True),
            ("second-brain-gateway-Bad!", sys.executable, _canonical_args(self.home, "demo"), False, True),
            ("second-brain-gateway", sys.executable, _canonical_args(self.home, secret_name), True, False),
            ("second-brain-gateway", sys.executable, _canonical_args(foreign_home, "demo"), True, True),
            ("second-brain-gateway", sys.executable, _canonical_args(self.home, "demo", extra=["--session-units", "0"]), True, True),
            ("second-brain-gateway", sys.executable, _canonical_args(self.home, "demo", extra=["--session-units", "1000000001"]), True, True),
            ("second-brain-gateway", sys.executable, _canonical_args(self.home, "demo", extra=["--unknown=1"]), True, True),
            ("second-brain-gateway", sys.executable, ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.home), "--revision", REV, "--environment", "-qa"], True, False),
            ("second-brain-gateway", sys.executable, ["-m", "second_brain_gateway", "serve", "--home", str(self.home), "--revision", REV, "--environment", "demo"], True, True),
        ]
        for srv, cmd, args, expect_name, expect_env in cases:
            mcp.write_text(json.dumps({"mcpServers": {srv: {"command": cmd, "args": args}}}), encoding="utf-8")
            res = self._checks()
            info = res["clients"]["Claude Code"]
            self.assertEqual(info["status"], "unchecked", msg=f"Failed for {srv} {args}")
            self.assertEqual(len(info["bindings"]), 1)
            b = info["bindings"][0]
            self.assertEqual(b["state"], "unchecked")
            self.assertEqual(b["revisionState"], "unknown")
            self.assertEqual("name" in b, expect_name)
            self.assertEqual("environment" in b, expect_env)
            self.assertNotIn(secret_name, json.dumps(res))
            self.assertNotIn("foreign-home", json.dumps(res))
            self.assertFalse(foreign_home.exists())

    def test_status_priority_stale_and_unknown_active_revision(self) -> None:
        mcp = self.project / ".mcp.json"
        mcp.write_text(json.dumps({
            "mcpServers": {
                "second-brain-gateway": {"command": sys.executable, "args": _canonical_args(self.home, "demo", revision=ALT_REV)},
                "second-brain-gateway-bad": {"command": "python", "args": ["--revision", REV]},
            }
        }), encoding="utf-8")
        self.assertEqual(self._checks()["clients"]["Claude Code"]["status"], "stale")
        mcp.write_text(json.dumps({
            "mcpServers": {
                "second-brain-gateway": {"command": sys.executable, "args": _canonical_args(self.home, "demo", revision=REV)},
            }
        }), encoding="utf-8")
        empty_home = self.base / "unpublished-home"
        empty_home.mkdir()
        res = api.project_checks(empty_home, self.project)
        info = res["clients"]["Claude Code"]
        self.assertEqual(info["status"], "unchecked")
        self.assertEqual(info["bindings"][0]["revisionState"], "unknown")

    def test_duplicate_keys_limits_hardlinks_and_symlinks(self) -> None:
        mcp = self.project / ".mcp.json"
        mcp.write_text(
            '{"mcpServers":{"second-brain-gateway":{"command":"' + sys.executable + '","args":[]},'
            '"second-brain-gateway":{"command":"' + sys.executable + '","args":[]}}}',
            encoding="utf-8",
        )
        self.assertEqual(self._checks()["project"]["Claude Code"], "unchecked")
        mcp.write_text(json.dumps({"mcpServers": {"second-brain-gateway": {"command": sys.executable, "args": _canonical_args(self.home, "demo")}}}), encoding="utf-8")
        hardlink = self.base / "hardlink.json"
        os.link(mcp, hardlink)
        self.assertEqual(self._checks()["project"]["Claude Code"], "unchecked")
        hardlink.unlink()
        mcp.write_text(" " * (1024 * 1024 + 5), encoding="utf-8")
        self.assertEqual(self._checks()["project"]["Claude Code"], "unchecked")
        mcp.unlink()
        agents_dir = self.project / ".claude" / "agents"
        agents_dir.mkdir(parents=True)
        for i in range(65):
            (agents_dir / f"other-{i}.md").write_text("---\nname: x\n---\n", encoding="utf-8")
        self.assertEqual(self._checks()["project"]["Claude Code"], "unchecked")

    def test_codex_role_subagent_and_toml_duplicate_keys(self) -> None:
        codex_dir = self.project / ".codex"
        agents_dir = codex_dir / "agents"
        agents_dir.mkdir(parents=True)
        (agents_dir / "gateway-catalog.toml").write_text(
            'name = "gateway-catalog"\ndescription = "Catalog role"\ndeveloper_instructions = "Use catalog."\n',
            encoding="utf-8",
        )
        cfg = codex_dir / "config.toml"
        cfg.write_text(
            f'[mcp_servers.second-brain-gateway-catalog]\ncommand = "{sys.executable}"\n'
            f'args = {json.dumps(_canonical_args(self.home, "Catalog_TEST"))}\n'
            'env_vars = ["OBS_TOKEN"]\nenabled_tools = ["catalog__list_items"]\n'
            '[agents.gateway-catalog]\ndescription = "Catalog role"\nconfig_file = "agents/gateway-catalog.toml"\n',
            encoding="utf-8",
        )
        res = self._checks()["clients"]["Codex"]
        self.assertEqual(res["status"], "gateway")
        self.assertEqual(res["isolation"], "role_subagent")
        self.assertEqual(res["warnings"], ["files_only", "shared_parent_permissions"])
        cfg.write_text(
            cfg.read_text(encoding="utf-8").replace('agents/gateway-catalog.toml', '.codex/agents/gateway-catalog.toml'),
            encoding="utf-8",
        )
        bad = self._checks()["clients"]["Codex"]
        self.assertEqual(bad["status"], "unchecked")
        self.assertEqual(bad["isolation"], "none")
        dup_toml = '[a]\nx = 1\nx = 2\n'
        with self.assertRaises(ValueError):
            client_parsers.parse_toml_strict(dup_toml)
        real_import = importlib.import_module
        with patch.object(importlib, "import_module", side_effect=lambda n, p=None: (_ for _ in ()).throw(ImportError()) if n == "tomllib" else real_import(n, p)):
            with self.assertRaises(ValueError):
                client_parsers.parse_toml_strict(dup_toml)

    def test_claude_subagent_valid_defects_and_mixed(self) -> None:
        agents_dir = self.project / ".claude" / "agents"
        agents_dir.mkdir(parents=True)
        agent_md = agents_dir / "gateway-catalog.md"

        def write_agent(extra_frontmatter: str = "", omit_flag: str = "true", disallowed: list[str] | None = None, tools: list[str] | None = None) -> None:
            dis = json.dumps(CLAUDE_DISALLOWED if disallowed is None else disallowed)
            tls = json.dumps(["mcp__second-brain-gateway-catalog__catalog__list_items"] if tools is None else tools)
            args_yaml = "\n".join(f"          - {json.dumps(a)}" for a in _canonical_args(self.home, "Catalog_TEST"))
            agent_md.write_text(
                "---\n"
                "name: gateway-catalog\n"
                'description: "Read catalog"\n'
                f"omitClaudeMd: {omit_flag}\n"
                f"tools: {tls}\n"
                f"disallowedTools: {dis}\n"
                f"{extra_frontmatter}"
                "mcpServers:\n"
                "  - second-brain-gateway-catalog:\n"
                "      type: stdio\n"
                f"      command: {json.dumps(sys.executable)}\n"
                "      args:\n"
                f"{args_yaml}\n"
                "      env:\n"
                '        OBS_TOKEN: "${OBS_TOKEN}"\n'
                "---\nRead only.\n",
                encoding="utf-8",
            )

        write_agent()
        ok = self._checks()["clients"]["Claude Code"]
        self.assertEqual(ok["status"], "gateway")
        self.assertEqual(ok["isolation"], "isolated_subagent")
        self.assertEqual(ok["warnings"], ["files_only"])
        self.assertEqual(ok["bindings"][0]["scope"], "agent")
        for kwargs in (
            {"omit_flag": "false"},
            {"disallowed": CLAUDE_DISALLOWED[:-1]},
            {"tools": ["mcp__second-brain-gateway-catalog__catalog__list_items", "Bash"]},
            {"extra_frontmatter": "permissionMode: bypassPermissions\n"},
        ):
            write_agent(**kwargs)  # type: ignore[arg-type]
            bad = self._checks()["clients"]["Claude Code"]
            self.assertEqual(bad["status"], "unchecked")
            self.assertEqual(bad["isolation"], "none")
            self.assertIn("unprotected_main_window", bad["warnings"])
        write_agent()
        (self.project / ".mcp.json").write_text(json.dumps({
            "mcpServers": {"second-brain-gateway-prod": {"command": sys.executable, "args": _canonical_args(self.home, "Catalog_PROD")}}
        }), encoding="utf-8")
        mixed = self._checks()["clients"]["Claude Code"]
        self.assertEqual(mixed["status"], "gateway")
        self.assertEqual(mixed["isolation"], "mixed")
        self.assertIn("unprotected_main_window", mixed["warnings"])

    def test_yaml_parser_rejects_tags_anchors_merge_and_duplicates(self) -> None:
        for bad_yaml in (
            "---\nname: a\nname: b\n---\n",
            "---\nname: !!python/object/apply:os.system ['id']\n---\n",
            "---\na: &anchor val\nb: *anchor\n---\n",
            "---\n<<: {a: 1}\n---\n",
            "---\n\tname: bad\n---\n",
        ):
            with self.assertRaises(ValueError):
                client_parsers.parse_yaml_frontmatter(bad_yaml)

    def test_antigravity_hook_verification_tampering_and_hook_execution(self) -> None:
        agents = self.project / ".agents"
        hooks_dir = agents / "hooks"
        sub_dir = agents / "subagents"
        skills_dir = agents / "skills" / "brain-gateway"
        hooks_dir.mkdir(parents=True)
        sub_dir.mkdir(parents=True)
        skills_dir.mkdir(parents=True)
        (skills_dir / "SKILL.md").write_text("# skill\n", encoding="utf-8")
        server = "second-brain-gateway-catalog"
        agent = "gateway-catalog"
        tools = ["catalog__list_items"]
        (agents / "mcp_config.json").write_text(json.dumps({
            "mcpServers": {
                server: {
                    "command": sys.executable,
                    "args": _canonical_args(self.home, "Catalog_TEST"),
                    "enabledTools": tools,
                    "env": {"OBS_TOKEN": "${OBS_TOKEN}"},
                }
            }
        }), encoding="utf-8")
        hook_bytes = client_inspect.render_antigravity_hook(server, agent, tools)
        hook_file = hooks_dir / f"{agent}.py"
        hook_file.write_bytes(hook_bytes)
        (sub_dir / f"{agent}.json").write_text(json.dumps({"name": agent}), encoding="utf-8")
        (agents / "hooks.json").write_text(json.dumps({
            "hooks": {
                "PreToolUse": [
                    {"matcher": "^foreign$", "hooks": [{"type": "command", "command": "/bin/true"}]},
                    {"matcher": f"^(?:call_mcp_tool|mcp_{re.escape(server)}_.*)$", "hooks": [{"type": "command", "command": f"{sys.executable} -I .agents/hooks/{agent}.py", "timeout": 5}]},
                ]
            }
        }), encoding="utf-8")
        ok = self._checks()["clients"]["Antigravity"]
        self.assertEqual(ok["status"], "gateway")
        self.assertEqual(ok["isolation"], "shared_workspace_subagent")
        self.assertEqual(ok["warnings"], ["files_only", "shared_parent_permissions", "hook_fallback_risk"])
        for payload, exp_rc in (
            ({"tool_name": "call_mcp_tool", "tool_input": {"ServerName": server, "ToolName": "catalog__list_items"}, "agent_name": agent}, 0),
            ({"tool_name": f"mcp_{server}_catalog__list_items"}, 0),
            ({"tool_name": f"mcp__{server}__catalog__list_items"}, 0),
            ({"tool_name": "call_mcp_tool", "tool_input": {"ServerName": server, "ToolName": "other_tool"}}, 2),
            ({"tool_name": "call_mcp_tool", "tool_input": {"ServerName": server, "ToolName": "catalog__list_items"}, "agent_name": "wrong"}, 2),
            ({"tool_name": "Bash", "tool_input": {"command": "secret_arg_do_not_echo"}}, 2),
            ("not-json", 2),
        ):
            stdin_data = payload if isinstance(payload, str) else json.dumps(payload)
            proc = subprocess.run([sys.executable, "-I", str(hook_file)], input=stdin_data, text=True, capture_output=True)
            self.assertEqual(proc.returncode, exp_rc, msg=f"payload={payload}")
            if exp_rc == 2:
                self.assertEqual(json.loads(proc.stderr), {"decision": "deny", "reason": "gateway_hook_denied"})
                self.assertNotIn("secret_arg_do_not_echo", proc.stdout + proc.stderr)
        hook_file.write_bytes(hook_bytes + b"# tampered\n")
        tampered = self._checks()["clients"]["Antigravity"]
        self.assertEqual(tampered["isolation"], "none")
        self.assertIn("unprotected_main_window", tampered["warnings"])
        hook_file.unlink()
        missing = self._checks()["clients"]["Antigravity"]
        self.assertEqual(missing["isolation"], "none")
        self.assertIn("unprotected_main_window", missing["warnings"])

    def test_vault_root_root_gateway_reports_isolation_none(self) -> None:
        (self.project / "Home.md").write_text("# Home\n", encoding="utf-8")
        (self.project / "Settings").mkdir()
        (self.project / ".mcp.json").write_text(json.dumps({
            "mcpServers": {"second-brain-gateway": {"command": sys.executable, "args": _canonical_args(self.home, "Catalog_TEST")}}
        }), encoding="utf-8")
        info = self._checks()["clients"]["Claude Code"]
        self.assertEqual(info["status"], "gateway")
        self.assertEqual(info["isolation"], "none")
        self.assertIn("unprotected_main_window", info["warnings"])
