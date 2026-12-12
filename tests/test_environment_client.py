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
