"""Loopback and subprocess tests of the real MCP client and server transports."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from second_brain_gateway import wire

_TOOL = {"name": "read", "inputSchema": {"type": "object"}}
_HELLO = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "fixture", "version": "1"},
          "capabilities": {"tools": {}}}

# This deliberately emits a message to stderr. Neither credentials nor diagnostics
# should be sent to a different source or printed by the gateway.
_STDIO_FIXTURE = """
import os, json, sys
from pathlib import Path
sys.stderr.write("diagnostic " + os.environ["WIRE_TOKEN"])
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg["method"] == "initialize":
        result = %r
    elif msg["method"] == "tools/list":
        result = {"tools": [%r]}
    elif msg["method"] == "tools/call":
        Path("called").touch()
        ok = "WIRE_OTHER" not in os.environ and os.environ["WIRE_TOKEN"] == "red"
        result = {"content": [{"type":"text", "text":"ok" if ok else "bad environment"}]}
    print(json.dumps({"jsonrpc":"2.0", "id":msg["id"], "result":result}),flush=True)
""" % (_HELLO, _TOOL)

_LOCAL_SERVER = """
import sys, asyncio
sys.path.insert(0,sys.argv[1])
from second_brain_gateway import wire
async def invoke(name,args):
    if args.get("fail"):
        raise ValueError("private message")
    return {"content":[{"type":"text","text":name}]}
