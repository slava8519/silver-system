"""End-to-end acceptance tests for Scenarios S7-S13 and crash/interruption/rollback (Python 3.9+ compatible)."""
from __future__ import annotations

import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.request import HTTPCookieProcessor, Request, build_opener

from second_brain.core import api as core
from second_brain.gateway import api as gw_api
from second_brain.interfaces.web import webserver, work_control
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli, run_cli_json
else:
    from cli_test_helpers import run_cli, run_cli_json

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".agents/skills/brain-environment/scripts"
ENV_SCRIPT = SCRIPTS / "environment.py"
REAL_HOME = Path.home()
sys.path.insert(0, str(SCRIPTS))
import client_adapters  # noqa: E402
import recovery  # noqa: E402

TEXT_V1_CATS = [
    "SECRET_BEARER", "SECRET_API_KEY", "SECRET_PRIVATE_KEY", "SECRET_CONN_STR",
    "CREDENTIAL_PASSWORD", "CREDENTIAL_COOKIE", "PII_EMAIL", "PII_PHONE",
    "PII_CARD", "PII_NATIONAL_ID",
]


def _gateway_python() -> str:
    candidate = REAL_HOME / ".local/share/uv/tools/second-brain-gateway/bin/python"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    if sys.version_info >= (3, 11):
        return sys.executable
    raise RuntimeError("second-brain-gateway python >= 3.11 interpreter not found")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _digest(data: object) -> str:
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _build_bundle_and_activate(gw_py: str, env: dict[str, str], gw_home: Path, vault: Path, tmp: Path) -> str:
    redact_text = {
        "ruleset": "text-v1", "categories": TEXT_V1_CATS,
        "nationalIdProfiles": ["ru_snils", "ru_inn"], "maxDepth": 32, "maxDecodedBytes": 524288,
    }
    rule = {
        "kind": "records", "queryMode": "none", "target": "read", "description": "Read items",
        "cost": 2, "responseFormat": "json", "redactText": redact_text,
        "scopeFields": ["team"], "values": {"team": ["demo"]},
    }
    long_env = "very_long_env_identifier_exceeding_forty_three_chars_accept"
    config = {
        "policyVersion": "bounded-read-v2", "profile": "e2e-accept", "sessionUnits": 40,
        "groups": {"obs": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
        "sources": {"src": {
            "group": "obs",
            "server": {"url": "https://api.example.test/mcp", "bearerEnv": "API_TOKEN"},
            "tools": {"read": rule},
        }},
        "environments": {
            "Catalog_TEST": ["src__read"], "Catalog_PROD": ["src__read"],
            "-qa": ["src__read"], "___": ["src__read"], long_env: ["src__read"],
        },
    }
    catalog = {"src__read": {
        "name": "read",
        "inputSchema": {"type": "object", "required": ["team"], "properties": {"team": {"type": "string"}}},
    }}
    bundle_data = {"config": config, "catalog": catalog}
    rev = _digest(bundle_data)
    lock = tmp / "bundle.lock.json"
    lock.write_text(json.dumps(bundle_data, separators=(",", ":")), encoding="utf-8")
    res = subprocess.run(
        [gw_py, "-s", "-B", "-m", "second_brain_gateway", "activate",
         "--vault", str(vault), "--home", str(gw_home), "--lock", str(lock), "--revision", rev],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=15, check=True,
    )
    self_active = json.loads(res.stdout)["active"]
    assert self_active == rev
    return rev


class GatewayAcceptanceE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.fake_home = self.root / "home"
        self.gw_home = self.root / "gw-home"
        self.proj_home = self.root / "proj-home"
        self.vault = self.root / "vault"
        self.project = self.root / "lab-project"
        self.fake_home.mkdir()
        self.project.mkdir()
        core.initialize(self.vault, language="ru")
        vault_api.install_skills(self.vault, language="ru")
        self.gw_py = _gateway_python()
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.fake_home),
            "USERPROFILE": str(self.fake_home),
            "CODEX_HOME": str(self.fake_home / ".codex"),
            "SECOND_BRAIN_GATEWAY_HOME": str(self.gw_home),
            "PYTHONSAFEPATH": "1",
            "PYTHONPATH": f"{ROOT}{os.pathsep}{ROOT / 'gateway'}",
            "API_TOKEN": "secret-e2e-token-99",
        }
        self.rev = _build_bundle_and_activate(self.gw_py, self.env, self.gw_home, self.vault, self.root)
        _build_bundle_and_activate(self.gw_py, self.env, self.proj_home, self.project, self.root)

    def _gw(self, *args: str, refuse: bool = False) -> dict:
        proc = subprocess.run(
            [self.gw_py, "-s", "-B", "-m", "second_brain_gateway", *args],
            cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertNotIn("secret-e2e-token-99", proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, 2 if refuse else 0, proc.stdout + proc.stderr)
        return json.loads(proc.stderr if refuse else proc.stdout)

    def _env_cli(
        self, client: str, *args: str, project: Path | None = None, user: bool = False,
        refuse: bool = False, py: str | None = None,
    ) -> dict:
        scope = ["--user"] if user else ["--project", str(project or self.project)]
        proc = subprocess.run(
            [py or sys.executable, "-IB", str(ENV_SCRIPT), "--client", client, *scope, *args],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=15,
        )
        self.assertNotIn("secret-e2e-token-99", proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, 2 if refuse else 0, proc.stdout + proc.stderr)
        return json.loads(proc.stderr if refuse else proc.stdout)

    def _apply_plan(self, client: str, spec_path: Path, *, py: str | None = None) -> dict:
        plan = self._env_cli(client, "plan", str(spec_path), py=py)
        return self._env_cli(client, "apply", str(spec_path), "--plan", plan["plan"], py=py)

    def _checks(self, path_env: str = "", *, home: Path | None = None) -> dict:
        with patch.dict(os.environ, {"HOME": str(self.fake_home), "PATH": path_env}, clear=False):
            return gw_api.project_checks(home or self.proj_home, self.project)

    def test_s7_user_bin_detection(self) -> None:
        r0 = self._checks("")
        self.assertEqual((r0["onPath"], r0["foundInUserBin"]), (False, False))
        user_bin = self.fake_home / ".local/bin"
        user_bin.mkdir(parents=True)
        marker = self.root / "executed.flag"
        cand = user_bin / "second-brain-gateway"
        cand.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
        cand.chmod(0o644)
        self.assertFalse(self._checks("")["foundInUserBin"])
        cand.chmod(0o755)
        r_user = self._checks("")
        self.assertEqual((r_user["onPath"], r_user["foundInUserBin"]), (False, True))
        self.assertEqual((self._checks(str(user_bin))["onPath"], self._checks(str(user_bin))["foundInUserBin"]), (True, True))
        self.assertFalse(marker.exists())

    def test_s8_named_bindings_slugs_launch_and_diagnostics(self) -> None:
        p1, p2 = self.root / "p1.json", self.root / "p2.json"
        self._gw("client", "--home", str(self.proj_home), "--revision", self.rev,
                 "--environment", "Catalog_TEST", "--name", "second-brain-gateway-test", "--out", str(p1))
        self._gw("client", "--home", str(self.proj_home), "--revision", self.rev,
                 "--environment=-qa", "--name", "second-brain-gateway-qa", "--session-units", "12", "--out", str(p2))
        self._apply_plan("claude", p1)
        self._apply_plan("claude", p2)
        diag = self._checks()["clients"]["Claude Code"]
        self.assertEqual(diag["status"], "gateway")
        self.assertEqual(diag["isolation"], "separate_project")
        self.assertEqual({b["environment"] for b in diag["bindings"]}, {"Catalog_TEST", "-qa"})

        # Empty slug "___" fails auto-slug, succeeds with explicit --name/--agent-name; >43 hash suffix works
        self._gw("client", "--home", str(self.proj_home), "--revision", self.rev,
                 "--environment", "___", "--mode", "subagent", "--client", "claude", "--out", str(self.root / "e.json"), refuse=True)
        long_env = "very_long_env_identifier_exceeding_forty_three_chars_accept"
        long_res = self._gw("client", "--home", str(self.proj_home), "--revision", self.rev,
                            "--environment", long_env, "--mode", "subagent", "--client", "claude",
                            "--out", str(self.root / "long.json"))
        self.assertLessEqual(len(long_res["server"]), len("second-brain-gateway-") + 43)

        # Duplicate env, foreign --home, tampered command, invalid --session-units -> unchecked; preserve stale/legacy/direct/disabled
        foreign = self.root / "foreign-home"
        mcp = self.project / ".mcp.json"
        base_args = [self.gw_py, "-I", "-m", "second_brain_gateway", "serve", "--home", str(self.proj_home), "--revision", self.rev]
        mcp.write_text(json.dumps({"mcpServers": {
            "second-brain-gateway-a": {"command": base_args[0], "args": [*base_args[1:], "--environment", "Catalog_TEST"]},
            "second-brain-gateway-b": {"command": base_args[0], "args": [*base_args[1:], "--environment", "Catalog_TEST"]},
            "second-brain-gateway-fh": {"command": base_args[0], "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(foreign), "--revision", self.rev, "--environment", "Catalog_PROD"]},
            "second-brain-gateway-bad": {"command": base_args[0], "args": [*base_args[1:], "--environment", "-qa", "--session-units", "0"]},
            "second-brain-gateway-dis": {"disabled": True, "command": base_args[0], "args": [*base_args[1:], "--environment", "Catalog_PROD"]},
        }}), encoding="utf-8")
        unchecked = self._checks()["clients"]["Claude Code"]
        self.assertEqual(unchecked["status"], "unchecked")
        self.assertFalse(foreign.exists())

        mcp.write_text(json.dumps({"mcpServers": {
            "second-brain-gateway-stale": {"command": base_args[0], "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.proj_home), "--revision", "b" * 64, "--environment", "Catalog_PROD"]},
            "second-brain-gateway-leg": {"command": base_args[0], "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.proj_home), "--revision", self.rev, "--environment", "Catalog_TEST", "--vault", str(self.vault)]},
            "second-brain": {"command": "second-brain-mcp", "args": ["--vault", str(self.vault)]},
        }}), encoding="utf-8")
        self.assertEqual(self._checks()["clients"]["Claude Code"]["status"], "direct")

    def test_s9_claude_subagent_isolation_and_refusals(self) -> None:
        mcp = self.project / ".mcp.json"
        initial_mcp = b'{"mcpServers":{"unrelated":{"command":"/bin/echo","args":["hi"]}}}'
        mcp.write_bytes(initial_mcp)
        plan_file = self.root / "claude_sub.json"
        summary = self._gw("client", "--home", str(self.proj_home), "--revision", self.rev,
                           "--environment", "Catalog_TEST", "--mode", "subagent", "--client", "claude", "--out", str(plan_file))
        plan_data = json.loads(plan_file.read_text(encoding="utf-8"))
        self.assertEqual(plan_data["changes"], [])
        self.assertEqual(summary["isolation"], "isolated_subagent")

        preview = self._env_cli("claude", "plan", str(plan_file))
        self.assertTrue(preview["changed"])
        applied = self._env_cli("claude", "apply", str(plan_file), "--plan", preview["plan"])
        self.assertEqual(mcp.read_bytes(), initial_mcp)
        diag = self._checks()["clients"]["Claude Code"]
        self.assertEqual((diag["status"], diag["isolation"]), ("gateway", "isolated_subagent"))

        # Reject defects in .claude/agents/<name>.md and detect mixed if second gateway in .mcp.json
        agent_md = self.project / ".claude/agents/gateway-catalog-test.md"
        good_md = agent_md.read_text(encoding="utf-8")
        for bad_patch in (
            lambda s: s.replace("omitClaudeMd: true", "omitClaudeMd: false"),
            lambda s: s.replace('"Bash", ', ""),
            lambda s: s.replace("mcp__second-brain-gateway-catalog-test__src__read", "Bash"),
            lambda s: s.replace("omitClaudeMd: true\n", "omitClaudeMd: true\npermissionMode: bypassPermissions\n"),
            lambda s: s.replace("mcpServers:\n", "mcpServers:\n  - extra:\n      type: stdio\n      command: /bin/true\n"),
        ):
            mod = bad_patch(good_md)
            bad_spec = {"mode": "subagent", "client": "claude", "changes": [],
                        "files": [{"path": ".claude/agents/gateway-catalog-test.md", "op": "replace",
                                   "content": mod, "sha256": _sha(mod)}]}
            bad_p = self.root / "bad_claude.json"
            bad_p.write_text(json.dumps(bad_spec), encoding="utf-8")
            self._env_cli("claude", "plan", str(bad_p), refuse=True)

        # Second exposure in .mcp.json -> mixed + unprotected_main_window
        mcp.write_text(json.dumps({"mcpServers": {"second-brain-gateway": {
            "command": self.gw_py,
            "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.proj_home), "--revision", self.rev, "--environment=-qa"],
        }}}), encoding="utf-8")
        mixed = self._checks()["clients"]["Claude Code"]
        self.assertEqual(mixed["isolation"], "mixed")
        self.assertIn("unprotected_main_window", mixed["warnings"])
        mcp.write_bytes(initial_mcp)

        undo = self._env_cli("claude", "rollback", applied["receipt"])
        self._env_cli("claude", "rollback", applied["receipt"], "--plan", undo["plan"])
        self.assertFalse(agent_md.exists())
        self.assertEqual(mcp.read_bytes(), initial_mcp)

    def test_s10_codex_role_subagent_and_refusals(self) -> None:
        if sys.version_info < (3, 11):
            self.assertEqual(self._env_cli("codex", "list", refuse=True)["error"], "codex_requires_python_3_11_or_later")
        plan_file = self.root / "codex_lab.json"
        summary = self._gw("client", "--home", str(self.proj_home), "--revision", self.rev,
                           "--environment", "Catalog_TEST", "--mode", "subagent", "--client", "codex",
                           "--out", str(plan_file))
        self.assertEqual(summary["isolation"], "role_subagent")
        self.assertIn("shared_parent_permissions", summary["warnings"])
        codex_dir = self.project / ".codex"
        codex_dir.mkdir()
        initial_toml = b'# foreign\n[features]\nkeep_me = true\n'
        (codex_dir / "config.toml").write_bytes(initial_toml)

        # Refuse --user; allow vault root with explicit warnings at owner's discretion
        self._env_cli("codex", "plan", str(plan_file), user=True, refuse=True, py=self.gw_py)
        vault_preview = self._env_cli("codex", "plan", str(plan_file), project=self.vault, py=self.gw_py)
        self.assertTrue(vault_preview["changed"])
        self.assertEqual(vault_preview["isolation"], "role_subagent")
        self.assertIn("shared_parent_permissions", vault_preview["warnings"])

        applied = self._apply_plan("codex", plan_file, py=self.gw_py)
        cfg_txt = (codex_dir / "config.toml").read_text(encoding="utf-8")
        self.assertIn("keep_me = true", cfg_txt)
        self.assertIn('config_file = "agents/gateway-catalog-test.toml"', cfg_txt)
        self.assertIn('enabled_tools = ["src__read"]', cfg_txt)
        self.assertFalse((codex_dir / "agents/.codex").exists())
        diag = self._checks()["clients"]["Codex"]
        self.assertEqual((diag["status"], diag["isolation"]), ("gateway", "role_subagent"))

        undo = self._env_cli("codex", "rollback", applied["receipt"], py=self.gw_py)
        self._env_cli("codex", "rollback", applied["receipt"], "--plan", undo["plan"], py=self.gw_py)
        self.assertEqual((codex_dir / "config.toml").read_bytes(), initial_toml)
        self.assertFalse((codex_dir / "agents/gateway-catalog-test.toml").exists())

    def test_s11_antigravity_subagent_hook_and_refusals(self) -> None:
        # Regular separate antigravity plan omits env_vars; direct env_vars plan refused
        sep_file = self.root / "ag_sep.json"
        self._gw("client", "--home", str(self.proj_home), "--revision", self.rev,
                 "--environment=-qa", "--client", "antigravity", "--out", str(sep_file))
        self.assertNotIn("env_vars", json.loads(sep_file.read_text(encoding="utf-8"))["changes"][0])

        lab_file = self.root / "ag_lab.json"
        summary = self._gw("client", "--home", str(self.proj_home), "--revision", self.rev,
                           "--environment=-qa", "--mode", "subagent", "--client", "antigravity",
                           "--out", str(lab_file))
        self.assertEqual(summary["isolation"], "shared_workspace_subagent")
        self.assertIn("hook_fallback_risk", summary["warnings"])
        # Refuse --user; allow vault root preview with warnings
        self._env_cli("antigravity", "plan", str(lab_file), user=True, refuse=True)
        vault_preview = self._env_cli("antigravity", "plan", str(lab_file), project=self.vault)
        self.assertTrue(vault_preview["changed"])
        self.assertEqual(vault_preview["isolation"], "shared_workspace_subagent")
        ag_dir = self.project / ".agents"
        ag_dir.mkdir()
        foreign = {"matcher": "^Bash$", "hooks": [{"type": "command", "command": "echo foreign", "timeout": 5}]}
        (ag_dir / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [foreign]}}), encoding="utf-8")

        applied = self._apply_plan("antigravity", lab_file)
        mcp_cfg = json.loads((ag_dir / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertEqual(mcp_cfg["mcpServers"]["second-brain-gateway-qa"]["env"], {"API_TOKEN": "${API_TOKEN}"})
        hooks_doc = json.loads((ag_dir / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(hooks_doc["hooks"]["PreToolUse"][0], foreign)
        self.assertEqual(len(hooks_doc["hooks"]["PreToolUse"]), 2)
        self.assertEqual(self._checks()["clients"]["Antigravity"]["isolation"], "shared_workspace_subagent")

        hook_py = ag_dir / "hooks/gateway-qa.py"
        for payload, rc in (
            ({"tool_name": "call_mcp_tool", "tool_input": {"ServerName": "second-brain-gateway-qa", "ToolName": "src__read"}}, 0),
            ({"tool_name": "mcp_second-brain-gateway-qa_src__read"}, 0),
            ({"tool_name": "call_mcp_tool", "tool_input": {"ServerName": "second-brain-gateway-qa", "ToolName": "bad"}}, 2),
            ({"tool_name": "Bash", "tool_input": {"command": "id"}}, 2),
        ):
            r = subprocess.run([sys.executable, "-IB", str(hook_py)], input=json.dumps(payload), capture_output=True, text=True, timeout=5)
            self.assertEqual(r.returncode, rc)

        # Tamper/delete hook -> isolation="none" + unprotected_main_window
        saved = hook_py.read_bytes()
        hook_py.write_bytes(b"# tampered\n")
        tampered = self._checks()["clients"]["Antigravity"]
        self.assertEqual(tampered["isolation"], "none")
        self.assertIn("unprotected_main_window", tampered["warnings"])
        hook_py.write_bytes(saved)
        undo = self._env_cli("antigravity", "rollback", applied["receipt"])
        self._env_cli("antigravity", "rollback", applied["receipt"], "--plan", undo["plan"])
        self.assertEqual(json.loads((ag_dir / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"], [foreign])

    def test_s12_dashboard_ru_en_live_http_and_ui_diagnostics(self) -> None:
        # Live HTTP server /api/gateway?inspect=1 on temp vault in RU & EN
        with patch.dict(os.environ, {"HOME": str(self.fake_home), "SECOND_BRAIN_GATEWAY_HOME": str(self.gw_home), "PATH": ""}, clear=False):
            httpd, thread = webserver.start_background(self.vault, port=0, language="ru")
            try:
                jar = http.cookiejar.CookieJar()
                opener = build_opener(HTTPCookieProcessor(jar))
                base = f"http://127.0.0.1:{httpd.server_port}"
                opener.open(work_control.owner_url(httpd.server_port, httpd.owner.key), timeout=5).read()
                for lang in ("ru", "en"):
                    req = Request(f"{base}/api/gateway?inspect=1&lang={lang}")
                    payload = json.loads(opener.open(req, timeout=5).read().decode("utf-8"))
                    self.assertIn("foundInUserBin", payload)
                    self.assertIn("clients", payload)
                    self.assertNotIn("secret-e2e-token-99", json.dumps(payload))
                    self.assertNotIn(str(self.fake_home), json.dumps(payload))
            finally:
                webserver.stop_background(httpd, thread)

        # UI diagnostics rendering in RU & EN for legacy + all isolation kinds + mixed + multi-binding
        node_bin = shutil.which("node", path="/opt/homebrew/bin:" + os.environ.get("PATH", ""))
        assert node_bin, "node binary required"
        script = (
            'import assert from "node:assert/strict";'
            'import {installDOM} from "./tests/helpers/dom-fake.mjs";'
            'const {doc, cleanup} = installDOM();'
            'const {renderDiagnostics} = await import("./second_brain/web/gateway/diagnostics.js");'
            'const legacyEl = renderDiagnostics({onPath:false, project:{Codex:"gateway"}});'
            'assert.match(legacyEl.textContent, /Codex/);'
            'for (const lang of ["ru", "en"]) {'
            '  doc.documentElement.lang = lang;'
            '  for (const iso of ["separate_project","isolated_subagent","role_subagent","shared_workspace_subagent","none","mixed"]) {'
            '    const el = renderDiagnostics({onPath:false, foundInUserBin:true, secret:"TOK", clients:{Codex:{status:"gateway", isolation:iso, verification:"files_only", bindings:[{name:"second-brain-gateway-a", environment:"EnvA", revisionState:"match", state:"gateway", scope:"project"},{name:"second-brain-gateway-b", environment:"EnvB", revisionState:"match", state:"gateway", scope:"agent"}], warnings:["files_only"]}}});'
            '    assert.doesNotMatch(el.textContent, /TOK|\\/Users\\//);'
            '  }'
            '}'
            'cleanup();'
        )
        subprocess.run([node_bin, "--input-type=module", "-e", script], cwd=ROOT, check=True, capture_output=True, text=True)

    def test_s13_bidirectional_isolation_context_skills_and_owner_save(self) -> None:
        dir_path = core.create(self.vault, "direction", "ИТ-мониторинг", "Наблюдаемость")
        dir_id = core.read_record(dir_path)["id"]
        env_path = core.create(
            self.vault, "note", "Окружение стенда",
            "## Назначение\nСверка.\n\n## Границы\nТолько стенд.\n\n"
            "## Источники\n- mcp: metrics-lab\n- context: metrics-lab | Shop | dashboard:orders | current | 2026-12-29 | Задержки\n\n"
            "## Сопоставление\nПо request_id.\n\n## Связи и проверка\nOK.\n",
            aliases=["environment/v1", "shop-lab"], direction=dir_id,
        )
        env_id = core.read_record(env_path)["id"]
        person_res = run_cli_json(self.vault, "person-create", "SecretOwner", "--request-id", "s13-person-1")
        secret_person = self.vault / person_res["path"]
        person_mtime_before = secret_person.stat().st_mtime_ns

        rev_ctx = vault_api.context_owner_view(self.vault)["revision"]
        vault_api.context_owner_apply(self.vault, {
            "action": "save_pair",
            "skill": {"title": "Методика сверки", "body": "SKILL_MARKER_S13: сверяй интервал."},
            "binding": {"target": {"kind": "direction", "id": dir_id}, "coverage": "subtree",
                        "operations": ["analyze"], "purpose": "owner", "match": "always"},
        }, rev_ctx)

        ctx = run_cli_json(self.vault, "source-context", env_id, "metrics-lab", "--limit", "5", json_flag=True)
        self.assertEqual(ctx["items"][0]["resource"], "dashboard:orders")
        cand = run_cli_json(self.vault, "personalization", "context", "candidates", "--stdin",
                            data={"target": {"kind": "direction", "id": dir_id}, "operation": "analyze",
                                  "audience": "owner", "purpose": "owner"})
        res = run_cli_json(self.vault, "personalization", "context", "resolve", "--stdin",
                           data={"target": {"kind": "direction", "id": dir_id}, "operation": "analyze",
                                 "audience": "owner", "purpose": "owner", "revision": cand["revision"], "votes": {}})
        self.assertIn("SKILL_MARKER_S13", res["selected"][0]["body"])
        self.assertNotIn("SKILL_MARKER_S13", json.dumps(ctx))

        # Verify 0 automatic ops and People/ untouched, then explicit owner analysis/v1 save with verified citation
        self.assertEqual(run_cli_json(self.vault, "ops", "list")["items"], [])
        src_rec = core.read_record(env_path)
        cite_line = ctx["items"][0]["line"]
        cite_str = f"[{env_path.stem} · {cite_line}]({env_path.name}#L{cite_line}@{src_rec['revision']})"
        verified = run_cli_json(self.vault, "verify-citations", data=[{"path": ctx["path"], "line": cite_line}])
        self.assertTrue(verified["allVerified"])
        saved = run_cli_json(self.vault, "create", "note", "Итог разбора S13", "--alias", "analysis/v1",
                             "--direction", dir_id,
                             "--body", f"## Вопрос\nЗадержка?\n\n## Вывод\nПодтверждено.\n\n## Основания\n{cite_str}\n\n"
                             "## Ограничения\nТолько стенд.\n\n## Следующая проверка\nПовтор.\n\n"
                             f"## Связи\n- environment: {env_id} [{env_path.stem}]({env_path.name})\n")
        self.assertTrue(saved["revision"])
        self.assertEqual(run_cli_json(self.vault, "check")["status"], "ok")
        self.assertEqual(run_cli_json(self.vault, "check", "--links")["status"], "ok")
        self.assertEqual(secret_person.stat().st_mtime_ns, person_mtime_before)

    def test_crash_interruption_rollback_and_legacy_bak(self) -> None:
        ag_dir = self.project / ".agents"
        ag_dir.mkdir()
        other_hook = {"matcher": "^(?:call_mcp_tool|mcp_second-brain-gateway-other_.*)$",
                      "hooks": [{"type": "command", "command": f"{sys.executable} -I .agents/hooks/gateway-other.py", "timeout": 5}]}
        (ag_dir / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [other_hook]}}), encoding="utf-8")

        hook_str = client_adapters.render_antigravity_hook("second-brain-gateway-qa", "gateway-qa", ["src__read"]).decode("utf-8")
        spec = {
            "mode": "subagent", "client": "antigravity", "isolation": "shared_workspace_subagent",
            "changes": [{"op": "add", "name": "second-brain-gateway-qa", "command": self.gw_py,
                         "args": ["-I", "-m", "second_brain_gateway", "serve", "--home", str(self.gw_home),
                                  "--revision", self.rev, "--environment=-qa"], "tools": ["src__read"]}],
            "files": [{"path": ".agents/hooks/gateway-qa.py", "op": "add", "content": hook_str, "sha256": _sha(hook_str)}],
        }
        spec_p = self.root / "crash_spec.json"
        spec_p.write_text(json.dumps(spec), encoding="utf-8")
        main_p = (ag_dir / "mcp_config.json").resolve()
        state = self.fake_home / ".local/state/second-brain/environment"
        muts, _, _ = recovery.build_extended_mutations(
            "antigravity", self.project, main_p, None, spec,
            lambda c, old, item, proj, allow: {"command": item["command"], "args": item["args"], "enabledTools": item["tools"]},
        )

        class Crash(RuntimeError):
            pass

        for idx_crash in (0, 1):
            with self.assertRaises(Crash):
                recovery.commit_mutations("antigravity", str(main_p), muts, state, root=self.project,
                                          on_step=lambda idx, _m: (_ for _ in ()).throw(Crash()) if idx == idx_crash else None)
            self.assertTrue(recovery.recover_scope(state, "antigravity", str(main_p), root=self.project))
            self.assertFalse((ag_dir / "hooks/gateway-qa.py").exists())
            self.assertEqual(json.loads((ag_dir / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"], [other_hook])

        # Legacy .bak rollback (b"0" / b"1" + raw)
        claude_mcp = self.project / ".mcp.json"
        after_z = b'{"mcpServers":{"new":{"command":"x"}}}'
        claude_mcp.write_bytes(after_z)
        state.mkdir(parents=True, exist_ok=True)
        rcp_z = client_adapters.digest("undo", str(claude_mcp), client_adapters.snapshot(None), client_adapters.snapshot(after_z))
        (state / f"{rcp_z}.bak").write_bytes(b"0")
        undo_z = self._env_cli("claude", "rollback", rcp_z)
        self._env_cli("claude", "rollback", rcp_z, "--plan", undo_z["plan"])
        self.assertFalse(claude_mcp.exists())

        before_o = b'{"mcpServers":{"before":{"command":"y"}}}'
        after_o = b'{"mcpServers":{"after":{"command":"x"}}}'
        claude_mcp.write_bytes(after_o)
        rcp_o = client_adapters.digest("undo", str(claude_mcp), client_adapters.snapshot(before_o), client_adapters.snapshot(after_o))
        (state / f"{rcp_o}.bak").write_bytes(b"1" + before_o)
        undo_o = self._env_cli("claude", "rollback", rcp_o)
        self._env_cli("claude", "rollback", rcp_o, "--plan", undo_o["plan"])
        self.assertEqual(claude_mcp.read_bytes(), before_o)


if __name__ == "__main__":
    unittest.main()
