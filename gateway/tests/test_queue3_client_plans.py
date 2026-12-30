"""Queue 3 tests for R3.2 extended client plan generation and cross-compatibility with M3A/M3B."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from second_brain_gateway.bundle import Bundle
from second_brain_gateway.cli import execute, parser
from second_brain_gateway.client_plan import PolicyRefusalError, build_client_plan, render_antigravity_hook
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION_V2

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".agents/skills/brain-environment/scripts"
sys.path.insert(0, str(SCRIPTS))
import client_adapters  # noqa: E402
from second_brain.gateway import client_inspect, client_parsers  # noqa: E402


def _bundle() -> Bundle:
    redact_text = {
        "ruleset": "text-v1", "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
        "nationalIdProfiles": ["ru_snils", "ru_inn"], "maxDepth": 32, "maxDecodedBytes": 524288,
    }
    rule = {
        "kind": "records", "queryMode": "none", "target": "read", "description": "Read items",
        "cost": 2, "responseFormat": "json", "redactText": redact_text,
        "scopeFields": ["team"], "values": {"team": ["demo"]},
    }
    config = {
        "policyVersion": VERSION_V2, "profile": "plan-test", "sessionUnits": 40,
        "groups": {"obs": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
        "sources": {
            "src": {
                "group": "obs",
                "server": {
                    "url": "https://api.example.test/mcp",
                    "bearerEnv": "API_TOKEN",
                    "headerEnv": {"X-Workspace": "WS_ID"},
                    "sessionHeader": "X-Session",
                },
                "tools": {"read": rule},
            },
        },
        "environments": {"Catalog_TEST": ["src__read"], "-qa": ["src__read"]},
    }
    catalog = {
        "src__read": {
            "name": "read",
            "inputSchema": {"type": "object", "required": ["team"], "properties": {"team": {"type": "string"}}},
        },
    }
    return Bundle({"config": config, "catalog": catalog})


class R32ClientPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / "vault"
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.vault.mkdir()
        self.project.mkdir()
        self.bundle = _bundle()
        self.bundle.install(self.home, self.vault, "")

    def test_separate_legacy_and_client_scoped_plans(self) -> None:
        plan_legacy, sum_legacy = build_client_plan(self.home, self.bundle, "Catalog_TEST")
        self.assertEqual(set(plan_legacy), {"changes"})
        self.assertEqual(plan_legacy["changes"][0]["name"], "second-brain-gateway")
        self.assertEqual(plan_legacy["changes"][0]["env_vars"], ["API_TOKEN", "WS_ID"])
        self.assertEqual(sum_legacy["mode"], "separate")
        self.assertEqual(sum_legacy["isolation"], "separate_project")

        # Separate mode with explicit client
        codex_sep, _ = build_client_plan(self.home, self.bundle, "Catalog_TEST", client="codex", replace=True)
        self.assertEqual(codex_sep["changes"][0]["op"], "replace")
        self.assertEqual(codex_sep["changes"][0]["tools"], ["src__read"])
        self.assertEqual(codex_sep["changes"][0]["env_vars"], ["API_TOKEN", "WS_ID"])
        client_adapters.validate_plan_spec("codex", self.project, codex_sep)

        claude_sep, _ = build_client_plan(self.home, self.bundle, "Catalog_TEST", client="claude")
        self.assertNotIn("tools", claude_sep["changes"][0])
        client_adapters.validate_plan_spec("claude", self.project, claude_sep)

        ag_sep, _ = build_client_plan(self.home, self.bundle, "Catalog_TEST", client="antigravity")
        self.assertNotIn("env_vars", ag_sep["changes"][0])
        self.assertEqual(ag_sep["changes"][0]["tools"], ["src__read"])
        client_adapters.validate_plan_spec("antigravity", self.project, ag_sep)

    def test_codex_and_antigravity_subagents_allowed_by_default_with_explicit_warnings(self) -> None:
        expected = {
            "codex": ("role_subagent", {"shared_parent_permissions", "files_only", "unverified_client"}),
            "antigravity": ("shared_workspace_subagent", {"shared_parent_permissions", "hook_fallback_risk", "files_only", "unverified_client"}),
        }
        for client_name, (iso, exp_warnings) in expected.items():
            plan, summary = build_client_plan(self.home, self.bundle, "Catalog_TEST", mode="subagent", client=client_name)
            self.assertEqual(plan["isolation"], iso)
            self.assertEqual(summary["isolation"], iso)
            self.assertEqual(set(plan["warnings"]), exp_warnings)
            self.assertEqual(set(summary["warnings"]), exp_warnings)

            out = self.root / f"{client_name}.json"
            env = {**os.environ, "PYTHONSAFEPATH": "1",
                   "PYTHONPATH": f"{ROOT}{os.pathsep}{ROOT / 'gateway'}"}
            proc = subprocess.run(
                [sys.executable, "-s", "-B", "-m", "second_brain_gateway", "client",
                 "--home", str(self.home), "--revision", self.bundle.revision,
                 "--environment", "Catalog_TEST", "--mode", "subagent", "--client", client_name,
                 "--out", str(out)],
                capture_output=True, text=True, env=env, timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.is_file())
            cli_sum = json.loads(proc.stdout)
            self.assertEqual(cli_sum["isolation"], iso)
            self.assertEqual(set(cli_sum["warnings"]), exp_warnings)

    def test_claude_codex_and_antigravity_subagent_plans_match_adapters_and_inspect(self) -> None:
        # 1. Claude subagent
        claude_plan, claude_sum = build_client_plan(
            self.home, self.bundle, "-qa", mode="subagent", client="claude", session_units="12",
        )
        self.assertEqual(claude_plan["changes"], [])
        self.assertEqual(claude_plan["isolation"], "isolated_subagent")
        self.assertEqual(claude_sum["agentName"], "gateway-qa")
        client_adapters.validate_plan_spec("claude", self.project, claude_plan)
        f_claude = claude_plan["files"][0]
        self.assertEqual(f_claude["path"], ".claude/agents/gateway-qa.md")
        self.assertEqual(f_claude["sha256"], hashlib.sha256(f_claude["content"].encode("utf-8")).hexdigest())
        parsed_adapter = client_adapters.validate_claude_agent_md(f_claude["path"], f_claude["content"].encode("utf-8"))
        self.assertEqual(parsed_adapter["tools"], ["src__read"])
        self.assertEqual(parsed_adapter["environment"], "-qa")
        fm = client_parsers.parse_yaml_frontmatter(f_claude["content"])
        self.assertTrue(fm["omitClaudeMd"])

        # 2. Codex subagent (allowed by default; --allow-unverified-subagent remains accepted)
        codex_plan, codex_sum = build_client_plan(
            self.home, self.bundle, "Catalog_TEST", mode="subagent", client="codex",
        )
        self.assertEqual(codex_plan["isolation"], "role_subagent")
        self.assertEqual(codex_sum["agentName"], "gateway-catalog-test")
        client_adapters.validate_plan_spec("codex", self.project, codex_plan)
        self.assertEqual(codex_plan["agentRoles"][0]["config_file"], "agents/gateway-catalog-test.toml")
        f_codex = codex_plan["files"][0]
        parsed_toml = client_adapters.validate_codex_agent_toml(f_codex["path"], f_codex["content"].encode("utf-8"))
        self.assertEqual(parsed_toml["name"], "gateway-catalog-test")

        # 3. Antigravity subagent (allowed by default; --allow-unverified-subagent remains accepted)
        ag_plan, ag_sum = build_client_plan(
            self.home, self.bundle, "-qa", mode="subagent", client="antigravity",
            allow_unverified_subagent=True,
        )
        self.assertEqual(ag_plan["isolation"], "shared_workspace_subagent")
        self.assertEqual(ag_sum["agentName"], "gateway-qa")
        client_adapters.validate_plan_spec("antigravity", self.project, ag_plan)
        self.assertEqual(ag_plan["changes"][0]["env_vars"], ["API_TOKEN", "WS_ID"])
        hook_file = ag_plan["files"][0]
        self.assertEqual(hook_file["path"], ".agents/hooks/gateway-qa.py")
        hook_bytes = hook_file["content"].encode("utf-8")
        self.assertEqual(hook_bytes, render_antigravity_hook("second-brain-gateway-qa", "gateway-qa", ["src__read"]))
        self.assertEqual(hook_bytes, client_adapters.render_antigravity_hook("second-brain-gateway-qa", "gateway-qa", ["src__read"]))
        self.assertEqual(hook_bytes, client_inspect.render_antigravity_hook("second-brain-gateway-qa", "gateway-qa", ["src__read"]))

        # --replace only changes internal op and never overwrites --out
        out = self.root / "out.json"
        res1 = asyncio.run(execute(parser().parse_args([
            "client", "--home", str(self.home), "--revision", self.bundle.revision,
            "--environment=-qa", "--mode", "subagent", "--client", "claude",
            "--replace", "--out", str(out),
        ])))
        assert res1 is not None
        written = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(written["files"][0]["op"], "replace")
        with self.assertRaises(FileExistsError):
            asyncio.run(execute(parser().parse_args([
                "client", "--home", str(self.home), "--revision", self.bundle.revision,
                "--environment=-qa", "--mode", "subagent", "--client", "claude",
                "--replace", "--out", str(out),
            ])))


if __name__ == "__main__":
    unittest.main()
