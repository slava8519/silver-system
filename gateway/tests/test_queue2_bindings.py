"""Queue 2 tests for R3.1 named bindings, slugs, collisions, and strict CLI launch parsing."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from contextlib import redirect_stderr

from second_brain_gateway.bundle import Bundle
from second_brain_gateway.cli import execute, main, parser
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION_V2
from second_brain_gateway.launch import (
    canonical_launch_args,
    parse_session_units,
    resolve_binding_names,
    slug_for_environment,
    validate_serve_argv,
)

ROOT = Path(__file__).resolve().parents[2]


def _multi_env_bundle(envs: dict[str, list[str]] | None = None) -> Bundle:
    redact_text = {
        "ruleset": "text-v1", "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
        "nationalIdProfiles": ["ru_snils", "ru_inn"], "maxDepth": 32, "maxDecodedBytes": 524288,
    }
    rule = {
        "kind": "records", "queryMode": "none", "target": "read", "description": "Read",
        "cost": 2, "responseFormat": "json", "redactText": redact_text,
        "scopeFields": ["team"], "values": {"team": ["demo"]},
    }
    tool_schema = {
        "name": "read",
        "inputSchema": {"type": "object", "required": ["team"], "properties": {"team": {"type": "string"}}},
    }
    env_map = envs or {"Catalog_TEST": ["src__read"], "Catalog_PROD": ["src__read"], "-qa": ["src__read"]}
    config = {
        "policyVersion": VERSION_V2, "profile": "multi-env", "sessionUnits": 40,
        "groups": {"obs": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
        "sources": {"src": {"group": "obs", "server": {"url": "https://api.example.test/mcp"}, "tools": {"read": rule}}},
        "environments": env_map,
    }
    return Bundle({"config": config, "catalog": {"src__read": tool_schema}})


class R31NamedBindingsTests(unittest.TestCase):
    def test_slug_generation_truncation_and_empty_failures(self) -> None:
        self.assertEqual(slug_for_environment("Catalog_TEST"), "catalog-test")
        self.assertEqual(slug_for_environment("-qa"), "qa")
        long_env = "very_long_environment_identifier_exceeding_forty_three_characters"
        long_slug = slug_for_environment(long_env)
        self.assertEqual(len(long_slug), 43)
        self.assertTrue(long_slug.startswith("very-long-environment-identifier-e-"))
        for empty_env in ("___", "---", "-_-"):
            with self.assertRaisesRegex(ValueError, "^policy$"):
                slug_for_environment(empty_env)

    def test_separate_and_subagent_resolution_and_collisions(self) -> None:
        envs = {"Catalog_TEST": ["src__read"], "Catalog_PROD": ["src__read"], "-qa": ["src__read"]}
        # In separate mode without --name, server name ALWAYS defaults to second-brain-gateway
        self.assertEqual(resolve_binding_names(envs, "Catalog_TEST", mode="separate"), ("second-brain-gateway", None))
        self.assertEqual(
            resolve_binding_names(envs, "Catalog_PROD", mode="separate", name="second-brain-gateway-prod"),
            ("second-brain-gateway-prod", None),
        )
        with self.assertRaisesRegex(ValueError, "^policy$"):
            resolve_binding_names(envs, "Catalog_TEST", mode="separate", agent_name="gateway-test")

        # Subagent defaults & leading dash
        self.assertEqual(
            resolve_binding_names(envs, "Catalog_TEST", mode="subagent"),
            ("second-brain-gateway-catalog-test", "gateway-catalog-test"),
        )
        self.assertEqual(
            resolve_binding_names(envs, "-qa", mode="subagent"),
            ("second-brain-gateway-qa", "gateway-qa"),
        )

        # Colliding auto-slug across environments requires explicit unique --name / --agent-name
        colliding = {"Catalog_TEST": ["src__read"], "catalog-test": ["src__read"]}
        with self.assertRaisesRegex(ValueError, "^policy$"):
            resolve_binding_names(colliding, "Catalog_TEST", mode="subagent")
        with self.assertRaisesRegex(ValueError, "^policy$"):
            resolve_binding_names(colliding, "Catalog_TEST", mode="subagent", name="second-brain-gateway-unique")
        self.assertEqual(
            resolve_binding_names(colliding, "Catalog_TEST", mode="subagent",
                                  name="second-brain-gateway-unique", agent_name="gateway-unique"),
            ("second-brain-gateway-unique", "gateway-unique"),
        )

        # Empty-slug env succeeds in subagent mode only with explicit --name and --agent-name
        empty_envs = {"___": ["src__read"], "other": ["src__read"]}
        with self.assertRaisesRegex(ValueError, "^policy$"):
            resolve_binding_names(empty_envs, "___", mode="subagent")
        self.assertEqual(
            resolve_binding_names(empty_envs, "___", mode="subagent",
                                  name="second-brain-gateway-x", agent_name="gateway-x"),
            ("second-brain-gateway-x", "gateway-x"),
        )

        # Forbidden agent names (case-insensitive)
        for bad_agent in ("default", "worker", "explorer", "self", "Explore", "Plan", "general-purpose"):
            with self.assertRaisesRegex(ValueError, "^policy$"):
                resolve_binding_names(envs, "Catalog_TEST", mode="subagent", agent_name=bad_agent)

    def test_canonical_launch_vector_and_strict_serve_cli_parsing(self) -> None:
        rev = "a" * 64
        home = Path("/tmp/gw-home")
        self.assertEqual(
            canonical_launch_args(home, rev, "-qa", session_units=20),
            ["-I", "-m", "second_brain_gateway", "serve", "--home", str(home.absolute()),
             "--revision", rev, "--environment=-qa", "--session-units", "20"],
        )
        self.assertEqual(
            canonical_launch_args(home, rev, "Catalog_TEST"),
            ["-I", "-m", "second_brain_gateway", "serve", "--home", str(home.absolute()),
             "--revision", rev, "--environment", "Catalog_TEST"],
        )
        parsed = validate_serve_argv(["--home", str(home), "--revision", rev, "--environment=-qa", "--session-units", "20"])
        self.assertEqual(parsed["environment"], "-qa")
        self.assertEqual(parsed["session_units"], 20)

        for bad_tokens in (
            ["--home", str(home), "--revision", rev, "--environment", "-qa"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--home", str(home)],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--environment", "qa"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--session-units", "5", "--session-units", "6"],
            ["--home=" + str(home), "--revision", rev, "--environment", "qa"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--session-units=5"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--vault", "/tmp/v"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--vault=/tmp/v"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--session-units"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--session-units", "0"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--session-units", "abc"],
            ["--home", str(home), "--revision", rev, "--environment", "qa", "--session-units", str(10**9 + 1)],
        ):
            with self.subTest(bad_tokens=bad_tokens), self.assertRaisesRegex(ValueError, "^policy$"):
                validate_serve_argv(bad_tokens)

        for bad_units in ("0", "-1", "abc", "", str(10**9 + 1), True):
            with self.assertRaisesRegex(ValueError, "^policy$"):
                parse_session_units(bad_units)

        # allow_abbrev=False rejects abbreviated flags on root & subcommands
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser().parse_args(["client", "--env", "Catalog_TEST", "--rev", rev, "--out", "/tmp/o.json"])

        # CLI subprocess serve with invalid flags emits {"error":"policy"} JSON on stderr + exit 2
        env = {**__import__("os").environ, "PYTHONSAFEPATH": "1",
               "PYTHONPATH": f"{ROOT}{__import__('os').pathsep}{ROOT / 'gateway'}"}
        proc = subprocess.run(
            [sys.executable, "-s", "-B", "-m", "second_brain_gateway", "serve",
             "--home", str(home), "--revision", rev, "--environment", "qa", "--vault=/tmp/v"],
            capture_output=True, text=True, env=env, timeout=10,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stderr), {"error": "policy"})

        # client with --environment=-qa writes valid canonical launch vector
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault, st_home = base / "vault", base / "state"
            vault.mkdir()
            b = _multi_env_bundle()
            b.install(st_home, vault, "")
            out = base / "plan.json"
            res = asyncio.run(execute(parser().parse_args([
                "client", "--home", str(st_home), "--revision", b.revision,
                "--environment=-qa", "--out", str(out), "--session-units", "10",
            ])))
            assert res is not None
            self.assertEqual(res["server"], "second-brain-gateway")
            plan = json.loads(out.read_text(encoding="utf-8"))
            self.assertIn("--environment=-qa", plan["changes"][0]["args"])
            self.assertEqual(plan["changes"][0]["args"][-2:], ["--session-units", "10"])

            # Invalid --session-units in client exits 2 with JSON error and does not write --out
            bad_out = base / "bad.json"
            proc2 = subprocess.run(
                [sys.executable, "-s", "-B", "-m", "second_brain_gateway", "client",
                 "--home", str(st_home), "--revision", b.revision,
                 "--environment", "Catalog_TEST", "--out", str(bad_out), "--session-units", "abc"],
                capture_output=True, text=True, env=env, timeout=10,
            )
            self.assertEqual(proc2.returncode, 2)
            self.assertEqual(json.loads(proc2.stderr), {"error": "policy"})
            self.assertFalse(bad_out.exists())


if __name__ == "__main__":
    unittest.main()
