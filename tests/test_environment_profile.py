"""Verify live discovery and private bindings from a different working directory."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from examples.analyst_vault import generate

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".agents/skills/brain-environment/scripts"


class EnvironmentProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.home.mkdir()
        self.project.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        CODEX_HOME=str(self.home / ".codex"), PYTHONDONTWRITEBYTECODE="1")
        self.base = ["--client", "antigravity", "--project", str(self.project)]
        self.config = self.project / ".agents/mcp_config.json"
        self.spec = self.root / "changes.json"
        self.file = self.root / "catalog.json"
        self.profile = self.root / "profile.json"

    def run_script(self, script: str, *args: str, status: int = 0) -> dict:
        run = subprocess.run([sys.executable, "-IB", str(SCRIPT / script), *args], env=self.env, cwd=self.root,
                             capture_output=True, timeout=30)
        self.assertEqual(run.returncode, status, run.stderr[:500])
        return json.loads(run.stderr if status == 2 else run.stdout)

    def cli(self, *args: str, status: int = 0) -> dict:
        return self.run_script("environment.py", *self.base, *args, status=status)

    def apply(self, **change: object) -> str:
        self.spec.write_text(json.dumps({"changes": [change]}))
        plan = self.cli("plan", str(self.spec))["plan"]
        result = self.cli("apply", str(self.spec), "--plan", plan)
        return result["changes"][0]["after"]["revision"]

    def test_scoped_live_catalog_and_changed_tool_and_server(self) -> None:
        vault = self.root / "test-vault"
        environment = generate(vault)["environments"]["scent-lab"]
        revision = self.apply(name="samples", op="add", command=sys.executable, cwd=str(ROOT),
                              args=["-B", "-m", "second_brain.mcp_server", "--vault", str(vault)],
                              tools=["record_get"])
        discovery = ["discover", "--server", "samples", "--source", "records", "--output", str(self.file)]
        self.cli(*discovery, "--revision", "0" * 64, "--allow-stdio", status=2)
        self.assertFalse(self.file.exists())
        report = self.cli(*discovery, "--revision", revision, "--allow-stdio")
        self.assertEqual(report["toolCount"], 1)
        if os.name == "posix":
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.cli(*discovery, "--revision", revision, "--allow-stdio", status=2)
        info = self.run_script("catalog.py", "inspect", str(self.file))
        tool, = info["tools"]
        self.assertEqual(tool["tool"], "record_get")
        self.assertIn("id", tool["fields"])
        operation = dict(source="records", tool="record_get", params={"sample": "id"}, sha256=tool["sha256"])
        data = dict(environment=environment, bindings=dict(records=dict(server="samples", revision=revision)),
                    operations=dict(read=operation))
        self.profile.write_text(json.dumps(data))
        command = ["check", str(self.profile), str(self.file), "--environment"]
        self.assertTrue(self.cli(*command, environment)["complete"])
        exported = json.loads(self.file.read_bytes())
        self.assertEqual(exported["records"]["serverRevision"], revision)
        exported["records"]["serverRevision"] = "b" * 64
        self.file.write_text(json.dumps(exported))
        stale = self.cli(*command, environment, status=1)
        self.assertEqual(stale["operations"]["read"]["binding"], "stale_catalog")
        exported["records"]["serverRevision"] = revision
        self.file.write_text(json.dumps(exported))
        self.assertEqual(self.cli(*command, "other", status=1)["reason"], "environment_mismatch")
        changed = json.loads(self.file.read_bytes())
        changed["records"]["tools"][0]["inputSchema"]["properties"]["new"] = {"type": "string"}
        self.file.write_text(json.dumps(changed))
        self.assertEqual(self.cli(*command, environment, status=1)["operations"]["read"]["reason"], "schema_changed")
        self.apply(name="samples", op="disable")
        self.assertEqual(self.cli(*command, environment, status=1)["operations"]["read"]["binding"], "disabled_server")
        self.apply(name="samples", op="replace", url="https://library.example.test/mcp", tools=["find"])
        self.apply(name="samples", op="enable")
        self.assertEqual(self.cli(*command, environment, status=1)["operations"]["read"]["binding"], "tool_blocked")

    def test_schema_match_cannot_hide_swapped_server_or_unbound_key(self) -> None:
        revision = self.apply(name="library", op="add", url="https://old.example.test/mcp")
        fields = {"query": {"type": ["string", "null"], "default": "not-for-display"}}
        self.file.write_text(json.dumps(dict(docs=dict(tools=[dict(name="find", inputSchema=dict(
            type="object", properties=fields))]))))
        schema = self.run_script("catalog.py", "inspect", str(self.file), "--tool", "find")["tools"][0]
        self.assertEqual(schema["parameters"]["query"], dict(types=["null", "string"], hasDefault=True))
        self.assertFalse(schema["hasOutputSchema"])
        self.assertNotIn("not-for-display", json.dumps(schema))
        self.assertNotIn("old.example.test", json.dumps(self.cli("list")))
        self.apply(name="library", op="replace", url="https://other.example.test/mcp")
        for bindings, reason in (({}, "unbound_source"), (dict(docs=dict(server="library", revision=revision)),
                                                        "changed_server")):
            op = dict(source="docs", tool="find", params={}, sha256=schema["sha256"])
            self.profile.write_text(json.dumps(dict(environment="trip", bindings=bindings, operations=dict(search=op))))
            result = self.cli("check", str(self.profile), str(self.file), "--environment", "trip", status=1)
            self.assertEqual(result["operations"]["search"]["binding"], reason)
            self.assertFalse(result["complete"])
