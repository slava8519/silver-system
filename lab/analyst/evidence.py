"""Assemble a bounded evidence packet through the same four MCP connections as a client.

The collector has no need for the episode key or the controller's Git history.
It provides a deterministic integration check and a way to evaluate a blind reader.
"""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Any

if __package__:
    from .bridge import Stdio, TOOLS, instant
    from .runtime import read, utc
else:
    from bridge import Stdio, TOOLS, instant
    from runtime import read, utc

PANELS = ("Orders · p95", "Pricing calls per successful order", "Pricing · p95",
          "Order traffic by target", "Orders · p95 by target", "Non-2xx responses and delivery errors")


def sample_logs(client: Stdio, start: datetime, end: datetime) -> list[dict[str, Any]]:
    fmt = lambda value: value.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    # Keep whole records, including SHA, for a few reproducible request examples.
    samples = []
    for fraction in (0.16, 0.43, 0.62, 0.91):
        bound = start + (end - start) * fraction
        payload = client.call("query_loki_logs", datasourceUid="shop-loki",
                              logql='{service="orders",environment="shop-lab"} | json | cart_size="8"',
                              startRfc3339=fmt(max(bound - timedelta(seconds=5), start)),
                              endRfc3339=fmt(bound), limit=7)
        seen = set()
        for row in json.loads(payload)["data"]:
            record = json.loads(row["line"])
            if record["instance"] not in seen and record["status"] == 200:
                samples.append(record)
                seen.add(record["instance"])
    return samples


def observations(metrics: Stdio, question: dict[str, Any], step: int) -> list[dict[str, Any]]:
    panels = json.loads(metrics.call("get_dashboard_panel_queries", uid="orders-latency"))
    output = []
    for title in PANELS:
        targets = [row for row in panels if row["title"] == title]
        if not targets:
            raise RuntimeError(f"Dashboard missing panel {title}")
        query = targets[0]["query"]
        if len(targets) > 1:
            # Keep each target distinct while using one read per panel.
            query = " or ".join(
                f'label_replace(({row["query"]}), "panel_ref", "{row["refId"]}", "__name__", ".*")'
                for row in targets)
        if title == "Order traffic by target":
            # A rejected process has no order counters. Keep scrape health
            # separately labelled so a missing target cannot look like zero.
            query += ' or label_replace(up{job="orders"}, "panel_ref", "availability", "__name__", ".*")'
        raw = metrics.call("query_prometheus", datasourceUid="shop-prom", expr=query, queryType="range",
                           startTime=question["start"], endTime=question["end"], stepSeconds=step)
        rows = json.loads(raw)["data"]
        # Raw values retain Unix time, units and missing/NaN samples.
        for series in rows:
            for pair in series["values"]:
                if pair[1] not in ("NaN", "+Inf", "-Inf"):
                    pair[1] = round(float(pair[1]), 6)
        legends = {row["refId"]: row.get("legendFormat", "") for row in targets}
        if title == "Order traffic by target":
            legends["availability"] = "Scrape target availability (up), 1 = success"
        output.append(dict(panel=title, expression=query, legends=legends, stepSeconds=step, series=rows))
    return output


def code_samples(client: Stdio, samples: list[dict[str, Any]]) -> dict[str, Any]:
    versions = list(dict.fromkeys(x["commit_sha"] for x in samples if x.get("commit_sha")))
    if not versions:
        return {"coverage": "No commit SHA in sampled requests."}
    answer: dict[str, Any] = {"repo": "shop/orders", "files": []}
    if len(versions) > 1:
        result = json.loads(client.call("commit_read", method="compare", owner="shop", repo="orders",
                                        base=versions[0], head=versions[1]))
        answer["comparison"] = dict(base=versions[0], head=versions[1],
                                    commits_in_range=[c["sha"] for c in result["commits"]])
    for sha in versions[:2]:
        # Inspect the request handler as well as the price calculation. Limit
        # the long source file to the code handling POST requests.
        for path, bounds in (("orders.py", {}), ("service.py", {"start_line": 80, "end_line": 127})):
            body = json.loads(client.call("get_file_contents", owner="shop", repo="orders", path=path,
                                          sha=sha, with_lines=True, **bounds))
            answer["files"].append(dict(sha=sha, path=path, lines=json.loads(body["content"])))
    return answer


def collect(directory: Path) -> dict[str, Any]:
    question = read(directory / "question.json")
    start, end = instant(question["start"]), instant(question["end"])
    config = read(directory / "mcp.json")["mcpServers"]
    with ExitStack() as stack:
        clients = {}
        for source in TOOLS:
            entry = config[source]
            c = stack.enter_context(Stdio([entry["command"], *entry["args"]], dict(os.environ, **entry.get("env", {}))))
            if {t["name"] for t in c.discover()} != TOOLS[source]:
                raise RuntimeError(f"Unexpected tools from {source}")
            clients[source] = c
        brain = clients["second-brain"]
        ids = json.loads(brain.call("record_get", match="shop-lab", type="note"))["items"]
        if len(ids) != 1:
            raise RuntimeError("Ambiguous environment")
        card = json.loads(brain.call("record_get", id=ids[0]["id"]))
        card.pop("_path", None)
        if "environment/v1" not in card["aliases"] or "shop-lab" not in card["aliases"]:
            raise RuntimeError("Not a shop-lab environment")
        step = max(5, int((end - start).total_seconds() // 28))
        signals = observations(clients["metrics-lab"], question, step)
        logs = clients["logs-lab"]
        releases = json.loads(logs.call("query_loki_logs", datasourceUid="shop-loki",
                                         logql='{service="release"}', limit=12,
                                         startRfc3339=question["start"], endRfc3339=question["end"]))
        orders = sample_logs(logs, start, end)
        hops = []
        if orders:
            example = max(orders, key=lambda row: row["duration_ms"])["request_id"]
            data = logs.call("query_loki_logs", datasourceUid="shop-loki", limit=10,
                             logql='{service="pricing"} |= "' + example + '"',
                             startRfc3339=question["start"], endRfc3339=question["end"])
            hops = [json.loads(row["line"]) for row in json.loads(data)["data"]]
        code = code_samples(clients["code-lab"], orders)
        return dict(question=question, observedAt=utc(), environment=card, metrics=signals, sampledOrders=orders,
                    pricingForOneRequest=hops, releases=[json.loads(r["line"]) for r in releases["data"]], code=code)