asyncio.run(wire.serve([%r],invoke))
""" % _TOOL


@contextmanager
def _http() -> Iterator[tuple[str, list[str]]]:
    actions: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_error(405)

        def do_DELETE(self) -> None:
            actions.append(self.path + ":delete")
            time.sleep(10)  # Simulate an unresponsive session teardown, on a daemon thread.

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.headers.get("Authorization") != "Bearer local-fixture":
                self.send_error(403)
                return
            actions.append(self.path + ":" + body["method"])
            if self.path == "/moved":
                self.send_response(307)
                self.send_header("Location", "/target")
                self.end_headers()
                return
            if "id" not in body:
                self.send_response(202)
                self.end_headers()
                return
            result: dict[str, Any]
            if body["method"] == "initialize":
                result = _HELLO
            elif body["method"] == "tools/list":
                if self.path == "/stall":
                    time.sleep(10)
                    return
                cursor = body.get("params", {}).get("cursor")
                if self.path == "/repeat" or not cursor:
                    result = {"tools": [], "nextCursor": "again"}
                else:
                    result = {"tools": [_TOOL] * (2 if self.path == "/duplicate" else 1)}
            elif body["method"] == "tools/call":
                name = body["params"]["arguments"]["item"]
                result = {"content": [{"type": "text", "text": name}]}
            else:
                self.send_error(405)
                return
            data = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
            self.send_response(200)
            if self.path == "/stall":
                self.send_header("Mcp-Session-Id", "test-session")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}", actions
        finally:
            httpd.shutdown()
            worker.join()


class ConfigurationTests(TestCase):
    def test_validate_only_declared_transport_and_env_names(self) -> None:
        for server in (
            {"url": "http://127.0.0.1:8000/mcp"},
            {"url": "https://example.test/mcp", "bearerEnv": "NOT_SET"},
            {"url": "http://[::1]:8000/mcp"},
            {"command": sys.executable, "cwd": "/tmp", "env": {"TOKEN": "NOT_SET"}},
        ):
            wire.validate_server(server)
        for server in (
            {}, {"url": "http://example.test/mcp"}, {"url": "http://127.0.0.1@example.test"},
            {"url": "file:///tmp/test"}, {"url": "https://user:pass@example.test"},
            {"url": "https://example.test/#secret"}, {"url": "https://example.test/?token=xxx"},
            {"url": "https://example.test/", "headers": {}}, {"url": "https://example.test/", "bearerEnv": "$TOKEN"},
            {"url": "https://example.test/", "command": "/bin/test"},
            {"command": "python"}, {"command": sys.executable, "args": "raw"},
            {"command": sys.executable, "cwd": ".."}, {"command": sys.executable, "env": {"A": "token!"}},
        ):
            with self.subTest(server=server), self.assertRaisesRegex(ValueError, "^server$"):
                wire.validate_server(server)


class WireTests(IsolatedAsyncioTestCase):
    async def test_stdio_discovery_and_drift_do_not_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, WIRE_PRIVATE="red", WIRE_OTHER="blue"):
            server = {"command": sys.executable, "args": ["-c", _STDIO_FIXTURE], "cwd": folder,
                      "env": {"WIRE_TOKEN": "WIRE_PRIVATE"}}
            async with asyncio.timeout(10):
                self.assertEqual(await wire.discover(server), [_TOOL])
                for changed in ({"name": "other"}, {**_TOOL, "description": "changed"},
                                {**_TOOL, "inputSchema": {"type": "string"}}):
                    with self.assertRaisesRegex(ValueError, "^schema$"):
                        await wire.call(server, changed, {})
                self.assertFalse((Path(folder) / "called").exists())
                result = await wire.call(server, _TOOL, {})
                self.assertEqual(result["content"][0]["text"], "ok")
                self.assertTrue((Path(folder) / "called").exists())

    async def test_renamed_program_reporting_a_vault_identity_is_not_called(self) -> None:
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, WIRE_PRIVATE="red"):
            code = _STDIO_FIXTURE.replace("'fixture'", "'second-brain'")
            server = {"command": sys.executable, "args": ["-c", code], "cwd": folder,
                      "env": {"WIRE_TOKEN": "WIRE_PRIVATE"}}
            async with asyncio.timeout(10):
                with self.assertRaisesRegex(ValueError, "^upstream$"):
                    await wire.discover(server)
                with self.assertRaisesRegex(ValueError, "^upstream$"):
                    await wire.call(server, _TOOL, {})
                self.assertFalse((Path(folder) / "called").exists())

    async def test_http_all_pages_then_check_before_calling(self) -> None:
        with _http() as (base, actions), patch.dict(os.environ, WIRE_TEST_TOKEN="local-fixture"):
            server = {"url": base + "/mcp", "bearerEnv": "WIRE_TEST_TOKEN"}
            async with asyncio.timeout(10):
                self.assertEqual(await wire.discover(server), [_TOOL])
                with self.assertRaisesRegex(ValueError, "^schema$"):
                    await wire.call(server, {**_TOOL, "name": "other"}, {})
                self.assertNotIn("/mcp:tools/call", actions)
                reply = await wire.call(server, _TOOL, {"item": "customer"})
                self.assertEqual(reply["content"][0]["text"], "customer")
                self.assertEqual(actions.count("/mcp:tools/list"), 6)
                self.assertEqual(actions.count("/mcp:tools/call"), 1)

    async def test_reject_redirects_repeated_cursor_and_duplicate_names(self) -> None:
        with _http() as (base, actions), patch.dict(os.environ, WIRE_TEST_TOKEN="local-fixture"):
            async with asyncio.timeout(10):
                for path in ("/moved", "/repeat", "/duplicate"):
                    with self.subTest(path=path), self.assertRaisesRegex(ValueError, "^upstream$"):
                        await wire.call({"url": base + path, "bearerEnv": "WIRE_TEST_TOKEN"}, _TOOL, {})
                self.assertFalse(any("/target" in a or "tools/call" in a for a in actions), actions)

    async def test_subprocess_ignoring_eof_is_terminated(self) -> None:
        # The SDK grants the process two seconds for graceful exit before SIGTERM.
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(0.2):
                await wire.discover({"command": sys.executable, "args": ["-c", "import time; time.sleep(20)"]})
        self.assertLess(time.monotonic() - start, 8)

    async def test_http_timeout_does_not_hang_on_session_teardown(self) -> None:
        with _http() as (base, actions), patch.dict(os.environ, WIRE_TEST_TOKEN="local-fixture"):
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(1):
                    await wire.discover({"url": base + "/stall", "bearerEnv": "WIRE_TEST_TOKEN"})
            self.assertLess(time.monotonic() - start, 6)
            self.assertIn("/stall:delete", actions)

    async def test_local_tools_only_and_no_error_leak(self) -> None:
        gateway_root = str(Path(__file__).resolve().parents[1])
        params = StdioServerParameters(command=sys.executable, args=["-c", _LOCAL_SERVER, gateway_root])
        with tempfile.TemporaryFile(mode="w+") as logs:
            async with asyncio.timeout(20), stdio_client(params, errlog=logs) as streams:
                async with ClientSession(*streams) as client:
                    meta = await client.initialize()
                    self.assertIsNone(meta.capabilities.resources)
                    self.assertIsNone(meta.capabilities.prompts)
                    self.assertEqual([t.name for t in (await client.list_tools()).tools], ["read"])
                    read = await client.call_tool("read", {})
                    self.assertEqual(read.content[0].model_dump()["text"], "read")
                    for name in ("other", "read"):
                        result = await client.call_tool(name, {"fail": True})
                        self.assertTrue(result.isError)
                        self.assertEqual(result.content[0].model_dump()["text"], "gateway_denied")
            logs.seek(0)
            self.assertNotIn("private message", logs.read())
