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

    def gateway(self, *, profile: str = "delivery", revision: str = "d" * 64) -> dict:
        return dict(op="add", name="second-brain-gateway", command=sys.executable,
                    args=["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.home / "state"),
                          "--revision", revision, "--environment", profile])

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

    def test_legacy_switch_command_is_unavailable(self) -> None:
        result = subprocess.run([sys.executable, "-IB", str(SCRIPT), "--client", self.client,
                                 "--project", str(self.project), "switch", str(self.spec), "--vault", str(self.project)],
                                cwd=self.project, env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.project.iterdir()), [])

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

    def test_external_gateway_is_scoped_idempotent_and_reversible(self) -> None:
        clients = ["claude", "antigravity"]
        if sys.version_info >= (3, 11):
            clients.append("codex")
        for self.client in clients:
            for self.user in (False, True):
                with self.subTest(client=self.client, user=self.user):
                    target = Path(self.cli("list")["config"])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    extra = b"# comment\r\n" if self.client == "codex" else b'{"projects":{"other" : "private"}}'
                    target.write_bytes(extra)
                    self.apply(LOGS)
                    before = target.read_bytes()
                    self.configure(self.gateway())
                    preview = self.cli("plan", str(self.spec))
                    row, = preview["changes"]
                    self.assertEqual(row["op"], "add")
                    self.assertEqual(row["profile"], "delivery")
                    self.assertEqual(row["lockRevision"], "d" * 64)
                    self.assertNotIn(str(self.home / "state"), json.dumps(preview))
                    self.assertEqual(target.read_bytes(), before)
                    result = self.cli("apply", str(self.spec), "--plan", preview["plan"])
                    after = target.read_bytes()
                    self.assertIn(b"# comment\r\n" if self.client == "codex" else b'"other" : "private"', after)
                    self.assertNotIn(b"--vault", after)
                    self.assertEqual([s["name"] for s in self.cli("list")["servers"] if s["enabledInFile"]],
                                     ["logs", "second-brain-gateway"])
                    self.assertFalse(self.apply(self.gateway())["applied"])
                    self.assertEqual(target.read_bytes(), after)
                    updated = self.apply(dict(self.gateway(profile="catalog", revision="f" * 64), op="replace"))
                    self.assertEqual(updated["changes"][0]["op"], "replace")
                    self.assertEqual(updated["changes"][0]["profile"], "catalog")
                    self.assertEqual(updated["changes"][0]["lockRevision"], "f" * 64)
                    self.cli("rollback", result["receipt"], refuse=True)
                    for receipt, expected in [(updated["receipt"], after), (result["receipt"], before)]:
                        rollback = self.cli("rollback", receipt)
                        self.cli("rollback", receipt, "--plan", rollback["plan"])
                        self.assertEqual(target.read_bytes(), expected)

    def test_plan_and_apply_reject_vault_bound_gateway_even_under_an_alias(self) -> None:
        gateway = self.gateway()
        self.configure(gateway)
        plan = self.cli("plan", str(self.spec))["plan"]
        for profile in ("daily", "investigation", "delivery"):
            args = self.gateway(profile=profile)["args"]
            legacy = dict(gateway, args=[*args, "--vault", str(self.project)])
            for entry in (legacy, dict(legacy, name="alias"),
                          dict(gateway, args=[*args, "--vault=" + str(self.project)]),
                          dict(gateway, name="custom", command="uv",
                               args=["run", "second-brain-gateway", "serve", "--vault=" + str(self.project)])):
                with self.subTest(profile=profile, name=entry["name"]):
                    self.configure(entry)
                    for command in (["plan", str(self.spec)], ["apply", str(self.spec), "--plan", plan]):
                        refused = self.cli(*command, refuse=True)
                        self.assertIn(refused["error"], ("expected_external_gateway_profile", "expected_gateway_name"))
        self.assertFalse((self.project / ".mcp.json").exists())
        self.assertEqual(list(self.home.rglob("*.bak")), [])

    def test_gateway_profile_requires_exact_options_and_a_fresh_plan(self) -> None:
        gateway = self.gateway()
        args = gateway["args"]
        for invalid in [self.gateway(profile="bad id"), self.gateway(profile="x" * 81), self.gateway(revision="f"),
                        dict(gateway, command="relative"), dict(gateway, command=str(self.root / "missing")),
                        dict(gateway, args=[*args, "--trust"]), dict(gateway, args=["-m", "other"]),
                        dict(gateway, args=[*args[:5], "relative", *args[6:]]),
                        dict(gateway, args=[*args[:8], "--revision", "d" * 64]),
                        dict(LOGS, name=gateway["name"])]:
            self.configure(invalid)
            self.cli("plan", str(self.spec), refuse=True)
        self.configure(gateway)
        plan = self.cli("plan", str(self.spec))["plan"]
        self.configure(self.gateway(profile="other"))
        self.assertEqual(self.cli("apply", str(self.spec), "--plan", plan, refuse=True)["error"], "stale_or_wrong_plan")
        self.configure(gateway)
        target = self.project / ".mcp.json"
        target.write_bytes(b"{}")
        self.assertEqual(self.cli("apply", str(self.spec), "--plan", plan, refuse=True)["error"], "stale_or_wrong_plan")
        self.assertEqual(target.read_bytes(), b"{}")

    def test_old_routes_can_be_disabled_removed_or_explicitly_replaced(self) -> None:
        self.client = "antigravity"
        target = Path(self.cli("list")["config"])
        target.parent.mkdir(parents=True)
        gateway = self.gateway(profile="daily")
        old = dict(command=sys.executable, args=[*gateway["args"], "--vault", str(self.project)])
        direct = dict(command="second-brain-mcp", args=["--vault", str(self.project)])
        initial = json.dumps({"mcpServers": {gateway["name"]: old, "second-brain": direct}}).encode()
        target.write_bytes(initial)
        self.configure(dict(gateway, op="replace", args=old["args"]))
        self.assertEqual(self.cli("plan", str(self.spec), refuse=True)["error"], "expected_external_gateway_profile")
        self.assertEqual(target.read_bytes(), initial)
        result = self.apply(dict(name=gateway["name"], op="disable"), dict(name="second-brain", op="remove"))
        disabled = target.read_bytes()
        self.assertFalse(self.cli("list")["servers"][0]["enabledInFile"])
        self.configure(dict(name=gateway["name"], op="enable"))
        self.assertEqual(self.cli("plan", str(self.spec), refuse=True)["error"], "expected_external_gateway_profile")
        self.assertEqual(target.read_bytes(), disabled)
        remove = self.apply(dict(name=gateway["name"], op="remove"))
        self.assertFalse(self.cli("list")["servers"])
        undo = ["rollback", remove["receipt"]]
        self.cli(*undo, "--plan", self.cli(*undo)["plan"])
        self.assertEqual(target.read_bytes(), disabled)
        self.configure(self.gateway())
        self.assertEqual(self.cli("plan", str(self.spec), refuse=True)["error"], "server_exists_use_replace")
        self.apply(dict(self.gateway(), op="replace"))
        self.assertFalse(self.cli("list")["servers"][0]["enabledInFile"])
        self.apply(dict(name=gateway["name"], op="enable"))
        self.assertTrue(self.cli("list")["servers"][0]["enabledInFile"])
        self.assertNotIn(b"--vault", target.read_bytes())
        self.cli("rollback", result["receipt"], refuse=True)

    def test_gateway_plan_detects_retargeted_state_directory(self) -> None:
        original, other = self.root / "original", self.root / "other"
        original.mkdir()
        other.mkdir()
        selected = self.home / "state"
        selected.symlink_to(original, target_is_directory=True)
        self.configure(self.gateway())
        plan = self.cli("plan", str(self.spec))["plan"]
        selected.unlink()
        selected.symlink_to(other, target_is_directory=True)
        self.assertEqual(self.cli("apply", str(self.spec), "--plan", plan, refuse=True)["error"], "stale_or_wrong_plan")
        self.assertFalse((self.project / ".mcp.json").exists())
        selected.unlink()
        selected.symlink_to(original, target_is_directory=True)
        target = Path(self.cli("apply", str(self.spec), "--plan", plan)["config"])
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
