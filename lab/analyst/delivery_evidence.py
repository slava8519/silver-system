"""Bounded readback through the five exported MCP servers, without the answer key."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
from typing import Any

if __package__:
    from .bridge import DELIVERY_TOOLS, Stdio, instant
    from .runtime import read, utc
else:
    from bridge import DELIVERY_TOOLS, Stdio, instant
    from runtime import read, utc


def metrics(client: Stdio, question: dict[str, Any]) -> list[dict[str, Any]]:
    panels = json.loads(client.call("get_dashboard_panel_queries", uid="delivery-flow"))
    start, end = question["start"], question["end"]
    step = max(5, int((instant(end) - instant(start)).total_seconds() // 28))
    result = []
    for title in ("Delivery · p95", "Orders by status", "Products calls per assembly", "Queue depth",
                  "Queue wait · p95", "Throughput", "Scrape health", "Telemetry export errors"):
        targets = [row for row in panels if row["title"] == title]
        if not targets or any(row["datasource"]["uid"] != "shop-prom" for row in targets):
            raise ValueError(f"Missing shop-prom panel {title}")
        query = targets[0]["query"]
        if len(targets) > 1:
            query = " or ".join(f'label_replace(({row["query"]}), "panel_ref", "{row["refId"]}", "__name__", ".*")'
                                for row in targets)
        raw = client.call("query_prometheus", datasourceUid="shop-prom", expr=query, queryType="range",
                          stepSeconds=step, startTime=start, endTime=end)
        series = json.loads(raw)["data"]
        result.append(dict(panel=title, expression=query, stepSeconds=step, series=series,
                           legends={r["refId"]: r["legendFormat"] for r in targets}))
    return result


def logs(client: Stdio, query: str, bounds: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    raw = client.call("query_loki_logs", datasourceUid="shop-loki", logql=query, limit=limit,
                      startRfc3339=bounds["start"], endRfc3339=bounds["end"])
    return [json.loads(row["line"]) for row in json.loads(raw)["data"]]


def samples(clients: dict[str, Stdio], question: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for window in question["windows"]:
        # Same shop and basket in all three windows. A delayed handoff may
        # complete in the next window, so follow its ID across the whole run.
        entry = logs(clients["logs-lab"], '{service="master-api",environment="shop-lab"} | json '
                     '| operation="POST /orders" | shop_id="2" | item_count="8"', window, 1)
        if not entry:
            raise ValueError("No matching large order in Loki")
        trace_id = entry[0]["trace_id"]
        rows = logs(clients["logs-lab"], '{environment="shop-lab"} |= "' + trace_id + '"', question, 30)
        raw = clients["traces-lab"].call("get_tempo_trace", datasourceUid="shop-tempo", trace_id=trace_id,
                                         start=question["start"], end=question["end"])
        result.append(dict(logs=rows, trace=json.loads(raw)))
    return result


def sources(client: Stdio, examples: list[dict[str, Any]]) -> dict[str, Any]:
    shas = list(dict.fromkeys(row["commit_sha"] for group in examples for row in group["logs"]
                             if row["service"] == "assembly"))
    files = []
    for sha in shas:
        raw = client.call("get_file_contents", owner="shop", repo="orders", sha=sha,
                          path="assembly.py", with_lines=True)
        files.append(dict(path="assembly.py", sha=sha, lines=json.loads(json.loads(raw)["content"])))
    return dict(repo="shop/orders", files=files)


def collect(directory: Path) -> dict[str, Any]:
    config = read(directory / "mcp.json")["mcpServers"]
    question = read(directory / "question.json")
    with ExitStack() as stack:
        clients = {}
        for source, tools in DELIVERY_TOOLS.items():
            entry = config[source]
            c = stack.enter_context(Stdio([entry["command"], *entry["args"]], dict(os.environ, **entry.get("env", {}))))
            if {t["name"] for t in c.discover()} != tools:
                raise RuntimeError(f"Unexpected tools from {source}")
            clients[source] = c
        brain = clients["second-brain"]
        ids = json.loads(brain.call("record_get", match="delivery-lab", type="note"))["items"]
        if len(ids) != 1:
            raise ValueError("Ambiguous environment")
        card = json.loads(brain.call("record_get", id=ids[0]["id"]))
        card.pop("_path", None)
        if not {"delivery-lab", "environment/v1"} <= set(card["aliases"]):
            raise ValueError("Unexpected environment")
        panels = metrics(clients["metrics-lab"], question)
        groups = samples(clients, question)
        deployments = (logs(clients["logs-lab"], '{service="kube-state"}', question, 6)
                       if question.get("deployment_log") else [])
        return dict(question=question, observedAt=utc(), environment=card, metrics=panels, samples=groups,
                    deployments=deployments, code=sources(clients["code-lab"], groups))
