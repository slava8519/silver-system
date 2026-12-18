"""Private trial with three synthetic directions and completely isolated client files."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import tomllib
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
                await client.initialize()
                self.assertEqual([tool.name for tool in (await client.list_tools()).tools], ["notes__find"])
                params = dict(type="note", match="environment/v1", limit=3)
                bad = await client.call_tool("notes__find", {**params, "limit": 500})
                self.assertTrue(bad.isError)
                reply = await client.call_tool("notes__find", params)
                self.assertFalse(reply.isError)
                self.assertEqual(len(reply.structuredContent["items"]), 3)

    async def verify_daily(self, entry: dict, note: str | None) -> str:
        self.assertEqual(entry["args"][0], "-I")
        params = StdioServerParameters(
            command=entry["command"], args=["-s", *entry["args"][1:]], cwd=self.project, env=self.env,
        )
        async with asyncio.timeout(30), stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            catalog = await client.list_tools()
            self.assertEqual(len(catalog.tools), 23)
            if note is None:
                saved = await client.call_tool("record_write", dict(
                    action="create", title="Пример", type="note", body="Сверить этот текст.", request_id="example",
                ))
                self.assertFalse(saved.isError)
                note = saved.structuredContent["id"]
            reply = await client.call_tool("record_get", dict(id=note))
            self.assertFalse(reply.isError)
            self.assertEqual(reply.structuredContent["id"], note)
            self.assertIn("Сверить этот текст.", reply.structuredContent["body"])
            return note

    def test_daily_migration_uses_each_native_file_and_reopens_new_note_after_rollback(self) -> None:
        self.run_command("-m", "second_brain", "--vault", self.vault, "init", "--with-skills")
        installed = self.vault / EDITOR.relative_to(ROOT)
        self.folder.mkdir(mode=0o700)
        snapshot, change, direct = (self.folder / name for name in ("local.lock", "change.json", "direct.json"))
        preview = self.cli("prepare", "--vault", self.vault, "--out", snapshot, "--core-python", sys.executable)
        revision = preview["revision"]
        self.cli("activate", "--vault", self.vault, "--lock", snapshot, "--revision", revision)
        self.cli("client", "--revision", revision, "--environment", "daily", "--out", change)
        direct.write_text(json.dumps({"changes": [{
            "name": "second-brain", "op": "add", "command": sys.executable,
            "args": ["-I", "-m", "second_brain.mcp_server", "--vault", str(self.vault)],
        }]}))
        note = None
        for client in ("codex", "claude", "antigravity"):
            editor = (installed, "--client", client, "--project", self.project)
            plan = self.run_command(*editor, "plan", direct)
            self.run_command(*editor, "apply", direct, "--plan", plan["plan"])
            path = Path(plan["config"])
            before = path.read_bytes()
            switch = (*editor, "switch", change, "--vault", self.vault)
            migration = self.run_command(*switch)
            result = self.run_command(*switch, "--plan", migration["plan"])
            self.assertFalse(self.run_command(*switch)["changed"])
            enabled = [s["name"] for s in self.run_command(*editor, "list")["servers"] if s["enabledInFile"]]
            self.assertEqual(enabled, ["second-brain-gateway"])
            for name in ("second-brain-gateway", "second-brain"):
                if name == "second-brain":
                    undo = (*editor, "rollback", result["receipt"])
                    self.run_command(*undo, "--plan", self.run_command(*undo)["plan"])
                    self.assertEqual(path.read_bytes(), before)
                data = path.read_text(encoding="utf-8")
                servers = tomllib.loads(data)["mcp_servers"] if client == "codex" else json.loads(data)["mcpServers"]
                note = asyncio.run(self.verify_daily(servers[name], note))

    def test_from_policy_to_single_connection_and_pause(self) -> None:
        self.run_command(ROOT / "examples/analyst_vault.py", self.vault)
        subprocess.run([sys.executable, "-s", ROOT / "gateway/examples/notes.py", self.vault, self.folder],
                       env=self.env, cwd=self.work, timeout=30, check=True)
        policy = self.folder / "policy.json"
        server_file = self.folder / "server.json"
        server_spec = json.loads(server_file.read_text(encoding="utf-8"))
        self.assertEqual(server_spec["args"][0], "-I")
        server_spec["args"] = [
            "-I", "-c",
            f"import sys; sys.path.insert(0, {str(ROOT)!r}); from second_brain.mcp_server import main; raise SystemExit(main())",
            *server_spec["args"][3:],
        ]
        server_file.write_text(json.dumps(server_spec), encoding="utf-8")
        policy_spec = json.loads(policy.read_text(encoding="utf-8"))
        policy_spec["sources"]["notes"]["server"] = server_spec
        policy.write_text(json.dumps(policy_spec), encoding="utf-8")
        snapshot = self.folder / "trial.lock"
        change = self.folder / "change.json"
        self.cli("inspect", "--server", server_file, "--out", self.folder / "fields.json")
        self.cli("lint", "--config", policy)
        digest = self.cli("pin", "--config", policy, "--out", snapshot)["revision"]
        self.assertEqual(json.loads(snapshot.read_text())["config"]["sources"]["notes"]["server"]["cwd"], str(self.work))
        checked = self.cli("check", "--lock", snapshot, "--environment", "sample", "--cases", self.folder / "cases.json")
        self.assertEqual(checked["revision"], digest)
        self.assertEqual(checked["decisions"][1]["reason"], "rows")
        activate = ["activate", "--vault", self.vault, "--lock", snapshot, "--revision"]
        self.assertEqual(self.cli(*activate, "0"*64, ok=False), {"error": "stale_lock"})
        self.cli(*activate, digest)
        self.cli("client", "--revision", digest, "--environment", "sample", "--out", change)
        entry, = json.loads(change.read_text())["changes"]
        self.assertEqual(entry["name"], "second-brain-gateway")
        for client in ("codex", "claude", "antigravity"):
            editor = (EDITOR, "--client", client, "--project", self.project)
            preview = self.run_command(*editor, "plan", change)
            self.run_command(*editor, "apply", change, "--plan", preview["plan"])
            server, = self.run_command(*editor, "list")["servers"]
            self.assertEqual(server["name"], "second-brain-gateway")
            catalog = self.folder / f"{client}.json"
            probe = self.discover_command(*editor, "discover", "--allow-stdio", "--source", "notes", "--server",
                                          entry["name"], "--revision", server["revision"], "--output", catalog)
            self.assertEqual(probe["toolCount"], 1)
        asyncio.run(self.verify(entry))
        status = self.cli("status", "--vault", self.vault)
        self.assertEqual(status["active"], digest)
        self.assertEqual([event["outcome"] for event in status["events"]], ["ok", "denied"])
        for action in ("pause", "resume"):
            status = self.cli(action, "--vault", self.vault, "--source", "notes", "--state", status["revision"])
            self.assertEqual(status["paused"], action == "pause")
