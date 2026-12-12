from contextlib import closing
import http.client
import json
import subprocess
import sys
import urllib.error
import urllib.request
from second_brain.core import storage
from second_brain.planning import api as planning

if __package__:
    from .mcp_server_fixture import MCPServerFixture, EXPECTED_TOOLS, _notify, _rpc
else:
    from mcp_server_fixture import MCPServerFixture, EXPECTED_TOOLS, _notify, _rpc


class MCPServerTests(MCPServerFixture):
    def test_stdio_subprocess_roundtrip_and_shutdown(self):
        # Populate one direction, note, unmanaged file, plan, and task so live stdio tools return rich data.
        dir_path = storage.create(self.root, "direction", "Product Platform", "Core platform work.")
        direction = storage.read_record(dir_path)
        storage.create(
            self.root,
            "note",
            "Release Notes",
            "Platform telemetry shipped in October.",
            direction=direction["id"],
        )
        (self.root / "Notes" / "Scratchpad.md").write_text("# Scratchpad\nUnindexed freeform note.\n", encoding="utf-8")
        plan = planning.Planning(self.root).create_plan("Q4 Plan", request_id="plan-req-1")
        task = planning.Planning(self.root).create_task("Ship MCP", direction=direction["id"], due="2026-12-20")
        planning.Planning(self.root).add_task(plan["id"], task["id"])

        proc = subprocess.Popen(
            [sys.executable, "-m", "second_brain", "--vault", str(self.root), "mcp", "--lang", "en"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        web_origin = None
        try:
            init_res = _rpc(
                proc,
                1,
                "initialize",
                {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0"},
                },
            )
            self.assertEqual(init_res["id"], 1)
            self.assertEqual(init_res["result"]["protocolVersion"], "2025-03-26")
            self.assertEqual(init_res["result"]["serverInfo"]["name"], "second-brain")
            self.assertEqual(
                init_res["result"]["capabilities"],
                {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
            )
            self.assertIn("open_web", init_res["result"]["instructions"])

            # Notification must NOT produce a response line.
            _notify(proc, "notifications/initialized")

            ping_res = _rpc(proc, 2, "ping")
            self.assertEqual(ping_res["result"], {})

            tools_res = _rpc(proc, 3, "tools/list")
            tools = tools_res["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], EXPECTED_TOOLS)
            for tool in tools:
                self.assertTrue(tool["description"])
                self.assertEqual(tool["inputSchema"]["type"], "object")

            # Parse error and unknown method must return JSON-RPC errors without crashing.
            proc.stdin.write("{broken json\n")
            proc.stdin.flush()
            bad_json = json.loads(proc.stdout.readline())
            self.assertEqual(bad_json["error"]["code"], -32700)

            unknown_method = _rpc(proc, 4, "unknown/method")
            self.assertEqual(unknown_method["error"]["code"], -32601)

            # Search across managed and unmanaged notes, then read exact lines.
            search_res = _rpc(
                proc,
                5,
                "tools/call",
                {"name": "vault_search", "arguments": {"query": "Unindexed", "scopes": ["unmanaged"]}},
            )
            self.assertFalse(search_res["result"]["isError"])
            hits = search_res["result"]["structuredContent"]["items"]
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["path"], "Notes/Scratchpad.md")

            read_res = _rpc(
                proc,
                6,
                "tools/call",
                {"name": "read_lines", "arguments": {"path": "Notes/Scratchpad.md", "start": 1, "end": 2}},
            )
            self.assertFalse(read_res["result"]["isError"])
            self.assertIn("Unindexed freeform note.", read_res["result"]["structuredContent"]["text"])

            # Error inside tool call must return isError=True and keep server alive.
            err_res = _rpc(
                proc,
                7,
                "tools/call",
                {"name": "record_get", "arguments": {"id": "non-existent-id"}},
            )
            self.assertTrue(err_res["result"]["isError"])
            self.assertTrue(err_res["result"]["content"][0]["text"])

            # Start background Web UI via open_web and verify HTTP 200 + presentation URL.
            web_res = _rpc(
                proc,
                8,
                "tools/call",
                {"name": "open_web", "arguments": {"view": "plan", "id": plan["id"], "present": True}},
            )
            self.assertFalse(web_res["result"]["isError"])
            web_info = web_res["result"]["structuredContent"]
            self.assertTrue(web_info["running"])
            web_origin = web_info["origin"]
            self.assertEqual(web_info["url"], f"{web_origin}/#plan/{plan['id']}?present=1")

            with closing(urllib.request.urlopen(web_info["url"], timeout=5)) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                html = resp.read().decode("utf-8")
                self.assertIn("workspace.js", html)

            # Verify static asset Cache-Control + ETag + 304 Not Modified, and API no-store.
            conn = http.client.HTTPConnection("127.0.0.1", web_info["port"], timeout=5)
            try:
                conn.request("GET", "/base.css")
                css = conn.getresponse()
                css_body = css.read()
                self.assertEqual(css.status, 200)
                self.assertEqual(css.getheader("Cache-Control"), "private, max-age=300")
                etag = css.getheader("ETag")
                self.assertTrue(etag)
                self.assertIn(b"body", css_body)

                conn.request("GET", "/base.css", headers={"If-None-Match": etag})
                css_304 = conn.getresponse()
                self.assertEqual(css_304.read(), b"")
                self.assertEqual(css_304.status, 304)
                self.assertEqual(css_304.getheader("Cache-Control"), "private, max-age=300")
                self.assertEqual(css_304.getheader("ETag"), etag)

                conn.request("GET", "/api/workspace")
                api = conn.getresponse()
                api.read()
                self.assertEqual(api.status, 200)
                self.assertEqual(api.getheader("Cache-Control"), "no-store")
            finally:
                conn.close()

            # Close stdin to trigger graceful shutdown of both MCP server and background Web UI.
            proc.stdin.close()
            rc = proc.wait(timeout=10)
            self.assertEqual(rc, 0)
            self.assertEqual(proc.stderr.read(), "")

            with self.assertRaises((urllib.error.URLError, ConnectionError, OSError)):
                urllib.request.urlopen(f"{web_origin}/api/workspace", timeout=2)
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()
