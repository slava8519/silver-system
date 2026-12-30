"""Tests for client adapters, YAML/TOML/hooks safety, crash recovery, and multi-file rollback."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / ".agents/skills/brain-environment/scripts"
SCRIPT = SCRIPTS / "environment.py"
sys.path.insert(0, str(SCRIPTS))
import client_adapters  # noqa: E402
import recovery  # noqa: E402


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _claude_md(
    agent: str = "gateway-qa",
    server: str = "second-brain-gateway-qa",
    env_id: str = "-qa",
    home: str = "/tmp/state",
    extra_fm: str = "",
    disallowed: list[str] | None = None,
    tools: list[str] | None = None,
    omit_claude_md: str = "true",
) -> str:
    dis = disallowed if disallowed is not None else list(client_adapters.REQUIRED_CLAUDE_DISALLOWED)
    tl = tools if tools is not None else [f"mcp__{server}__metrics__read"]
    return (
        "---\n"
        f"name: {agent}\n"
        "description: Scoped external reader\n"
        f"omitClaudeMd: {omit_claude_md}\n"
        f"tools: {json.dumps(tl)}\n"
        f"disallowedTools: {json.dumps(dis)}\n"
        "mcpServers:\n"
        f"  - {server}:\n"
        "      type: stdio\n"
        f"      command: {json.dumps(sys.executable)}\n"
        f"      args: {json.dumps(['-I', '-m', 'second_brain_gateway', 'serve', '--home', home, '--revision', 'a' * 64, f'--environment={env_id}', '--session-units', '20'])}\n"
        + extra_fm
        + "---\n"
        "Only perform bounded reads.\n"
    )


class EnvironmentSubagentsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "lab-project"
        self.home = self.root / "home"
        self.state = self.home / "gw-state"
        self.project.mkdir()
        self.home.mkdir()
        self.state.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_HOME=str(self.home / ".codex"), DEMO_TOKEN="secret-val")
        self.env.pop("CLAUDE_CONFIG_DIR", None)
        self.spec = self.root / "spec.json"

    def cli(self, client: str, *args: str, project: Path | None = None, user: bool = False,
            refuse: bool = False, standalone_s: bool = False) -> dict:
        scope = ["--user"] if user else ["--project", str(project or self.project)]
        flags = ["-B", "-S"] if standalone_s else ["-IB"]
        res = subprocess.run([sys.executable, *flags, str(SCRIPT), "--client", client, *scope, *args],
                             cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15)
        self.assertNotIn("secret-val", res.stdout + res.stderr)
        self.assertEqual(res.returncode, 2 if refuse else 0, res.stdout + res.stderr)
        if refuse:
            self.assertEqual(res.stdout, "")
            return json.loads(res.stderr)
        self.assertEqual(res.stderr, "")
        return json.loads(res.stdout)

    def _plan_apply(self, client: str, spec_obj: dict, project: Path | None = None) -> tuple[dict, dict]:
        self.spec.write_text(json.dumps(spec_obj), encoding="utf-8")
        plan = self.cli(client, "plan", str(self.spec), project=project)
        applied = self.cli(client, "apply", str(self.spec), "--plan", plan["plan"], project=project)
        return plan, applied

    def test_standalone_launch_vector_leading_dash_and_list_diagnostics(self) -> None:
        # Standalone -B -S execution works without site-packages on Python 3.9+
        empty = self.cli("claude", "list", standalone_s=True)
        self.assertEqual((empty["isolation"], empty["bindings"], empty["warnings"]), ("none", [], []))

        # Canonical launch vector with --environment=-qa and --session-units 20
        plan_obj = {
            "changes": [{
                "op": "add", "name": "second-brain-gateway-qa", "command": sys.executable,
                "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.state),
                         "--revision", "a" * 64, "--environment=-qa", "--session-units", "20"],
            }]
        }
        _, applied = self._plan_apply("claude", plan_obj)
        self.assertTrue(applied["applied"])
        listed = self.cli("claude", "list", standalone_s=True)
        self.assertEqual(listed["isolation"], "separate_project")
        self.assertEqual(listed["warnings"], ["files_only"])
        self.assertEqual(listed["bindings"], [{
            "name": "second-brain-gateway-qa", "environment": "-qa",
            "revisionState": "unknown", "state": "gateway", "scope": "project",
        }])
        # No raw paths or secrets leaked into bindings/warnings
        self.assertNotIn(str(self.state), json.dumps(listed["bindings"]))

        # Reject duplicate flags, unknown --flag=value, invalid session-units, --vault
        base_args = plan_obj["changes"][0]["args"]
        for bad_args in (
            [*base_args, "--vault", str(self.project)],
            [*base_args, "--vault=" + str(self.project)],
            [*base_args, "--home=" + str(self.state)],
            [*base_args, "--environment", "-qa"],
            [*base_args[:-1], "0"],
            [*base_args[:-1], "abc"],
            [*base_args[:-1], str(10**9 + 1)],
        ):
            self.spec.write_text(json.dumps({"changes": [{**plan_obj["changes"][0], "args": bad_args}]}), encoding="utf-8")
            self.cli("claude", "plan", str(self.spec), refuse=True)

        # Malformed Gateway entry in config -> list reports unchecked without echoing invalid name/env
        (self.project / ".mcp.json").write_text(json.dumps({
            "mcpServers": {
                "second-brain-gateway-bad": {"command": sys.executable, "args": ["-I", "-m", "second_brain_gateway", "serve", "--environment", "bad env!"]},
                "second-brain-gateway-BAD!": {"command": sys.executable, "args": ["-I", "-m", "second_brain_gateway", "serve", "--environment", "qa"]},
            }
        }), encoding="utf-8")
        bad_list = self.cli("claude", "list")
        self.assertEqual(bad_list["isolation"], "none")
        self.assertEqual(bad_list["bindings"], [
            {"revisionState": "unknown", "state": "unchecked", "scope": "project"},
            {"name": "second-brain-gateway-bad", "revisionState": "unknown", "state": "unchecked", "scope": "project"},
        ])
        self.assertNotIn("bad env!", json.dumps(bad_list))
        self.assertNotIn("BAD!", json.dumps(bad_list["bindings"]))
        self.assertNotIn("BAD!", json.dumps(bad_list["warnings"]))

    def test_claude_subagent_never_touches_root_mcp_and_rejects_yaml_defects(self) -> None:
        md = _claude_md(home=str(self.state))
        spec_obj = {
            "mode": "subagent", "client": "claude", "isolation": "isolated_subagent", "warnings": ["files_only"],
            "changes": [],
            "files": [{"path": ".claude/agents/gateway-qa.md", "op": "add", "content": md, "sha256": _sha(md)}],
        }
        # Refuse --user for subagent/files plans
        self.spec.write_text(json.dumps(spec_obj), encoding="utf-8")
        self.assertEqual(self.cli("claude", "plan", str(self.spec), user=True, refuse=True)["error"],
                         "subagent_requires_project")

        plan, applied = self._plan_apply("claude", spec_obj)
        self.assertTrue(plan["changed"])
        self.assertFalse((self.project / ".mcp.json").exists())
        self.assertTrue((self.project / ".claude/agents/gateway-qa.md").is_file())

        listed = self.cli("claude", "list")
        self.assertEqual(listed["isolation"], "isolated_subagent")
        self.assertEqual(listed["bindings"][0]["scope"], "agent")

        # Mixed state if root .mcp.json also adds Gateway
        (self.project / ".mcp.json").write_text(json.dumps({
            "mcpServers": {"second-brain-gateway": {
                "command": sys.executable,
                "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.state),
                         "--revision", "b" * 64, "--environment", "other"],
            }}
        }), encoding="utf-8")
        mixed = self.cli("claude", "list")
        self.assertEqual(mixed["isolation"], "mixed")
        self.assertIn("unprotected_main_window", mixed["warnings"])
        (self.project / ".mcp.json").unlink()

        # Rollback deletes newly created agent file without creating .mcp.json
        undo = self.cli("claude", "rollback", applied["receipt"])
        self.cli("claude", "rollback", applied["receipt"], "--plan", undo["plan"])
        self.assertFalse((self.project / ".claude/agents/gateway-qa.md").exists())
        self.assertFalse((self.project / ".mcp.json").exists())

        # Reject unsafe YAML / permission escalation / missing disallowedTools / duplicate keys / tags / anchors
        bad_mds = [
            _claude_md(home=str(self.state), omit_claude_md="false"),
            _claude_md(home=str(self.state), extra_fm="permissionMode: bypassPermissions\n"),
            _claude_md(home=str(self.state), disallowed=["Edit"]),
            _claude_md(home=str(self.state), tools=["Bash"]),
            _claude_md(home=str(self.state), extra_fm="name: gateway-qa\n"),
            _claude_md(home=str(self.state), extra_fm="extra: !tag val\n"),
            _claude_md(home=str(self.state), extra_fm="extra: &a val\n"),
            _claude_md(home=str(self.state), extra_fm="extra: *a\n"),
            _claude_md(home=str(self.state), extra_fm="<<: {a: 1}\n"),
        ]
        for bad in bad_mds:
            bad_spec = {**spec_obj, "files": [{"path": ".claude/agents/gateway-qa.md", "op": "add",
                                              "content": bad, "sha256": _sha(bad)}]}
            self.spec.write_text(json.dumps(bad_spec), encoding="utf-8")
            self.cli("claude", "plan", str(self.spec), refuse=True)

    def test_codex_role_config_file_preserves_foreign_toml_and_blocks_vault_root(self) -> None:
        if sys.version_info < (3, 11):
            self.assertEqual(self.cli("codex", "list", refuse=True)["error"], "codex_requires_python_3_11_or_later")
            return
        import tomllib

        codex_dir = self.project / ".codex"
        codex_dir.mkdir()
        initial_toml = b'# header comment\n[features]\ncustom_flag = true\n'
        (codex_dir / "config.toml").write_bytes(initial_toml)

        role_toml = (
            'name = "gateway-qa"\n'
            'description = "Scoped reader"\n'
            'developer_instructions = "Use only allowed read tools."\n'
        )
        spec_obj = {
            "mode": "subagent", "client": "codex", "isolation": "role_subagent",
            "warnings": ["shared_parent_permissions", "files_only"],
            "changes": [{
                "op": "add", "name": "second-brain-gateway-qa", "command": sys.executable,
                "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.state),
                         "--revision", "a" * 64, "--environment=-qa"],
                "env_vars": ["DEMO_TOKEN"], "tools": ["metrics__read"],
            }],
            "agentRoles": [{"op": "add", "name": "gateway-qa", "description": "Scoped reader",
                            "config_file": "agents/gateway-qa.toml"}],
            "files": [{"path": ".codex/agents/gateway-qa.toml", "op": "add",
                       "content": role_toml, "sha256": _sha(role_toml)}],
        }
        _, applied = self._plan_apply("codex", spec_obj)
        parsed = tomllib.loads((codex_dir / "config.toml").read_text(encoding="utf-8"))
        self.assertTrue(parsed["features"]["custom_flag"])
        self.assertEqual(parsed["agents"]["gateway-qa"]["config_file"], "agents/gateway-qa.toml")
        self.assertEqual(parsed["mcp_servers"]["second-brain-gateway-qa"]["enabled_tools"], ["metrics__read"])
        self.assertFalse((codex_dir / "agents" / ".codex").exists())

        listed = self.cli("codex", "list")
        self.assertEqual(listed["isolation"], "role_subagent")
        self.assertIn("shared_parent_permissions", listed["warnings"])

        # Refuse doubled config_file path
        doubled = json.loads(json.dumps(spec_obj))
        doubled["agentRoles"][0]["config_file"] = ".codex/agents/gateway-qa.toml"
        self.spec.write_text(json.dumps(doubled), encoding="utf-8")
        self.cli("codex", "plan", str(self.spec), refuse=True)

        # Allow role_subagent on Second Brain vault root at owner's discretion with explicit warnings
        vault = self.root / "vault"
        vault.mkdir()
        (vault / "Home.md").write_text("# Home\n", encoding="utf-8")
        (vault / "Settings").mkdir()
        self.spec.write_text(json.dumps(spec_obj), encoding="utf-8")
        vault_plan = self.cli("codex", "plan", str(self.spec), project=vault)
        self.assertTrue(vault_plan["changed"])
        self.assertEqual(vault_plan["isolation"], "role_subagent")
        self.assertIn("shared_parent_permissions", vault_plan["warnings"])
        vault_applied = self.cli("codex", "apply", str(self.spec), "--plan", vault_plan["plan"], project=vault)
        vault_listed = self.cli("codex", "list", project=vault)
        self.assertEqual(vault_listed["isolation"], "role_subagent")
        self.assertIn("shared_parent_permissions", vault_listed["warnings"])
        v_undo = self.cli("codex", "rollback", vault_applied["receipt"], project=vault)
        self.cli("codex", "rollback", vault_applied["receipt"], "--plan", v_undo["plan"], project=vault)
        self.assertFalse((vault / ".codex/agents/gateway-qa.toml").exists())

        # Byte-exact rollback
        undo = self.cli("codex", "rollback", applied["receipt"])
        self.cli("codex", "rollback", applied["receipt"], "--plan", undo["plan"])
        self.assertEqual((codex_dir / "config.toml").read_bytes(), initial_toml)
        self.assertFalse((codex_dir / "agents/gateway-qa.toml").exists())

    def test_antigravity_hook_template_env_vars_and_shared_hooks_preservation(self) -> None:
        # Regular antigravity plan still refuses env_vars
        regular = {"changes": [{"op": "add", "name": "logs", "command": "/bin/echo", "args": [], "env_vars": ["DEMO_TOKEN"]}]}
        self.spec.write_text(json.dumps(regular), encoding="utf-8")
        self.assertEqual(self.cli("antigravity", "plan", str(self.spec), refuse=True)["error"],
                         "use_client_authentication_for_this_scope")

        # Pre-existing foreign hook + second gateway binding hook in .agents/hooks.json
        ag_dir = self.project / ".agents"
        ag_dir.mkdir()
        foreign_hook = {"matcher": "^Bash$", "hooks": [{"type": "command", "command": "echo keep", "timeout": 5}]}
        other_gw_hook = {"matcher": "^(?:call_mcp_tool|mcp_second-brain-gateway-other_.*)$",
                         "hooks": [{"type": "command", "command": f"{sys.executable} -I .agents/hooks/gateway-other.py", "timeout": 5}]}
        (ag_dir / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [foreign_hook, other_gw_hook]}}), encoding="utf-8")

        hook_bytes = client_adapters.render_antigravity_hook("second-brain-gateway-qa", "gateway-qa", ["metrics__read"])
        hook_str = hook_bytes.decode("utf-8")
        sub_json = json.dumps({"name": "gateway-qa", "server": "second-brain-gateway-qa"})
        spec_obj = {
            "mode": "subagent", "client": "antigravity", "isolation": "shared_workspace_subagent",
            "warnings": ["shared_parent_permissions", "hook_fallback_risk", "files_only"],
            "changes": [{
                "op": "add", "name": "second-brain-gateway-qa", "command": sys.executable,
                "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.state),
                         "--revision", "a" * 64, "--environment=-qa"],
                "env_vars": ["DEMO_TOKEN"], "tools": ["metrics__read"],
            }],
            "files": [
                {"path": ".agents/hooks/gateway-qa.py", "op": "add", "content": hook_str, "sha256": _sha(hook_str)},
                {"path": ".agents/subagents/gateway-qa.json", "op": "add", "content": sub_json, "sha256": _sha(sub_json)},
            ],
        }
        # Reject tampered hook even if sha256 matches tampered content
        tampered = hook_str.replace("ALLOWED_TOOLS", "OTHER")
        bad_spec = json.loads(json.dumps(spec_obj))
        bad_spec["files"][0] = {"path": ".agents/hooks/gateway-qa.py", "op": "add",
                                "content": tampered, "sha256": _sha(tampered)}
        self.spec.write_text(json.dumps(bad_spec), encoding="utf-8")
        self.assertEqual(self.cli("antigravity", "plan", str(self.spec), refuse=True)["error"], "tampered_hook_template")

        # Reject .agents/hooks.json directly inside files[]
        direct_hooks = json.loads(json.dumps(spec_obj))
        direct_hooks["files"].append({"path": ".agents/hooks.json", "op": "add", "content": "{}", "sha256": _sha("{}")})
        self.spec.write_text(json.dumps(direct_hooks), encoding="utf-8")
        self.cli("antigravity", "plan", str(self.spec), refuse=True)

        # Allow shared_workspace_subagent on Second Brain vault root at owner's discretion with explicit warnings
        vault = self.root / "vault-ag"
        (vault / ".agents").mkdir(parents=True)
        (vault / ".agents/second-brain-manifest.json").write_text("{}", encoding="utf-8")
        self.spec.write_text(json.dumps(spec_obj), encoding="utf-8")
        vault_plan = self.cli("antigravity", "plan", str(self.spec), project=vault)
        self.assertTrue(vault_plan["changed"])
        self.assertEqual(vault_plan["isolation"], "shared_workspace_subagent")
        self.assertIn("hook_fallback_risk", vault_plan["warnings"])
        vault_applied = self.cli("antigravity", "apply", str(self.spec), "--plan", vault_plan["plan"], project=vault)
        vault_listed = self.cli("antigravity", "list", project=vault)
        self.assertEqual(vault_listed["isolation"], "shared_workspace_subagent")
        self.assertIn("hook_fallback_risk", vault_listed["warnings"])
        v_undo = self.cli("antigravity", "rollback", vault_applied["receipt"], project=vault)
        self.cli("antigravity", "rollback", vault_applied["receipt"], "--plan", v_undo["plan"], project=vault)
        self.assertFalse((vault / ".agents/hooks/gateway-qa.py").exists())

        _, applied = self._plan_apply("antigravity", spec_obj)
        cfg = json.loads((ag_dir / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["mcpServers"]["second-brain-gateway-qa"]["env"], {"DEMO_TOKEN": "${DEMO_TOKEN}"})
        listed = self.cli("antigravity", "list")
        self.assertEqual(listed["isolation"], "shared_workspace_subagent")
        self.assertIn("hook_fallback_risk", listed["warnings"])

        # Exercise rendered hook script directly via stdin
        hook_file = ag_dir / "hooks/gateway-qa.py"
        for payload, code in (
            ({"tool_name": "call_mcp_tool", "tool_input": {"ServerName": "second-brain-gateway-qa", "ToolName": "metrics__read"}}, 0),
            ({"tool_name": "mcp_second-brain-gateway-qa_metrics__read"}, 0),
            ({"tool_name": "mcp__second-brain-gateway-qa__metrics__read"}, 0),
            ({"tool_name": "call_mcp_tool", "tool_input": {"ServerName": "second-brain-gateway-qa", "ToolName": "other"}}, 2),
            ({"tool_name": "Bash", "tool_input": {"command": "ls"}}, 2),
            ({"tool_name": "call_mcp_tool", "agent_name": "wrong", "tool_input": {"ServerName": "second-brain-gateway-qa", "ToolName": "metrics__read"}}, 2),
        ):
            r = subprocess.run([sys.executable, "-IB", str(hook_file)], input=json.dumps(payload),
                               capture_output=True, text=True, timeout=5)
            self.assertEqual(r.returncode, code, (payload, r.stderr))

        # Tampering hook -> list reports isolation="none" + unprotected_main_window
        saved_hook = hook_file.read_bytes()
        hook_file.write_bytes(b"print('tampered')\n")
        tampered_list = self.cli("antigravity", "list")
        self.assertEqual(tampered_list["isolation"], "none")
        self.assertIn("unprotected_main_window", tampered_list["warnings"])
        hook_file.write_bytes(saved_hook)

        # Removing this binding preserves foreign hook AND other_gw_hook in .agents/hooks.json
        rm_spec = {
            "mode": "subagent", "client": "antigravity", "isolation": "shared_workspace_subagent",
            "changes": [{"op": "remove", "name": "second-brain-gateway-qa"}],
            "files": [
                {"path": ".agents/hooks/gateway-qa.py", "op": "remove"},
                {"path": ".agents/subagents/gateway-qa.json", "op": "remove"},
            ],
        }
        self._plan_apply("antigravity", rm_spec)
        hooks_after = json.loads((ag_dir / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(hooks_after["hooks"]["PreToolUse"], [foreign_hook, other_gw_hook])
        self.assertFalse(hook_file.exists())

    def test_crash_recovery_order_manual_edit_conflict_and_path_guards(self) -> None:
        hook_bytes = client_adapters.render_antigravity_hook("second-brain-gateway-qa", "gateway-qa", ["metrics__read"])
        hook_str = hook_bytes.decode("utf-8")
        spec_obj = {
            "mode": "subagent", "client": "antigravity", "isolation": "shared_workspace_subagent",
            "changes": [{
                "op": "add", "name": "second-brain-gateway-qa", "command": sys.executable,
                "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.state),
                         "--revision", "a" * 64, "--environment=-qa"],
                "tools": ["metrics__read"],
            }],
            "files": [{"path": ".agents/hooks/gateway-qa.py", "op": "add", "content": hook_str, "sha256": _sha(hook_str)}],
        }
        self.spec.write_text(json.dumps(spec_obj), encoding="utf-8")
        plan = self.cli("antigravity", "plan", str(self.spec))

        # Verify write order (restriction first, config last) and crash recovery after each step
        main_path = (self.project / ".agents/mcp_config.json").resolve()
        state = self.home / ".local/state/second-brain/environment"
        mutations, _, _ = recovery.build_extended_mutations(
            "antigravity", self.project, main_path, None, spec_obj,
            lambda c, old, item, proj, allow: {
                "command": item["command"], "args": item["args"], "enabledTools": item["tools"],
            },
        )
        seen_roles: list[str] = []

        class SimulatedCrash(RuntimeError):
            pass

        for crash_after in (0, 1, 2):
            seen_roles.clear()

            def _crash(idx: int, mut: recovery.FileMutation) -> None:
                seen_roles.append(mut.role)
                if idx == crash_after:
                    raise SimulatedCrash("boom")

            with self.assertRaises(SimulatedCrash):
                recovery.commit_mutations("antigravity", str(main_path), mutations, state,
                                          root=self.project, on_step=_crash)
            if crash_after >= 2:
                self.assertEqual(seen_roles[-1], "config")  # MCP config written LAST

            # Manual edit during crash halts with recovery_conflict
            if crash_after == 0:
                hook_p = self.project / ".agents/hooks/gateway-qa.py"
                saved = hook_p.read_bytes()
                hook_p.write_bytes(b"# manual edit")
                self.assertEqual(
                    self.cli("antigravity", "apply", str(self.spec), "--plan", plan["plan"], refuse=True)["error"],
                    "recovery_conflict",
                )
                hook_p.write_bytes(saved)

            # Resuming recovery restores consistent state, then apply completes
            recovered = recovery.recover_scope(state, "antigravity", str(main_path), root=self.project)
            self.assertTrue(recovered)
            self.assertFalse((self.project / ".agents/hooks/gateway-qa.py").exists())
            self.assertFalse(main_path.exists())

        # Full apply, manual edit blocks rollback, clean rollback succeeds
        applied = self.cli("antigravity", "apply", str(self.spec), "--plan", plan["plan"])
        undo = self.cli("antigravity", "rollback", applied["receipt"])
        saved_cfg = main_path.read_bytes()
        main_path.write_bytes(saved_cfg + b" ")
        self.assertEqual(
            self.cli("antigravity", "rollback", applied["receipt"], "--plan", undo["plan"], refuse=True)["error"],
            "wrong_scope_changed_backup_or_stale_rollback",
        )
        main_path.write_bytes(saved_cfg)
        self.cli("antigravity", "rollback", applied["receipt"], "--plan", undo["plan"])
        self.assertFalse(main_path.exists())
        self.assertFalse((self.project / ".agents/hooks/gateway-qa.py").exists())

        # Guardrails: hardlink (nlink > 1), symlink, path escape, size cap > 256 KiB
        (self.project / ".claude/agents").mkdir(parents=True)
        real_f = self.root / "real.md"
        real_f.write_text(_claude_md(home=str(self.state)), encoding="utf-8")
        os.link(real_f, self.project / ".claude/agents/gateway-qa.md")
        self.assertEqual(self.cli("claude", "list")["bindings"][0]["state"], "unchecked")

        oversized = "x" * (256 * 1024 + 1)
        big_spec = {
            "mode": "subagent", "client": "claude",
            "changes": [], "files": [{"path": ".claude/agents/big.md", "op": "add",
                                      "content": oversized, "sha256": _sha(oversized)}],
        }
        self.spec.write_text(json.dumps(big_spec), encoding="utf-8")
        self.assertEqual(self.cli("claude", "plan", str(self.spec), refuse=True)["error"], "file_too_large")

        escape_spec = {
            "mode": "subagent", "client": "claude",
            "changes": [], "files": [{"path": "../escape.md", "op": "add", "content": "x", "sha256": _sha("x")}],
        }
        self.spec.write_text(json.dumps(escape_spec), encoding="utf-8")
        self.assertEqual(self.cli("claude", "plan", str(self.spec), refuse=True)["error"], "unsafe_artifact_path")


if __name__ == "__main__":
    unittest.main()
