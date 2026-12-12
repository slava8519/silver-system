"""Run from the checkout with an installed wheel pair: python -I gateway/tests/benchmark_daily.py.

All clients and writes use disposable synthetic vaults. Measurements include the actual stdio
round trip, exclude checks on the returned data and are independent of any language model.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from http.client import HTTPConnection
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from typing import Any
from urllib.parse import urlsplit

from second_brain.core import api as core
from second_brain.gateway import api
from second_brain.search import api as search
from second_brain_gateway.bundle import Bundle, prepare
from second_brain_gateway.daily import Daily
from second_brain_gateway.installation import builds
from second_brain_gateway.policy import compact, digest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "examples"))
from analyst_vault import generate  # noqa: E402
from daily_harness import Stdio  # noqa: E402

Json = dict[str, Any]
COLD, WARM = 10, 100


def ensure(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def elapsed(start: int) -> float:
    return (perf_counter_ns() - start) / 1e6


def timings(ms: list[float]) -> Json:
    return {"count": len(ms), "p50Ms": round(median(ms), 3),
            "p95Ms": round(sorted(ms)[math.ceil(len(ms) * .95) - 1], 3)}


def fds(pid: int) -> int | None:
    directory = Path("/proc") / str(pid) / "fd"
    if directory.is_dir():
        return len(list(directory.iterdir()))
    command = shutil.which("lsof")
    if command:
        raw = subprocess.check_output([command, "-a", "-nP", "-p", str(pid), "-Ff"], text=True, timeout=10)
        return sum(line.startswith("f") and line[1:].isdigit() for line in raw.splitlines())
    return None


def children(pid: int) -> list[int] | None:
    command = shutil.which("pgrep")
    if not command:
        return None
    proc = subprocess.run([command, "-P", str(pid)], text=True, capture_output=True, timeout=10)
    ensure(proc.returncode in (0, 1), "Could not inspect our client")
    return [int(line) for line in proc.stdout.splitlines()]


def resource_sample(pid: int, gateway: bool) -> tuple[list[int] | None, list[int | None]]:
    child = children(pid)
    ensure(child is None or len(child) == int(gateway), "Unexpected number of child processes")
    return child, [fds(pid), *(fds(p) for p in (child or []))]


def dashboard(origin: str) -> Json:
    url = urlsplit(origin)
    ensure(url.hostname == "127.0.0.1" and url.scheme == "http" and bool(url.port), "Non-loopback web origin")
    connection = HTTPConnection("127.0.0.1", url.port, timeout=10)
    try:
        connection.request("GET", "/api/gateway")
        response = connection.getresponse()
        ensure(response.status == 200, "Dashboard unavailable")
        local: Json = json.load(response)["local"]
        return local
    finally:
        connection.close()


@dataclass
class Samples:
    ms: list[float] = field(default_factory=list)
    text: list[int] = field(default_factory=list)
    structured: list[int] = field(default_factory=list)
    payload: list[int] = field(default_factory=list)

    def add(self, ms: float, reply: Json) -> None:
        self.ms.append(ms)
        self.text.append(len(reply["content"][0]["text"].encode()))
        self.structured.append(len(compact(reply["structuredContent"]).encode()))
        self.payload.append(len(compact(reply).encode()))

    def result(self) -> Json:
        return {**timings(self.ms), "textBytes": sum(self.text),
                "structuredBytes": sum(self.structured), "resultBytes": sum(self.payload)}


@dataclass
class Route:
    vault: Path
    home: Path
    snapshot: Bundle | None = None
    cold: list[float] = field(default_factory=list)
    initialize: list[float] = field(default_factory=list)
    warm: dict[str, Samples] = field(default_factory=dict)
    responses: list[str] = field(default_factory=list)
    expected: Counter[str] = field(default_factory=Counter)
    observations: list[Json] = field(default_factory=list)
    protocol: str = ""
    catalog: str = ""
    web_counts: Json = field(default_factory=dict)

    async def call(
        self, client: Stdio, tool: str, args: Json, *, measure: bool = False, cold_start_ns: int | None = None,
    ) -> Json:
        start = perf_counter_ns()
        reply = await client.invoke(tool, args)
        duration = elapsed(start)
        if cold_start_ns is not None:
            self.cold.append(elapsed(cold_start_ns))
        ensure(not reply.get("isError"), f"{tool} returned a tool error")
        data: Json = reply["structuredContent"]
        ensure(len(reply["content"]) == 1 and json.loads(reply["content"][0]["text"]) == data,
               f"{tool} text and structured response differ")
        self.expected[tool] += 1
        self.responses.append(digest(compact(data).replace(str(self.vault), "<VAULT>")))
        if measure:
            self.warm.setdefault(tool, Samples()).add(duration, reply)
        return data

    async def session(self, tests: dict[str, Json], note: core.Record, *, hot: bool) -> None:
        client = Stdio()
        child: list[int] | None = None
        try:
            start = perf_counter_ns()
            await client.start(self.vault, self.home, self.snapshot)
            self.initialize.append(elapsed(start))
            self.protocol = client.hello["protocolVersion"]
            if self.snapshot:
                self.expected["initialize"] += 1
            catalog = (await client.request("tools/list", {}))["result"]["tools"]
            ensure(len(catalog) == 21, "Unexpected tool count")
            await self.call(client, "record_get", tests["record_get"], cold_start_ns=start)
            fingerprint = digest(catalog)
            ensure(not self.catalog or self.catalog == fingerprint, "Tool contract drift")
            self.catalog = fingerprint
            child, before = resource_sample(client.proc.pid, bool(self.snapshot))
            if hot:
                await self.series(client, tests, note)
            current, after = resource_sample(client.proc.pid, bool(self.snapshot))
            ensure(current == child, "Child replaced during a healthy session")
            if hot and self.snapshot:
                await self.check_dashboard(client, note["id"])
        finally:
            if hasattr(client, "proc"):
                await client.close()
        ensure(client.proc.returncode == 0, "Process failed to shut down normally")
        for pid in child or []:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
            raise RuntimeError("Owned child still running after close")
        self.observations.append({"children": len(child) if child is not None else None,
                                  "fdsBefore": before, "fdsAfter": after, "driverFdsAfterClose": fds(os.getpid())})

    async def series(self, client: Stdio, tests: dict[str, Json], note: core.Record) -> None:
        # Shuffle operation order deterministically. Keep writes after all reads to avoid changing the search input.
        names = list(tests)
        for tool, args in tests.items():
            await self.call(client, tool, args)
        for i in range(WARM):
            for j in range(len(names)):
                tool = names[(i + j) % len(names)]
                await self.call(client, tool, tests[tool], measure=True)
        version = note["revision"]
        for i in range(WARM + 1):
            args = {"action": "edit", "id": note["id"], "body": f"Серия {i:03d}", "revision": version}
            changed = await self.call(client, "record_write", args, measure=i > 0)
            ensure(changed["revision"] != version and changed["id"] == note["id"], "Invalid edit receipt")
            version = changed["revision"]
        read = await self.call(client, "record_get", {"id": note["id"]})
        ensure(read["revision"] == version and read["body"] == f"Серия {WARM:03d}", "Final edit missing")
        stale = await client.invoke("record_write", dict(args, revision=note["revision"], body="Stale"))
        ensure(stale["isError"] and "gateway/" not in stale["content"][0]["text"], "Missing domain refusal")

    async def check_dashboard(self, client: Stdio, identifier: str) -> None:
        bad = await client.invoke("record_get", {"id": identifier, "unknown_field": 1})
        ensure(bad["isError"], "Invalid request accepted")
        reply = await client.invoke("open_web", {"view": "gateway"})
        state = dashboard(reply["structuredContent"]["origin"])
        self.expected["open_web"] += 1
        ensure(state["sessions"] == {"daily": 1}, "Unexpected live session count")
        self.check_totals(state)

    def check_totals(self, state: Json) -> None:
        totals: Counter[str] = Counter()
        actual: Counter[str] = Counter()
        for row in state["operations"]:
            actual[row["tool"]] += row["completed"]
            for key in ("allowed", "sent", "completed", "denied", "refused", "unknown", "errors", "pending"):
                totals[key] += row[key]
        ensure(actual == self.expected, "Dashboard completion count differs from driver")
        ensure(totals == Counter(allowed=self.expected.total() + 1, sent=self.expected.total() + 1,
                                 completed=self.expected.total(), refused=1, denied=1),
               "Expected exactly one policy denial and one confirmed business refusal")
        self.web_counts = dict(totals)

    def result(self) -> Json:
        return {"initialize": timings(self.initialize), "coldThroughFirstRead": timings(self.cold),
                "warm": {name: sample.result() for name, sample in self.warm.items()},
                "protocol": self.protocol, "processStarts": len(self.cold), "catalogRequests": len(self.cold),
                "successfulCalls": dict(self.expected), "processSamples": self.observations}


async def transport_probe(route: Route, args: Json) -> Json:
    """Collect child-side counters in a separate untimed session through the same Daily path."""
    if route.snapshot is None:
        raise ValueError("Missing daily profile")
    async with Daily(route.home, route.snapshot, "daily").open() as daily:
        for _ in range(20):
            reply = await daily.invoke("record_get", args)
            ensure(not reply.get("isError"), "Probe read failed")
        channel = daily.channel
        ensure(channel.starts == channel.catalog_reads == 1, "Local transport was not reused")
        return {"calls": 20, "childStarts": channel.starts, "catalogReads": channel.catalog_reads,
                "protocol": channel.protocol}


async def run(base: Path) -> Json:
    direct = Route(base / "A" / "Vault", base / "A" / "home")
    proxy = Route(base / "B" / "Vault", base / "B" / "home")
    seed = generate(direct.vault)
    note = core.read_record(core.create(direct.vault, "note", "Контроль", "Тест", direction=seed["directions"]["it"]))
    items = []
    for identifier in seed["environments"].values():
        path = core.find_record(direct.vault, identifier)
        line = core.read_record(path)["body_start"]
        items.append({"path": path.relative_to(direct.vault).as_posix(), "start": line, "end": line + 2})
    tests: dict[str, Json] = {
        "record_get": {"id": note["id"]}, "vault_search": {"query": "TR42", "limit": 2},
        "vault_overview": {"mode": "brief"}, "read_lines": {"items": items},
    }
    shutil.copytree(direct.vault, proxy.vault)
    search.rebuild(direct.vault)
    search.rebuild(proxy.vault)
    dataset = {"directions": len(seed["directions"]), "index": "rebuilt on both copies before timing",
               "markdownFiles": len(list(direct.vault.rglob("*.md"))),
               "markdownBytes": sum(path.stat().st_size for path in direct.vault.rglob("*.md"))}
    proxy.snapshot = prepare(proxy.vault, lang="ru")
    proxy.snapshot.install(proxy.home, proxy.vault, "")
    for i in range(COLD):
        for route in ((direct, proxy) if i % 2 == 0 else (proxy, direct)):
            await route.session(tests, note, hot=i == COLD - 1)
    ensure(direct.catalog == proxy.catalog, "Direct and proxy contracts differ")
    ensure(direct.responses == proxy.responses, "Normalized structured outputs differ")
    state = api.status(proxy.home, proxy.vault)["local"]
    ensure(not state["sessions"], "Session survived EOF")
    proxy.check_totals(state)
    result_a, result_b = direct.result(), proxy.result()
    deltas = {}
    for name in result_a["warm"]:
        a, b = result_a["warm"][name], result_b["warm"][name]
        ensure(all(a[key] == b[key] for key in ("textBytes", "structuredBytes", "resultBytes")), "Size mismatch")
        deltas[name] = {key: round(b[key] - a[key], 3) for key in ("p50Ms", "p95Ms")}
    read = deltas["record_get"]
    probe = await transport_probe(proxy, tests["record_get"])
    return {
        "os": platform.platform(), "python": platform.python_version(), "build": builds(), "concurrentSessions": 1,
        "data": dataset, "direct": result_a, "gateway": result_b, "overheadMs": deltas,
        "singleReadTargetMet": read["p50Ms"] <= 10 and read["p95Ms"] <= 30,
        "dashboardTotals": proxy.web_counts, "dashboardMatchesDriver": True, "separateTransportProbe": probe,
        "matchingResults": len(direct.responses), "unexpectedErrors": 0,
        "method": "10 new processes per route, last session warmed once per method then 100 samples. "
                  "Cold includes initialize, tools/list and record_get. p50 median, p95 nearest rank. "
                  "UTF-8 byte totals over warm calls. resultBytes uses compact result JSON without JSON-RPC envelope.",
    }


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        report = asyncio.run(run(Path(folder).resolve()))
    print(json.dumps(report, indent=2, sort_keys=True))
