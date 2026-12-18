"""Measure Gateway admission at a loopback MCP server. Requires the optional Gateway installation.

Three independent stdio processes share one private ledger. An event holds two synthetic reads
open until each competing request has received a decision. No user profile or cluster is used.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import AsyncExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from second_brain_gateway import bundle
from second_brain_gateway.defaults import group_limits, tool_limits

from second_brain.gateway import api

Json = dict[str, Any]
ROOT = Path(__file__).resolve().parents[2]
LOG = '{service="assembly"} |= "failed"'
METRIC = 'sum(rate(orders_total{service="assembly"}[1m]))'
WINDOW = {"start": "2026-01-03T10:00:00Z", "end": "2026-01-03T10:01:00Z"}
LOGS = "logs__events"
METRICS = "metrics__series"
HEALTH = "other__health"
TEST_UNITS = 4 * tool_limits("logs")["cost"] + 2 * tool_limits("metrics")["cost"]
BURST = 10


class Probe:
    """Counters from the actual receiving HTTP threads, independent of the Gateway audit log."""

    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.release = threading.Event()
        self.release.set()
        self.degraded = threading.Event()
        self.active = self.peak = 0
        self.totals: Counter[str] = Counter()

    def counts(self) -> Counter[str]:
        with self.condition:
            return self.totals.copy()

    def wait_for_slots(self, count: int) -> bool:
        with self.condition:
            return self.condition.wait_for(lambda: self.active == count, timeout=5)

    def reply(self, request: Json) -> Json | None:
        method = request["method"]
        with self.condition:
            self.totals["posts"] += 1
            if method == "initialize":
                self.totals["initializations"] += 1
                return {"protocolVersion": "2025-03-26", "serverInfo": {"name": "local", "version": "1"},
                        "capabilities": {"tools": {}}}
            if method == "tools/list":
                self.totals["catalogs"] += 1
                return {"tools": [{"name": name, "inputSchema": {"type": "object"}}
                                  for name in ("events", "series", "health")]}
            if method != "tools/call":
                return None
            self.totals["calls"] += 1
            name = request["params"]["name"]
            if name in ("events", "series", "health"):
                self.totals[name] += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.condition.notify_all()
        try:
            failed = not self.release.wait(timeout=8) or self.degraded.is_set()
            if failed:
                with self.condition:
                    self.totals["failures"] += 1
            return {"content": [{"type": "text", "text": "synthetic-failure" if failed else "ok"}], "isError": failed}
        finally:
            with self.condition:
                self.active -= 1


@contextmanager
def endpoint(probe: Probe) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_error(405)

        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length", "0"))
            if self.path != "/mcp" or not 1 <= size <= 16384:
                self.send_error(400)
                return
            request = json.loads(self.rfile.read(size))
            reply = probe.reply(request)
            if "id" not in request:
                self.send_response(202)
                self.end_headers()
                return
            data = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": reply}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/mcp"
        finally:
            probe.release.set()
            httpd.shutdown()
            worker.join()


def profile(url: str) -> Json:
    """Keep the shared group limits. Shorten the session to six control reads."""
    limits = group_limits("observability")

    def read_rule(kind: str, template: str) -> Json:
        values = tool_limits(kind)
        rule: Json = {key: values[key] for key in ("cost", "timeout", "maxBytes")}
        rule.update(description="Read one synthetic signal",
                    query={"field": "expr", "templates": [template]},
                    window={"start": "start", "end": "end", "seconds": values["windowSeconds"]})
        if kind == "logs":
            rule["rows"] = {"field": "limit", "maximum": values["rows"]}
        else:
            rule["integers"] = [{"field": "step", "minimum": values["stepSeconds"], "maximum": 300}]
        return rule

    server = {"url": url}
    checks = {"health": {"description": "Check an independent resource", "noArguments": True, "cost": 1}}
    return {
        "profile": "loopback", "sessionUnits": TEST_UNITS,
        "environments": {"pressure": [LOGS, METRICS, HEALTH]},
        "groups": {"grafana": limits, "control": group_limits("local")},
        "sources": {
            "logs": {"group": "grafana", "server": server, "tools": {"events": read_rule("logs", LOG)}},
            "metrics": {"group": "grafana", "server": server, "tools": {"series": read_rule("metrics", METRIC)}},
            "other": {"group": "control", "server": server, "tools": checks},
        },
    }


class Experiment:
    def __init__(self, base: Path, probe: Probe) -> None:
        self.home = base / "state"
        self.root = base / "vault"
        self.root.mkdir()
        self.probe = probe
        self.denied: Counter[str] = Counter()
        self.denied_posts = 0
        self.logs: Json = {**WINDOW, "expr": LOG, "limit": 1}
        self.metrics: Json = {**WINDOW, "expr": METRIC, "step": tool_limits("metrics")["stepSeconds"]}

    async def request(self, client: ClientSession, tool: str, args: Json, expect: str = "ok") -> None:
        reply = await client.call_tool(tool, args)
        if len(reply.content) != 1 or not isinstance(reply.content[0], types.TextContent):
            raise ValueError("Unexpected gateway response")
        text = reply.content[0].text
        if expect == "ok":
            if reply.isError or text != "ok":
                raise ValueError("Valid narrow read failed")
        elif not reply.isError or not text.startswith("gateway/" + expect + "."):
            raise ValueError(f"Expected gateway decision {expect}")
        elif expect != "upstream":
            self.denied[expect] += 1

    def unchanged(self, before: Counter[str]) -> None:
        after = self.probe.counts()
        self.denied_posts += after["posts"] - before["posts"]
        if before != after:
            raise ValueError("A rejected request reached the HTTP endpoint")

    async def constraints(self, client: ClientSession) -> None:
        before = self.probe.counts()
        for tool, args, reason in (
            (LOGS, {**self.logs, "expr": '{service=~".*"}'}, "query"),
            (LOGS, {**self.logs, "limit": 100000}, "rows"),
            (LOGS, {**self.logs, "end": "2026-01-04T10:01:00Z"}, "window"),
            (METRICS, {**self.metrics, "expr": METRIC + " offset 7d"}, "query"),
            (METRICS, {**self.metrics, "step": 0}, "arguments"),
        ):
            await self.request(client, tool, args, reason)
        self.unchanged(before)

    async def burst(self, first: ClientSession, second: ClientSession, third: ClientSession) -> None:
        self.probe.release.clear()
        async with asyncio.TaskGroup() as pending:
            pending.create_task(self.request(first, LOGS, self.logs))
            try:
                if not await asyncio.to_thread(self.probe.wait_for_slots, 1):
                    raise ValueError("The first upstream read never started")
                # Check duplicate suppression before the shared group is full.
                before = self.probe.counts()
                await self.request(third, LOGS, self.logs, "duplicate")
                self.unchanged(before)
                pending.create_task(self.request(second, METRICS, self.metrics))
                if not await asyncio.to_thread(self.probe.wait_for_slots, 2):
                    raise ValueError("The two permitted upstream reads did not overlap")
                before = self.probe.counts()
                await asyncio.gather(*(self.request(third, LOGS, {**self.logs, "limit": n + 2}, "concurrency")
                                       for n in range(BURST)))
                self.unchanged(before)
            finally:
                self.probe.release.set()
        await self.request(third, LOGS, self.logs)

    async def session(self, client: ClientSession) -> None:
        # The third process has just read its first log line after the burst.
        for limit in (2, 3, 4):
            await self.request(client, LOGS, {**self.logs, "limit": limit})
        for delta in (1, 2):
            await self.request(client, METRICS, {**self.metrics, "step": self.metrics["step"] + delta})
        before = self.probe.counts()
        await self.request(client, LOGS, self.logs, "session_budget")
        self.unchanged(before)

    async def manual_pause(self, first: ClientSession, second: ClientSession) -> None:
        state = api.status(self.home, self.root)
        paused = api.pause(self.home, self.root, "logs", True, state["revision"])
        before = self.probe.counts()
        for client in (first, second):
            await self.request(client, LOGS, self.logs, "paused")
        self.unchanged(before)
        await self.request(second, METRICS, self.metrics)
        api.pause(self.home, self.root, "logs", False, paused["revision"])
        await self.request(first, LOGS, self.logs)

    async def degrade(self, first: ClientSession, second: ClientSession) -> None:
        self.probe.degraded.set()
        try:
            await self.request(first, LOGS, self.logs, "upstream")
            await self.request(second, LOGS, self.logs, "upstream")
            before = self.probe.counts()
            await self.request(first, LOGS, self.logs, "retry_limit")
            self.unchanged(before)
            await self.request(second, METRICS, self.metrics, "upstream")
        finally:
            self.probe.degraded.clear()
        before = self.probe.counts()
        await self.request(first, LOGS, self.logs, "cooldown")
        await self.request(second, METRICS, self.metrics, "cooldown")
        self.unchanged(before)
        await self.request(first, HEALTH, {})

    async def run(self, first: ClientSession, second: ClientSession, third: ClientSession) -> None:
        await self.request(first, LOGS, self.logs)
        await self.request(second, METRICS, self.metrics)
        await self.constraints(second)
        await self.burst(first, second, third)
        await self.session(third)
        await self.manual_pause(first, second)
        await self.degrade(first, second)

    def report(self, discovery: Counter[str]) -> Json:
        state = api.status(self.home, self.root)
        counts = self.probe.counts() - discovery
        if counts["calls"] != sum(source["allowed"] for source in state["sources"]):
            raise ValueError("Server calls and accepted admissions differ")
        if self.denied.total() != sum(source["denied"] for source in state["sources"]):
            raise ValueError("Observed denials and audit totals differ")
        if self.probe.peak != 2 or counts["failures"] != 3:
            raise ValueError("Unexpected concurrency or failures")
        return {"gatewayProcesses": 3, "sessionUnits": TEST_UNITS, "pin": dict(discovery),
                "upstream": dict(counts), "peak": self.probe.peak,
                "denied": dict(self.denied), "deniedPosts": self.denied_posts, "groups": {
                    group["id"]: {"calls": group["calls"], "units": group["units"]} for group in state["groups"]}}


async def measure() -> Json:
    probe = Probe()
    with tempfile.TemporaryDirectory() as folder, endpoint(probe) as url:
        bench = Experiment(Path(folder).resolve(), probe)
        snapshot = await bundle.pin(profile(url))
        snapshot.install(bench.home, bench.root, "")
        discovery = probe.counts()
        async with asyncio.timeout(60), AsyncExitStack() as stack:
            sessions = []
            for _ in range(3):
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-s", "-m", "second_brain_gateway", "serve", "--home", str(bench.home),
                          "--revision", snapshot.revision, "--environment", "pressure"],
                    cwd=bench.root,
                    env={"PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "gateway")]), "PYTHONSAFEPATH": "1"},
                )
                streams = await stack.enter_async_context(stdio_client(params))
                client = await stack.enter_async_context(ClientSession(*streams))
                await client.initialize()
                await client.list_tools()
                sessions.append(client)
            await bench.run(*sessions)
            return bench.report(discovery)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(measure()), sort_keys=True))
