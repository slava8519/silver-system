"""Synthetic calibration for MCP and direct CLI personalization, executable via PYTHONPATH."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import statistics
import tempfile
import time
from typing import Any, Callable, Sequence, TypeVar, cast

from second_brain.core import storage
from second_brain.interfaces.cli import runner
from second_brain.interfaces.mcp.mcp_server import SecondBrainMCPServer
from second_brain.search import search_index

T = TypeVar("T")
SCENARIOS = Path(__file__).resolve().parents[1] / "examples/scenarios.json"
DEFAULT_SIZES = (0, 10, 100, 1000)


def examples(root: Path) -> tuple[list[str], list[tuple[dict[str, Any], str]]]:
    storage.initialize(root)
    directions, sources = [], []
    for case in json.loads(SCENARIOS.read_text(encoding="utf-8")):
        title = case["direction"]
        area = storage.create(root, "direction", title, case["description"], request_id=title)
        direction = storage.read_record(area)["id"]
        directions.append(direction)
        for record in case["records"]:
            path = storage.create(root, record["type"], record["title"], record["body"],
                                  record["aliases"], direction, request_id=record["title"])
            sources.append((record, path.relative_to(root).as_posix()))
    return directions, sources


def elapsed(call: Callable[[], T]) -> tuple[float, T]:
    start = time.perf_counter()
    result = call()
    return round(1000 * (time.perf_counter() - start), 3), result


def message(server: SecondBrainMCPServer, method: str, **params: object) -> dict[str, Any] | None:
    return server.handle_message(json.dumps(dict(id=1, jsonrpc="2.0", method=method, params=params)))


def measure(root: Path, sources: list[tuple[dict[str, Any], str]], direction: str, size: int | None) -> dict[str, Any]:
    index_ms, _ = elapsed(lambda: search_index.rebuild(root))
    server = SecondBrainMCPServer(root)
    try:
        init_ms, _initialized = elapsed(lambda: message(server, "initialize", protocolVersion="2025-03-26",
                                            capabilities={}, clientInfo={"name": "test", "version": "1"}))
        row: dict[str, Any] = dict(mode="mcp", size=size, init_ms=init_ms, index_ms=index_ms)
        if size is not None:
            def resolve() -> dict[str, Any]:
                return cast(dict[str, Any], message(server, "tools/call", name="personalization_read",
                               arguments=dict(action="resolve", operation="ask", audience="owner", direction_id=direction)))
            cold, response = elapsed(resolve)
            payload = response["result"]["structuredContent"]
            assert payload["status"] == ("ok" if size else "disabled"), response
            samples = sorted(elapsed(resolve)[0] for _ in range(30))
            row.update(cold=cold, median=statistics.median(samples), p95=samples[28],
                       bytes=len(json.dumps(payload, ensure_ascii=False).encode()),
                       rpc_bytes=len(json.dumps(response, ensure_ascii=False).encode()))
        hits = []
        for record, path in sources:
            ms, response = elapsed(lambda: server.call_tool("vault_search", {
                "mode": "search", "query": record["aliases"][0], "limit": 1}))
            content = response["structuredContent"]
            assert path in json.dumps(content, ensure_ascii=False), content
            lines = (root / path).read_text(encoding="utf-8").splitlines()
            line = lines.index(record["evidence"]) + 1
            reply = server.call_tool("read_lines", dict(path=path, start=line, end=line))
            assert record["evidence"] in json.dumps(reply["structuredContent"], ensure_ascii=False)
            hits.append(dict(path=path, line=line, search_ms=ms, bytes=len(json.dumps(content, ensure_ascii=False).encode())))
        return {**row, "hits": hits}
    finally:
        server.close()


def measure_cli(
    root: Path, sources: list[tuple[dict[str, Any], str]], direction: str, size: int | None,
) -> dict[str, Any]:
    index_ms, _ = elapsed(lambda: search_index.rebuild(root))
    parser = runner.command_line()

    def invoke(*argv: str) -> dict[str, Any]:
        args = parser.parse_args(["--vault", str(root), "--json", *argv])
        return cast(dict[str, Any], runner.run(args))

    overview_ms, overview = elapsed(lambda: invoke("overview", "--brief"))
    assert "counts" in overview, overview
    row: dict[str, Any] = dict(mode="cli", size=size, index_ms=index_ms, overview_ms=overview_ms)
    if size is not None:
        def resolve() -> dict[str, Any]:
            return invoke("personalization", "resolve", "--operation", "ask",
                          "--audience", "owner", "--direction-id", direction, "--cli-tools")
        cold, payload = elapsed(resolve)
        assert payload["status"] == ("ok" if size else "disabled"), payload
        samples = sorted(elapsed(resolve)[0] for _ in range(30))
        row.update(cold=cold, median=statistics.median(samples), p95=samples[28],
                   bytes=len(json.dumps(payload, ensure_ascii=False).encode()))
    hits = []
    for record, path in sources:
        ms, content = elapsed(lambda: invoke("search", record["aliases"][0], "--brief", "--limit", "1"))
        assert path in json.dumps(content, ensure_ascii=False), content
        lines = (root / path).read_text(encoding="utf-8").splitlines()
        line = lines.index(record["evidence"]) + 1
        reply = invoke("read", path, "--start", str(line), "--end", str(line))
        assert record["evidence"] in json.dumps(reply, ensure_ascii=False)
        hits.append(dict(path=path, line=line, search_ms=ms, bytes=len(json.dumps(content, ensure_ascii=False).encode())))
    return {**row, "hits": hits}


def _seed_rules(root: Path, areas: list[str], size: int) -> None:
    if not size:
        return
    from second_brain.personalization import api
    from second_brain.personalization.repository import load
    from second_brain.personalization.transitions import create
    with storage.write_lock(root):
        book = load(root)
        book.control["enabled"] = True
        for i in range(len(book.items), size):
            rule: dict[str, Any] = dict(scope="direction", scope_id=areas[i % 3])
            if i:
                rule.update(operation="glossary", key="glossary.term", term=f"T{i}", value="Sample")
            else:
                rule.update(operation="ask", key="answer.detail", value="brief")
            create(book, rule, "owner_entry", "active")
        book.publish()
    assert not api.check(root)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="store_true", help="run baseline measurement without personalization rules")
    parser.add_argument("--mode", choices=("mcp", "cli", "both"), default="mcp",
                        help="benchmark transport mode (default: mcp)")
    parser.add_argument("--sizes", nargs="*", type=int, default=None,
                        help="rule counts to benchmark (default: 0 10 100 1000)")
    return parser.parse_args(argv)


def run(argv: Sequence[str] | None = None) -> None:
    args = _parse_args(argv)
    modes = ("mcp", "cli") if args.mode == "both" else (args.mode,)
    sizes = tuple(DEFAULT_SIZES if args.sizes is None else args.sizes)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        areas, sources = examples(root)
        if args.baseline:
            for mode in modes:
                fn = measure if mode == "mcp" else measure_cli
                print(json.dumps(fn(root, sources, areas[0], None), ensure_ascii=False), flush=True)
            return
        for size in sizes:
            _seed_rules(root, areas, size)
            for mode in modes:
                fn = measure if mode == "mcp" else measure_cli
                print(json.dumps(fn(root, sources, areas[0], size), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    run()
