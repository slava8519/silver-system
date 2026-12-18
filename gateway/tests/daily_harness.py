"""Small real-stdio driver. All approval and writes here target disposable synthetic vaults."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from second_brain.core import api as core
from second_brain.gateway import api
from second_brain_gateway.bundle import Bundle, prepare
from second_brain_gateway.cli import changes
from second_brain_gateway.policy import compact, digest

Json = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]


class Stdio:
    def __init__(self) -> None:
        self.seq = 0
        self.proc: asyncio.subprocess.Process
        self.hello: Json

    async def start(self, vault: Path, home: Path, snapshot: Bundle | None = None, mode: str = "daily") -> None:
        args = (changes(home, snapshot, mode, False)["changes"][0]["args"] if snapshot
                else ["-s", "-m", "second_brain.mcp_server", "--vault", str(vault)])
        if args[:1] == ["-I"]:
            args = ["-s", *args[1:]]
        env = {"HOME": str(home.parent), "PATH": os.defpath,
               "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "gateway")]),
               "PYTHONSAFEPATH": "1",
               "SECOND_BRAIN_GATEWAY_HOME": str(home),
               "SECOND_BRAIN_GATEWAY_NO_BROWSER": "1"}
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, *args, cwd=vault, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, limit=32 * 1024 * 1024,
        )
        self.hello = (await self.request("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "tests", "version": "1"},
        }))["result"]
        await self.request("notifications/initialized", {}, notify=True)

    async def request(self, method: str, params: Json, *, notify: bool = False) -> Json:
        self.seq += 1
        data = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            data["id"] = self.seq
        assert self.proc.stdin and self.proc.stdout
        self.proc.stdin.write((compact(data) + "\n").encode())
        await self.proc.stdin.drain()
        if notify:
            return {}
        while True:
            line = await asyncio.wait_for(self.proc.stdout.readline(), 45)
            if not line:
                raise RuntimeError("Unexpected EOF")
            response = json.loads(line)
            if response.get("id") == self.seq:
                return response

    async def invoke(self, tool: str, args: Json) -> Json:
        result = await self.request("tools/call", {"name": tool, "arguments": args})
        return result["result"]

    async def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), 10)
        finally:
            if self.proc.returncode is None:
                self.proc.kill()
                await self.proc.wait()


class DailyHarness(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.vault = core.initialize(self.base / "База B", language="ru")
        self.home = self.base / "state"
        self.snapshot = prepare(self.vault, lang="ru")
        self.snapshot.install(self.home, self.vault, "")
        self.covered: set[tuple[str, str]] = set()
        self.client = Stdio()
        self.addAsyncCleanup(self.client.close)
        await self.client.start(self.vault, self.home, self.snapshot)

    def approve(self, tool: str, args: Json, text: str) -> str:
        self.assertTrue(text.startswith("gateway/confirmation_required."))
        request_id, raw = text.split("Request ", 1)[1].split("\n", 1)
        self.assertRegex(request_id, re.compile("^[0-9a-f]{24}$"))
        if args.get("action") == "close_with_cascade":
            revision = json.loads(raw)[1]["cascadeRevision"]
            self.assertRegex(revision, "^[0-9a-f]{64}$")
            args = dict(args, cascadeRevision=revision)
        self.assertEqual(raw, compact([tool, args]))
        current = api.status(self.home, self.vault)
        api.review(self.home, self.vault, current["revision"], request_id, confirmation=digest([tool, args]))
        return request_id

    async def call(self, tool: str, **args: Any) -> Json:
        reply = await self.client.invoke(tool, args)
        text = reply["content"][0]["text"]
        if reply.get("isError") and text.startswith("gateway/confirmation_required."):
            self.approve(tool, args, text)
            reply = await self.client.invoke(tool, args)
        self.assertFalse(reply.get("isError"), (tool, args.get("action"), reply["content"][0]["text"][:300]))
        self.assertEqual(json.loads(reply["content"][0]["text"]), reply["structuredContent"])
        self.covered.add((tool, args.get("action", "")))
        return reply["structuredContent"]

    async def error(self, tool: str, **args: Any) -> str:
        reply = await self.client.invoke(tool, args)
        self.assertTrue(reply.get("isError"), (tool, args.get("action")))
        return reply["content"][0]["text"]
