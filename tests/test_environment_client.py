"""Exercise the installed-style CLI with temporary home, project and client state."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / ".agents/skills/brain-environment/scripts/environment.py"
PRIVATE = "synthetic-private-value-672"
LOGS = {"op": "add", "name": "logs", "url": "https://example.test/mcp"}


class EnvironmentClientTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "Test project"
        self.home = self.root / "home"
        self.project.mkdir()
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_HOME=str(self.home / ".codex"), LOG_TOKEN=PRIVATE)
        self.env.pop("CLAUDE_CONFIG_DIR", None)
        self.spec = self.root / "spec.json"
        self.client = "claude"
        self.user = False

    def cli(self, *arguments: str, refuse: bool = False) -> dict:
        scope = ["--user"] if self.user else ["--project", str(self.project)]
        result = subprocess.run([sys.executable, "-IB", str(SCRIPT), "--client", self.client, *scope, *arguments],
                                cwd=self.project, env=self.env, capture_output=True, text=True, timeout=10)
        output = result.stdout + result.stderr
        self.assertNotIn(PRIVATE, output)
        self.assertNotIn("https://example.test", output)
        self.assertEqual(result.returncode, 2 if refuse else 0, output)
        if refuse:
            self.assertEqual(result.stdout, "")
            self.assertIn("error", json.loads(result.stderr))
            return json.loads(result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def configure(self, *changes: dict) -> None:
        self.spec.write_text(json.dumps({"changes": changes}), encoding="utf-8")

    def apply(self, *changes: dict) -> dict:
        self.configure(*changes)
        plan = self.cli("plan", str(self.spec))
        self.assertFalse(plan["applied"])
        self.assertRegex(plan["plan"], "^[0-9a-f]{64}$")
        result = self.cli("apply", str(self.spec), "--plan", plan["plan"])
        self.assertEqual(result["applied"], plan["changed"])
        return result

    def gateway(self, vault: Path, *, profile: str = "daily", revision: str = "d" * 64) -> dict:
        return dict(op="add", name="second-brain-gateway", command=sys.executable,
                    args=["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.home / "state"),
                          "--environment", profile, "--revision", revision, "--vault", str(vault)])

    def test_user_antigravity_selects_existing_config_and_refuses_ambiguity(self) -> None:
        self.user, self.client = True, "antigravity"
        default = Path(self.cli("list")["config"])
        alternative = self.home / ".gemini/antigravity/mcp_config.json"
        alternative.parent.mkdir(parents=True)
        alternative.write_text("{}", encoding="utf-8")
        self.assertEqual(self.cli("list")["config"], str(alternative))
        default.parent.mkdir(parents=True)
        default.write_text("{}", encoding="utf-8")
        self.assertEqual(self.cli("list", refuse=True)["error"], "ambiguous_antigravity_config")

    def test_switch_recognizes_isolated_and_wrapped_direct_routes(self) -> None:
        self.configure(self.gateway(self.project))
        target = Path(self.cli("list")["config"])
        switch = ["switch", str(self.spec), "--vault", str(self.project)]
        for cmd, args in [("uv", ["run", "python", "-Im", "second_brain.mcp_server"]),
                          ("uv", ["tool", "run", "second-brain-mcp"]),
                          ("python3", ["-I", "-B", "-m", "second_brain.mcp_server"])]:
            entry = {"command": cmd, "args": [*args, "--vault", str(self.project)]}
            for name in ("second-brain", "unrelated"):
                target.write_text(json.dumps({"mcpServers": {name: entry}}), encoding="utf-8")
                if name == "second-brain":
                    self.assertTrue(self.cli(*switch)["changed"])
                else:
                    self.assertEqual(self.cli(*switch, refuse=True)["error"], "other_direct_or_gateway_route")

    def test_client_lock_released_after_abrupt_exit(self) -> None:
        script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import environment
lock = (Path.cwd() / 'state', Path.cwd() / 'client.json')
with environment.locked(*lock):
    try:
        with environment.locked(*lock):
            raise AssertionError('duplicate writer')
    except environment.Refused as err:
        assert str(err) == 'configuration_locked'
    os._exit(0)
"""
        for _ in range(2):
            subprocess.run([sys.executable, "-IB", "-c", script, str(SCRIPT.parent)], cwd=self.project,
                           env=self.env, check=True, timeout=10)

    def test_gateway_switch_is_scoped_idempotent_and_reversible(self) -> None:
        vault = self.root / "Мой проект"
        vault.mkdir()
        (vault / "AGENTS.md").write_text(PRIVATE, encoding="utf-8")
        (vault / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
        clients = ["claude", "antigravity"]
        if sys.version_info >= (3, 11):
            clients.append("codex")
        switch = ["switch", str(self.spec), "--vault", str(vault)]
        for self.client in clients:
            for self.user in (False, True):
                with self.subTest(client=self.client, user=self.user):
                    target = Path(self.cli("list")["config"])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    extra = b"# comment\r\n" if self.client == "codex" else b'{"projects":{"other" : "private"}}'
                    target.write_bytes(extra)
                    self.apply(dict(name="second-brain", op="add", command="second-brain",
                                    args=["--vault", str(vault), "mcp", "--lang", "ru"]), LOGS)
                    before = target.read_bytes()
                    self.configure(self.gateway(vault))
                    preview = self.cli(*switch)
                    self.assertFalse(preview["applicationVerified"])
                    self.assertFalse(preview["otherScopesVerified"])
                    self.assertFalse(preview["instructionReview"]["AGENTS.md"]["mentionsGateway"])
                    self.assertTrue(preview["instructionReview"]["CLAUDE.md"]["importsAgents"])
                    self.assertEqual(preview["changes"][0]["profile"], "daily")
                    self.assertEqual([x["op"] for x in preview["changes"]],
                                     ["add", "remove" if self.client == "claude" else "disable"])
                    self.assertEqual(target.read_bytes(), before)
                    result = self.cli(*switch, "--plan", preview["plan"])
                    after = target.read_bytes()
                    self.assertIn(b"# comment\r\n" if self.client == "codex" else b'"other" : "private"', after)
                    self.assertEqual([s["name"] for s in self.cli("list")["servers"] if s["enabledInFile"]],
                                     ["logs", "second-brain-gateway"])
                    repeat = self.cli(*switch)
                    self.assertFalse(self.cli(*switch, "--plan", repeat["plan"])["applied"])
                    self.assertEqual(target.read_bytes(), after)
                    self.configure(self.gateway(vault, profile="investigation", revision="f" * 64))
                    change = self.cli(*switch)
                    self.assertEqual(change["changes"][0]["op"], "replace")
                    self.assertEqual(change["changes"][0]["profile"], "investigation")
                    updated = self.cli(*switch, "--plan", change["plan"])
                    self.cli("rollback", result["receipt"], refuse=True)
                    for receipt, expected in [(updated["receipt"], after), (result["receipt"], before)]:
                        rollback = self.cli("rollback", receipt)
                        self.cli("rollback", receipt, "--plan", rollback["plan"])
                        self.assertEqual(target.read_bytes(), expected)
        self.assertEqual((vault / "AGENTS.md").read_text(), PRIVATE)

    def test_switch_refuses_other_vault_custom_route_and_stale_plan(self) -> None:
        switch = ["switch", str(self.spec), "--vault", str(self.project)]
        gateway = self.gateway(self.project)
        for invalid in [self.gateway(self.root), self.gateway(self.project, profile="custom"),
                        dict(gateway, command="relative"), dict(gateway, args=[*gateway["args"], "--trust"]),
                        dict(gateway, args=["-m", "other"]), LOGS]:
            self.configure(invalid)
            self.cli(*switch, refuse=True)
        direct = dict(name="second_brain", op="add", command="second-brain-mcp",
                      args=["--vault", str(self.project)])
        path = Path(self.apply(direct)["config"])
        before = path.read_bytes()
        self.configure(gateway)
        self.assertEqual(self.cli(*switch, refuse=True)["error"], "other_direct_or_gateway_route")
        switch += ["--direct", "second_brain"]
        plan = self.cli(*switch)["plan"]
        path.write_bytes(before + b"\n")
        self.assertEqual(self.cli(*switch, "--plan", plan, refuse=True)["error"], "stale_or_wrong_plan")
        self.assertEqual(path.read_bytes(), before + b"\n")
        self.apply(dict(direct, op="replace", args=["--vault", str(self.root)]))
        self.configure(gateway)
        self.assertEqual(self.cli(*switch, refuse=True)["error"], "unverified_direct_vault")

    def test_gateway_migration_requires_explicit_same_home_for_a_legacy_profile(self) -> None:
        switch = ["switch", str(self.spec), "--vault", str(self.project)]
        old = self.gateway(self.project, profile="delivery", revision="a" * 64)
        old["args"] = old["args"][:-2]
        target = Path(self.apply(old)["config"])
        before = target.read_bytes()
        gateway = self.gateway(self.project)
        self.configure(gateway)
        self.assertEqual(self.cli(*switch, refuse=True)["error"], "legacy_requires_replace_in_same_home")
        gateway["op"] = "replace"
        moved = list(gateway["args"])
        moved[5] = str(self.root / "other")
        self.configure(dict(gateway, args=moved))
        self.cli(*switch, refuse=True)
        self.assertEqual(target.read_bytes(), before)
        self.configure(gateway)
        preview = self.cli(*switch)
        self.assertEqual(preview["changes"][0]["previousProfile"], "legacy")
        self.assertEqual(preview["changes"][0]["previousLockRevision"], "a" * 64)
        applied = self.cli(*switch, "--plan", preview["plan"])
        undo = ["rollback", applied["receipt"]]
        self.cli(*undo, "--plan", self.cli(*undo)["plan"])
        self.assertEqual(target.read_bytes(), before)

    def test_gateway_switch_preserves_registered_link_and_refuses_a_replaced_vault(self) -> None:
        original, other = self.root / "vault", self.root / "other"
        original.mkdir()
        other.mkdir()
        selected = self.root / "link"
        selected.symlink_to(original, target_is_directory=True)
        target = Path(self.apply(dict(name="second-brain", op="add", command="second-brain-mcp",
                                      args=["--vault", str(selected)]))["config"])
        before = target.read_bytes()
        self.configure(self.gateway(selected))
        switch = ["switch", str(self.spec), "--vault", str(selected)]
        plan = self.cli(*switch)["plan"]
        selected.unlink()
        selected.symlink_to(other, target_is_directory=True)
        self.assertEqual(self.cli(*switch, "--plan", plan, refuse=True)["error"], "stale_or_wrong_plan")
        self.assertEqual(target.read_bytes(), before)
        selected.unlink()
        selected.symlink_to(original, target_is_directory=True)
        self.cli(*switch, "--plan", plan)
        entry = json.loads(target.read_bytes())["mcpServers"]["second-brain-gateway"]
        self.assertIn(str(selected), entry["args"])

    def test_project_cannot_alias_user_config(self) -> None:
        if sys.version_info >= (3, 11):
            self.client = "codex"
            self.env["CODEX_HOME"] = str(self.project / ".codex")
            self.configure(LOGS)
            self.assertEqual(self.cli("plan", str(self.spec), refuse=True)["error"],
                             "project_would_change_user_config")
            self.assertFalse((self.project / ".codex").exists())

    def test_project_preview_multiple_changes_repetition_and_rollback(self) -> None:
        path = self.project / ".mcp.json"
        initial = json.dumps({"mcpServers": {"other": {"command": PRIVATE}}, "untouched": [PRIVATE]}, indent=4)
        path.write_bytes(initial.encode())
        entries = [dict(LOGS, token_env="LOG_TOKEN"),
                   dict(name="journal", op="add", command="/opt/test/mcp", args=["--read-only"], env_vars=["LOG_TOKEN"])]
        self.configure(*entries)
        preview = self.cli("plan", str(self.spec))
        self.assertEqual(path.read_bytes(), initial.encode())
        self.assertFalse(preview["applied"])
        self.assertTrue(preview["changed"])
        self.assertEqual(len(preview["changes"]), 2)
        result = self.cli("apply", str(self.spec), "--plan", preview["plan"])
        self.assertTrue(result["applied"])
        self.assertTrue(result["reloadRequired"])
        saved = path.read_bytes()
        data = json.loads(saved)
        self.assertEqual(data["untouched"], [PRIVATE])
        self.assertEqual(data["mcpServers"]["other"], {"command": PRIVATE})
        self.assertEqual(data["mcpServers"]["logs"]["headers"]["Authorization"], "Bearer ${LOG_TOKEN}")
        self.assertEqual(data["mcpServers"]["journal"]["env"], {"LOG_TOKEN": "${LOG_TOKEN}"})
        self.assertEqual(saved.count(PRIVATE.encode()), 2)
        status = self.cli("list")
        self.assertEqual(status["config"], str(path))
        self.assertEqual([s["name"] for s in status["servers"]], ["journal", "logs", "other"])
        self.assertTrue(all(s["revision"] and s["enabledInFile"] for s in status["servers"]))
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        original_inode = path.stat().st_ino
        repeated = self.apply(*entries)
        self.assertFalse(repeated["changed"])
        self.assertFalse(repeated["applied"])
        self.assertEqual(path.stat().st_ino, original_inode)
        rollback = self.cli("rollback", result["receipt"])
        self.assertFalse(rollback["applied"])
        self.assertEqual(path.read_bytes(), saved)
        self.cli("rollback", result["receipt"], "--plan", rollback["plan"])
        self.assertEqual(path.read_bytes(), initial.encode())
        self.assertFalse(list(self.project.glob(".brain-*")))

    def test_changed_spec_file_or_scope_invalidates_plan_and_rollback(self) -> None:
        self.configure(LOGS)
        preview = self.cli("plan", str(self.spec))
        path = Path(preview["config"])
        self.assertFalse(path.exists())
        self.configure(dict(LOGS, url="https://example.test/different"))
        self.cli("apply", str(self.spec), "--plan", preview["plan"], refuse=True)
        self.configure(LOGS)
        self.user = True
        self.cli("apply", str(self.spec), "--plan", preview["plan"], refuse=True)
        self.user = False
        self.assertFalse(path.exists())
        path.write_bytes(b"{}")
        self.cli("apply", str(self.spec), "--plan", preview["plan"], refuse=True)
        self.assertEqual(path.read_bytes(), b"{}")
        result = self.apply(LOGS)
        rollback = self.cli("rollback", result["receipt"])
        manual = path.read_bytes() + b"\n"
        path.write_bytes(manual)
        self.cli("rollback", result["receipt"], "--plan", rollback["plan"], refuse=True)
        self.assertEqual(path.read_bytes(), manual)

    def test_failed_batches_are_atomic_and_unsupported_fields_are_rejected(self) -> None:
        path = self.project / ".mcp.json"
        initial = b'{"mcpServers":{"docs":{"command":"keep"}}}'
        path.write_bytes(initial)
        for invalid in [dict(LOGS, name="docs"), dict(LOGS, name="other", token=PRIVATE),
                        dict(LOGS, name="other", tools=["read"]), dict(LOGS, name="other", headers={"X": PRIVATE}),
                        dict(LOGS, name="other", url="https://example.test/mcp?token=" + PRIVATE),
                        dict(name="logs", op="remove"), dict(name="other", op="disable")]:
            with self.subTest(op=invalid["op"], fields=list(invalid)):
                self.configure(LOGS, invalid)
                self.cli("plan", str(self.spec), refuse=True)
                self.cli("apply", str(self.spec), "--plan", "0" * 64, refuse=True)
                self.assertEqual(path.read_bytes(), initial)
        self.assertFalse(list(self.home.rglob("*.bak")))

    def test_symlinked_config_is_never_followed(self) -> None:
        other = self.root / "other.json"
        other.write_bytes(b"{}")
        (self.project / ".mcp.json").symlink_to(other)
        self.configure(LOGS)
        self.cli("list", refuse=True)
        self.cli("plan", str(self.spec), refuse=True)
        self.assertEqual(other.read_bytes(), b"{}")
        self.client = "antigravity"
        (self.project / ".agents").symlink_to(self.home, target_is_directory=True)
        self.cli("plan", str(self.spec), refuse=True)
        self.assertFalse((self.home / "mcp_config.json").exists())

    def test_backup_is_private_and_rejects_tampering(self) -> None:
        path = self.project / ".mcp.json"
        path.write_text(json.dumps({"other": PRIVATE}))
        result = self.apply(LOGS)
        backup, = self.home.rglob(result["receipt"] + ".bak")
        self.assertFalse(list(self.project.rglob("*.bak")))
        if os.name == "posix":
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            self.assertEqual(backup.parent.stat().st_mode & 0o777, 0o700)
        saved = path.read_bytes()
        backup.write_bytes(b"1{}")
        self.cli("rollback", result["receipt"], refuse=True)
        self.assertEqual(path.read_bytes(), saved)

    def test_replacement_does_not_drop_custom_policy_or_copy_credentials(self) -> None:
        path = self.project / ".mcp.json"
        for key, value in (("x-policy", "trusted"), ("headers", {"Authorization": "Bearer " + PRIVATE}),
                           ("env", {"LOG_TOKEN": PRIVATE})):
            previous = json.dumps({"mcpServers": {"logs": {"command": "custom", key: value}}}).encode()
            path.write_bytes(previous)
            self.configure(dict(LOGS, op="replace"))
            self.cli("plan", str(self.spec), refuse=True)
            self.assertEqual(path.read_bytes(), previous)

    def test_user_scope_and_removal_of_new_file_by_rollback(self) -> None:
        self.user = True
        status = self.cli("list")
        self.assertEqual(status["scope"], "user")
        path = Path(status["config"])
        self.assertEqual(path, self.home / ".claude.json")
        self.assertFalse(path.exists())
        self.configure(dict(LOGS, token_env="LOG_TOKEN"))
        self.cli("plan", str(self.spec), refuse=True)
        result = self.apply(LOGS)
        self.assertTrue(path.is_file())
        self.assertFalse((self.project / ".mcp.json").exists())
        rollback = self.cli("rollback", result["receipt"])
        self.cli("rollback", result["receipt"], "--plan", rollback["plan"])
        self.assertFalse(path.exists())

    def test_antigravity_native_fields_toggle_and_removal(self) -> None:
        self.client = "antigravity"
        self.assertEqual(self.cli("list")["config"], str(self.project / ".agents" / "mcp_config.json"))
        self.user = True
        path = Path(self.cli("list")["config"])
        self.assertEqual(path, self.home / ".gemini" / "config" / "mcp_config.json")
        self.configure(dict(LOGS, token_env="LOG_TOKEN"))
        self.cli("plan", str(self.spec), refuse=True)
        self.apply(dict(LOGS, tools=["read"]))
        server = json.loads(path.read_bytes())["mcpServers"]["logs"]
        self.assertEqual(server["serverUrl"], LOGS["url"])
        self.assertEqual(server["enabledTools"], ["read"])
        self.apply(dict(name="logs", op="disable"))
        self.assertFalse(self.cli("list")["servers"][0]["enabledInFile"])
        self.apply(dict(name="logs", op="enable"))
        self.assertTrue(self.cli("list")["servers"][0]["enabledInFile"])
        self.apply(dict(name="logs", op="remove"))
        self.assertEqual(self.cli("list")["servers"], [])

    def test_codex_project_and_user_scopes(self) -> None:
        self.client = "codex"
        if sys.version_info < (3, 11):
            self.assertIn("3_11", self.cli("list", refuse=True)["error"])
            return
        import tomllib
        path = self.project / ".codex" / "config.toml"
        self.assertEqual(self.cli("list")["config"], str(path))
        self.assertFalse(path.parent.exists())
        self.apply(dict(LOGS, token_env="LOG_TOKEN", tools=["read"]))
        saved = tomllib.loads(path.read_text())["mcp_servers"]["logs"]
        self.assertEqual(saved["bearer_token_env_var"], "LOG_TOKEN")
        self.assertEqual(saved["enabled_tools"], ["read"])
        revision = self.cli("list")["servers"][0]["revision"]
        self.apply(dict(name="logs", op="replace", command="/opt/test/reader", args=[], env_vars=["LOG_TOKEN"]))
        updated = tomllib.loads(path.read_text())["mcp_servers"]["logs"]
        self.assertEqual(updated["command"], "/opt/test/reader")
        self.assertEqual(updated["enabled_tools"], ["read"])
        self.assertEqual(updated["env_vars"], ["LOG_TOKEN"])
        self.assertNotIn("url", updated)
        self.assertNotEqual(self.cli("list")["servers"][0]["revision"], revision)
        self.apply(dict(name="logs", op="disable"))
        self.assertFalse(tomllib.loads(path.read_text())["mcp_servers"]["logs"]["enabled"])
        self.user = True
        self.assertEqual(self.cli("list")["config"], str(self.home / ".codex" / "config.toml"))
        self.assertEqual(self.cli("list")["servers"], [])
