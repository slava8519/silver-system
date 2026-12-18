"""Private trial with three synthetic directions and completely isolated client files."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[2]
EDITOR = ROOT / ".agents/skills/brain-environment/scripts/environment.py"


class SetupTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name).resolve()
        self.project = self.work / "client"
        self.project.mkdir()
        self.vault = self.work / "notes"
        self.folder = self.work / "private"
        self.home = self.work / "home"
        self.home.mkdir()
        self.env = {"HOME": str(self.home), "PATH": os.defpath,
                    "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "gateway")]),
                    "PYTHONSAFEPATH": "1",
                    "SECOND_BRAIN_GATEWAY_HOME": str(self.work / "state")}

    def run_command(self, *args: object, ok: bool = True) -> dict:
        proc = subprocess.run([sys.executable, "-s", "-B", *map(str, args)], cwd=self.work, env=self.env,
                              timeout=45, capture_output=True, text=True)
        self.assertEqual(proc.returncode == 0, ok, proc.stderr)
        return json.loads(proc.stdout if ok else proc.stderr)

    def cli(self, *args: object, ok: bool = True) -> dict:
        return self.run_command("-m", "second_brain_gateway", *args, ok=ok)

    def discover_command(self, *args: object) -> dict:
        code = "\n".join([
            "import os, sys",
            "from pathlib import Path",
            "sys.path.insert(0, str(Path(sys.argv[1]).parent))",
            "import catalog, environment",
            "real = catalog.discover_stdio",
            "def wrapped(cmd, argv, variables, timeout=15, *, cwd=None):",
            "    patched = ['-s', *argv[1:]] if argv[:1] == ['-I'] else list(argv)",
            "    merged = {'PYTHONPATH': os.environ['PYTHONPATH'], 'PYTHONSAFEPATH': '1', **variables}",
            "    return real(cmd, patched, merged, timeout=timeout, cwd=cwd)",
            "catalog.discover_stdio = wrapped",
            "sys.argv = sys.argv[1:]",
            "sys.exit(environment.main())",
        ])
        return self.run_command("-c", code, *args)

    async def verify(self, entry: dict) -> None:
        self.assertEqual(entry["args"][0], "-I")
        async with asyncio.timeout(30), stdio_client(StdioServerParameters(
                command=entry["command"], args=["-s", *entry["args"][1:]], cwd=self.project, env=self.env)) as streams:
            async with ClientSession(*streams) as client:
                hello = await client.initialize()
                self.assertIsNone(hello.instructions)
                self.assertIsNone(hello.capabilities.resources)
                self.assertIsNone(hello.capabilities.prompts)
                self.assertEqual([tool.name for tool in (await client.list_tools()).tools], ["logs__events"])
                params = dict(service="assembly", limit=3)
                bad = await client.call_tool("logs__events", {**params, "limit": 500})
                self.assertTrue(bad.isError)
                reply = await client.call_tool("logs__events", params)
                self.assertFalse(reply.isError)
                self.assertEqual(reply.structuredContent["items"], [{"event": i} for i in range(3)])
                self.assertNotIn("internal", str(reply))

    def test_from_policy_to_single_connection_and_pause(self) -> None:
        self.run_command(ROOT / "examples/analyst_vault.py", self.vault)
        subprocess.run([sys.executable, "-s", ROOT / "gateway/examples/events.py", "--out", self.folder],
                       env=self.env, cwd=self.work, timeout=30, check=True)
        policy = self.folder / "policy.json"
        snapshot = self.folder / "trial.lock"
        change = self.folder / "change.json"
        self.cli("inspect", "--server", self.folder / "server.json", "--out", self.folder / "fields.json")
        self.cli("lint", "--config", policy)
        digest = self.cli("pin", "--config", policy, "--out", snapshot)["revision"]
        self.assertEqual(json.loads(snapshot.read_text())["config"]["sources"]["logs"]["server"]["cwd"], str(self.work))
        checked = self.cli("check", "--lock", snapshot, "--environment", "sample", "--cases", self.folder / "cases.json")
        self.assertEqual(checked["revision"], digest)
        self.assertEqual(checked["decisions"][1]["reason"], "rows")
        activate = ["activate", "--vault", self.vault, "--lock", snapshot, "--revision"]
        self.assertEqual(self.cli(*activate, "0"*64, ok=False), {"error": "stale_lock"})
        self.cli(*activate, digest)
        self.cli("client", "--revision", digest, "--environment", "sample", "--out", change)
        entry, = json.loads(change.read_text())["changes"]
        self.assertEqual(entry["name"], "second-brain-gateway")
        self.assertNotIn("--vault", entry["args"])
        self.assertNotIn(str(self.vault), str(entry))
        for client in ("codex", "claude", "antigravity"):
            editor = (EDITOR, "--client", client, "--project", self.project)
            preview = self.run_command(*editor, "plan", change)
            result = self.run_command(*editor, "apply", change, "--plan", preview["plan"])
            server, = self.run_command(*editor, "list")["servers"]
            self.assertEqual(server["name"], "second-brain-gateway")
            catalog = self.folder / f"{client}.json"
            probe = self.discover_command(*editor, "discover", "--allow-stdio", "--source", "logs", "--server",
                                          entry["name"], "--revision", server["revision"], "--output", catalog)
            self.assertEqual(probe["toolCount"], 1)
            undo = (*editor, "rollback", result["receipt"])
            self.run_command(*undo, "--plan", self.run_command(*undo)["plan"])
            self.assertFalse(self.run_command(*editor, "list")["servers"])
        asyncio.run(self.verify(entry))
        status = self.cli("status", "--vault", self.vault)
        self.assertEqual(status["active"], digest)
        self.assertEqual([event["outcome"] for event in status["events"]], ["ok", "denied"])
        for action in ("pause", "resume"):
            status = self.cli(action, "--vault", self.vault, "--source", "logs", "--state", status["revision"])
            self.assertEqual(status["paused"], action == "pause")
