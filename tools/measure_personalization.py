"""Synthetic calibration, executable against a checkout selected via PYTHONPATH."""
from __future__ import annotations

import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

from second_brain.core import storage
from second_brain.interfaces.mcp.mcp_server import SecondBrainMCPServer
from second_brain.search import search_index

SCENARIOS = Path(__file__).resolve().parents[1] / "examples/scenarios.json"


def examples(root):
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


def elapsed(call):
    start = time.perf_counter()
    result = call()
    return round(1000 * (time.perf_counter() - start), 3), result


def message(server, method, **params):
    return server.handle_message(json.dumps(dict(id=1, jsonrpc="2.0", method=method, params=params)))


def measure(root, sources, direction, size):
    index_ms, _ = elapsed(lambda: search_index.rebuild(root))
    server = SecondBrainMCPServer(root)
    try:
        init_ms, _ = elapsed(lambda: message(server, "initialize", protocolVersion="2025-03-26",
                                            capabilities={}, clientInfo={"name": "test", "version": "1"}))
        row = dict(size=size, init_ms=init_ms, index_ms=index_ms)
        if size is not None:
            def resolve():
                return message(server, "tools/call", name="personalization_read",
                               arguments=dict(action="resolve", operation="ask", audience="owner", direction_id=direction))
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


def run():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        areas, sources = examples(root)
        if "--baseline" in sys.argv:
            print(json.dumps(measure(root, sources, areas[0], None), ensure_ascii=False))
            return
        from second_brain.personalization import api
        from second_brain.personalization.repository import load
        from second_brain.personalization.transitions import create
        for size in (0, 10, 100, 1000):
            if size:
                with storage.write_lock(root):
                    book = load(root)
                    book.control["enabled"] = True
                    for i in range(len(book.items), size):
                        rule = dict(scope="direction", scope_id=areas[i % 3])
                        if i:
                            rule.update(operation="glossary", key="glossary.term", term=f"T{i}", value="Sample")
                        else:
                            rule.update(operation="ask", key="answer.detail", value="brief")
                        create(book, rule, "owner_entry", "active")
                    book.publish()
                assert not api.check(root)
            print(json.dumps(measure(root, sources, areas[0], size), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    run()
