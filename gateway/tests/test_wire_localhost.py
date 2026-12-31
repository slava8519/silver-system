"""Regression tests for localhost loopback URLs in wire.py and shared API policy bounds."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any, Iterator
from unittest import IsolatedAsyncioTestCase, TestCase

from pydantic import ValidationError

from second_brain.gateway import api
from second_brain_gateway import wire
from second_brain_gateway.policy import Group, Profile, Rule, Window
from second_brain_gateway.policy_v2 import RuleV2

_TOOL = {"name": "read", "inputSchema": {"type": "object"}}
_HELLO = {
    "protocolVersion": "2025-03-26",
    "serverInfo": {"name": "localhost-fixture", "version": "1"},
    "capabilities": {"tools": {}},
}


@contextmanager
def _localhost_http() -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_error(405)

        def do_DELETE(self) -> None:
            self.send_response(200)
            self.end_headers()

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "id" not in body:
                self.send_response(202)
                self.end_headers()
                return
            if body["method"] == "initialize":
                result: dict[str, Any] = _HELLO
            elif body["method"] == "tools/list":
                result = {"tools": [_TOOL]}
            else:
                self.send_error(405)
                return
            data = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield f"http://localhost:{httpd.server_port}/mcp"
        finally:
            httpd.shutdown()
            worker.join()


class WireLocalhostAndPolicyLimitsTests(TestCase):
    def test_localhost_loopback_accepted_case_insensitively(self) -> None:
        for url in (
            "http://localhost:8000/mcp",
            "http://localhost/mcp",
            "http://LOCALHOST:8000/mcp",
            "http://LocalHost:9123/mcp",
            "https://localhost:8443/mcp",
            "http://127.0.0.1:8000/mcp",
            "http://[::1]:8000/mcp",
        ):
            with self.subTest(url=url):
                wire.validate_server({"url": url})

    def test_localhost_spoofing_and_non_loopback_rejected(self) -> None:
        for url in (
            "http://localhost.evil.test/mcp",
            "http://sub.localhost/mcp",
            "http://localhost./mcp",
            "http://localhost@evil.test/mcp",
            "http://localhost:0/mcp",
            "http://localhost:99999/mcp",
            "http://localhost/mcp?token=abc",
            "http://localhost/mcp#frag",
            "ftp://localhost/mcp",
            "http://example.test/mcp",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "^server$"):
                wire.validate_server({"url": url})

    def test_policy_models_enforce_second_brain_gateway_api_limits(self) -> None:
        Group.model_validate({
            "concurrency": api.MAX_CONCURRENCY,
            "perMinute": api.MAX_PER_MINUTE,
            "unitsPerMinute": api.MAX_UNITS_PER_MINUTE,
        })
        for field, bad_val in (
            ("concurrency", api.MAX_CONCURRENCY + 1),
            ("perMinute", api.MAX_PER_MINUTE + 1),
            ("unitsPerMinute", api.MAX_UNITS_PER_MINUTE + 1),
        ):
            payload = {"concurrency": 1, "perMinute": 1, "unitsPerMinute": 1, field: bad_val}
            with self.subTest(field=field), self.assertRaises(ValidationError):
                Group.model_validate(payload)

        Window.model_validate({"start": "start", "end": "end", "seconds": api.MAX_WINDOW_SECONDS})
        with self.assertRaises(ValidationError):
            Window.model_validate({"start": "start", "end": "end", "seconds": api.MAX_WINDOW_SECONDS + 1})

        base_rule = {"description": "Read", "cost": 1, "noArguments": True}
        Rule.model_validate({**base_rule, "timeout": api.MAX_TIMEOUT_SECONDS})
        with self.assertRaises(ValidationError):
            Rule.model_validate({**base_rule, "timeout": api.MAX_TIMEOUT_SECONDS + 1})

        Rule.model_validate({
            "description": "Rows",
            "cost": 1,
            "rows": {"field": "limit", "maximum": api.MAX_ROWS},
        })
        with self.assertRaises(ValidationError):
            Rule.model_validate({
                "description": "Rows",
                "cost": 1,
                "rows": {"field": "limit", "maximum": api.MAX_ROWS + 1},
            })

        # Verify RuleV2 timeout ceiling also matches api.MAX_TIMEOUT_SECONDS.
        v2_base = {
            "kind": "metadata",
            "queryMode": "none",
            "description": "Meta",
            "cost": 1,
            "responseFormat": "json",
            "redactText": {"ruleset": "text-v1", "categories": ["SECRET_BEARER"]},
            "noArguments": True,
        }
        RuleV2.model_validate({**v2_base, "timeout": api.MAX_TIMEOUT_SECONDS})
        with self.assertRaises(ValidationError):
            RuleV2.model_validate({**v2_base, "timeout": api.MAX_TIMEOUT_SECONDS + 1})

        # EnvId and qualified tool name length match api constants.
        Profile.model_validate({
            "profile": "demo",
            "groups": {"g": {"concurrency": 1, "perMinute": 1, "unitsPerMinute": 1}},
            "sources": {"s": {"group": "g", "server": {"url": "http://localhost:8000/mcp"}, "tools": {"t": base_rule}}},
            "environments": {"-qa_1": ["s__t"]},
        })
        with self.assertRaises(ValidationError):
            Profile.model_validate({
                "profile": "demo",
                "groups": {"g": {"concurrency": 1, "perMinute": 1, "unitsPerMinute": 1}},
                "sources": {"s": {"group": "g", "server": {"url": "http://localhost:8000/mcp"}, "tools": {"t": base_rule}}},
                "environments": {"bad env!": ["s__t"]},
            })


class WireLocalhostLiveTests(IsolatedAsyncioTestCase):
    async def test_discover_over_http_localhost(self) -> None:
        with _localhost_http() as url:
            async with asyncio.timeout(10):
                self.assertEqual(await wire.discover({"url": url}), [_TOOL])
