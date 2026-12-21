"""Diagnose one live delivery episode via the bounded Gateway. Print aggregates only."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter
from datetime import timedelta
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import TYPE_CHECKING, Any

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from second_brain_gateway import bundle
from second_brain_gateway.defaults import VERSION, VERSION_V2, tool_limits
from second_brain_gateway.draft import draft

from second_brain.gateway import api

if TYPE_CHECKING or __package__:
    from .bridge import instant
    from .gateway_check import DASHBOARD_UID, VARIABLES, local_dashboard, profile
    from .runtime import ROOT, Lab, read
else:
    from bridge import instant
    from gateway_check import DASHBOARD_UID, VARIABLES, local_dashboard, profile
    from runtime import ROOT, Lab, read

Json = dict[str, Any]
DASHBOARD = "metrics-lab__get_dashboard_panel_queries"
PANEL_TARGETS = {
    "queue": ("Queue depth", "A"),
    "orders": ("Orders by status", "A"),
    "delivered": ("Throughput", "C"),
    "productCalls": ("Products calls per assembly", "A"),
    "p95": ("Delivery · p95", "A"),
}
METRICS = "metrics-lab__query_prometheus"
LOGS = "logs-lab__query_loki_logs"


def scope(run: str) -> str:
    if not re.fullmatch("[a-z0-9-]{1,63}", run):
        raise ValueError("Invalid run")
    return f'environment="shop-lab",run_id="{run}",service'


def log_templates(run: str) -> dict[str, str]:
    prefix = "{" + scope(run)
    return {
        "order": prefix + '="master-api"} |= `"item_count":8` | json '
                          '| operation="POST /orders" | shop_id="2" | item_count="8"',
        "cluster": prefix + '="kube-state"}',
        "trace": prefix + '=~"master-api|assembly|shops|products|courier"} |= "<<trace>>"',
    }


def metric_templates(run: str) -> dict[str, str]:
    # Five fixed dashboard expressions, narrowed to the active lab run.
    metrics = {
        "queue": 'max(delivery_queue_depth{S="master-api"})',
        "orders": 'sum by (status) (rate(delivery_operations_total{S="master-api",operation="POST /orders"}[15s]))',
        "delivered": 'sum(rate(delivery_unique_total{S="courier"}[15s]))',
        "productCalls": 'sum(rate(delivery_product_calls_total{S="assembly",operation="orders consume"}[15s]))'
                        ' / sum(rate(delivery_operations_total{S="assembly",operation="orders consume",status=~"..."}[15s]))',
        "p95": 'histogram_quantile(0.95, sum by (le) (rate(delivery_completion_seconds_bucket'
               '{S="courier",operation="POST /deliver"}[15s])))',
    }
    return {name: expr.replace("{S=", "{" + scope(run) + "=") for name, expr in metrics.items()}


def field_profile(lab: Lab) -> Json:
    """Rebuild the lab routes and grant only these exact bindings through the shared preset."""
    routes = profile(lab)["sources"]
    routes["metrics-lab"]["tools"] = {
        "get_dashboard_panel_queries": {
            "kind": "metadata", "description": "Check the approved delivery dashboard.",
            "values": {"uid": [DASHBOARD_UID]},
        },
        "query_prometheus": {
            "kind": "metrics", "description": "Read bounded delivery panel series for this run.",
            "values": {"datasourceUid": ["shop-prom"], "queryType": ["range"]},
            "stepField": "stepSeconds", "stepSeconds": tool_limits("metrics")["stepSeconds"],
            "query": {"field": "expr", "templates": list(metric_templates(lab.project).values())},
            "window": {"start": "startTime", "end": "endTime"},
        },
    }
    routes["logs-lab"]["tools"] = {"query_loki_logs": {
        "kind": "logs", "description": "Read a large order, deployment snapshots or events for one trace.",
        "values": {"datasourceUid": ["shop-loki"]}, "rowsField": "limit",
        "query": {"field": "logql", "templates": list(log_templates(lab.project).values())},
        "window": {"start": "startRfc3339", "end": "endRfc3339"},
    }}
    routes["traces-lab"]["tools"] = {"get_tempo_trace": {
        "kind": "trace", "description": "Verify a full trace ID inside the episode.",
        "values": {"datasourceUid": ["shop-tempo"]}, "traceField": "trace_id",
        "window": {"start": "start", "end": "end"},
    }}
    routes["code-lab"]["tools"] = {"get_file_contents": {
        "kind": "code", "description": "Read numbered lines of assembly.py at the serving SHA.",
        "values": {"owner": ["shop"], "repo": ["orders"], "path": ["assembly.py"], "with_lines": [True]},
        "shaField": "sha", "lines": {"start": "start_line", "end": "end_line"},
    }}
    tools = [source + "__" + name for source, route in routes.items() for name in route["tools"]]
    return draft(dict(preset=VERSION, profile="delivery-lab", sources=routes,
                      groups={"grafana": "observability", "code-lab": "code"},
                      environments={"delivery-lab": tools}))


def v2_logs_orders_binding(run: str, *, require_operation: bool = True) -> Json:
    """Build a bounded-read-v2 + logql-builder-v1 (json) binding for order logs."""
    scope(run)
    return {
        "kind": "logs",
        "target": "query_loki_logs",
        "description": "Sample master-api order logs via logql-builder-v1.",
        "values": {"datasourceUid": ["shop-loki"]},
        "window": {"start": "startRfc3339", "end": "endRfc3339"},
        "rowsField": "limit",
        "queryMode": "builder",
        "queryField": "logql",
        "responseFormat": "json",
        "redact": ["authorization", "session_token"],
        "textFields": ["data[].line"],
        "redactText": {"ruleset": "text-v1", "customKeyNames": ["client_secret"]},
        "queryBuilder": {
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "json",
            "fixedLabels": {"environment": "shop-lab", "run_id": run},
            "allowedServices": ["master-api"],
            "allowedFilters": {
                "operation": ["POST /orders"],
                "shop_id": ["1", "2"],
                "item_count": ["2", "8"],
            },
            "requiredFilters": ["operation"] if require_operation else [],
        },
    }


def v2_logs_kube_state_binding(run: str) -> Json:
    """Build a bounded-read-v2 + logql-builder-v1 (raw) binding for kube-state."""
    scope(run)
    return {
        "kind": "logs",
        "target": "query_loki_logs",
        "description": "Read unstructured kube-state snapshots for this run.",
        "values": {"datasourceUid": ["shop-loki"]},
        "window": {"start": "startRfc3339", "end": "endRfc3339"},
        "rowsField": "limit",
        "queryMode": "builder",
        "queryField": "logql",
        "responseFormat": "json",
        "redact": [],
        "textFields": ["data[].line"],
        "redactText": {"ruleset": "text-v1"},
        "queryBuilder": {
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "raw",
            "fixedLabels": {"environment": "shop-lab", "run_id": run},
            "allowedServices": ["kube-state"],
            "allowedFilters": {},
            "requiredFilters": [],
        },
    }


def v2_logs_service_binding(run: str) -> Json:
    """Build a bounded-read-v2 + logql-builder-v1 (json) binding across delivery services."""
    scope(run)
    return {
        "kind": "logs",
        "target": "query_loki_logs",
        "description": "Sample one delivery service stream with bounded filters.",
        "values": {"datasourceUid": ["shop-loki"]},
        "window": {"start": "startRfc3339", "end": "endRfc3339"},
        "rowsField": "limit",
        "queryMode": "builder",
        "queryField": "logql",
        "responseFormat": "json",
        "redact": ["authorization", "session_token"],
        "textFields": ["data[].line"],
        "redactText": {"ruleset": "text-v1"},
        "queryBuilder": {
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "json",
            "fixedLabels": {"environment": "shop-lab", "run_id": run},
            "allowedServices": ["master-api", "assembly", "products", "shops", "courier"],
            "allowedFilters": {
                "operation": ["POST /orders", "orders consume", "POST /deliver", "POST /shops", "POST /products"],
                "shop_id": ["1", "2"],
                "item_count": ["2", "8"],
            },
            "requiredFilters": [],
        },
    }


def field_profile_v2(lab: Lab) -> Json:
    """Rebuild lab routes under bounded-read-v2 + logql-builder-v1 without raw logql."""
    routes = profile(lab)["sources"]
    routes["metrics-lab"]["tools"] = {
        "get_dashboard_panel_queries": {
            "kind": "metadata", "description": "Check the approved delivery dashboard.",
            "values": {"uid": [DASHBOARD_UID]}, "responseFormat": "json",
        },
        "query_prometheus": {
            "kind": "metrics", "description": "Read bounded delivery panel series for this run.",
            "values": {"datasourceUid": ["shop-prom"], "queryType": ["range"]},
            "stepField": "stepSeconds", "stepSeconds": tool_limits("metrics")["stepSeconds"],
            "query": {"field": "expr", "templates": list(metric_templates(lab.project).values())},
            "window": {"start": "startTime", "end": "endTime"},
            "queryMode": "templates", "responseFormat": "json",
        },
    }
    routes["logs-lab"]["tools"] = {
        "orders": v2_logs_orders_binding(lab.project),
        "kube_state": v2_logs_kube_state_binding(lab.project),
        "service_logs": v2_logs_service_binding(lab.project),
    }
    routes["traces-lab"]["tools"] = {"get_tempo_trace": {
        "kind": "trace", "description": "Verify a full trace ID inside the episode.",
        "values": {"datasourceUid": ["shop-tempo"]}, "traceField": "trace_id",
        "window": {"start": "start", "end": "end"}, "responseFormat": "json",
    }}
    routes["code-lab"]["tools"] = {"get_file_contents": {
        "kind": "code", "description": "Read numbered lines of assembly.py at the serving SHA.",
        "values": {"owner": ["shop"], "repo": ["orders"], "path": ["assembly.py"], "with_lines": [True]},
        "shaField": "sha", "lines": {"start": "start_line", "end": "end_line"}, "responseFormat": "json",
    }}
    tools = [source + "__" + name for source, route in routes.items() for name in route["tools"]]
    return draft(dict(preset=VERSION_V2, profile="delivery-lab", sources=routes,
                      groups={"grafana": "observability", "code-lab": "code"},
                      environments={"delivery-lab": tools}))


def summarize_log_completeness(rows: list[Any], limit: int, *, total_available: int | None = None) -> Json:
    """Flag incomplete: true when a query hits the page limit without proof of completeness."""
    hit_limit = len(rows) >= limit or (total_available is not None and total_available > len(rows))
    return {
        "rowsReturned": len(rows),
        "limit": limit,
        "incomplete": bool(hit_limit),
        "reason": "page_limit_reached" if hit_limit else "",
    }


class Probe:
    def __init__(self, proxy: ClientSession, costs: dict[str, int], sources: dict[str, str] | None = None) -> None:
        self.sources = sources or {DASHBOARD: "metrics-lab"}
        self.proxy = proxy
        self.costs = costs
        self.stats: dict[str, Json] = {}

    async def call(self, name: str, *, deny: str = "", **kwargs: Any) -> Json:
        before = perf_counter()
        reply = await self.proxy.call_tool(name, kwargs)
        if len(reply.content) != 1 or not isinstance(reply.content[0], types.TextContent):
            raise ValueError("Unexpected content")
        text = reply.content[0].text
        if deny:
            if not reply.isError or not text.startswith("gateway/" + deny + "."):
                raise ValueError("Expected bounded refusal")
            return {}
        if reply.isError:
            raise ValueError("Gateway rejected " + name)
        source = self.sources[name]
        stats = self.stats.setdefault(source, dict(calls=0, units=0, ms=0, textBytes=0, maxTextBytes=0))
        size = len(text.encode())
        stats["calls"] += 1
        stats["units"] += self.costs[name]
        stats["ms"] += round(1000 * (perf_counter() - before))
        stats["textBytes"] += size
        stats["maxTextBytes"] = max(stats["maxTextBytes"], size)
        document = json.loads(text)
        if name == DASHBOARD and isinstance(document, list):
            return {"result": document}
        if not isinstance(document, dict):
            raise ValueError("Expected a JSON object")
        return document

    async def logs(self, query: str, window: Json, limit: int) -> list[Json]:
        data = await self.call(LOGS, datasourceUid="shop-loki", logql=query, limit=limit,
                               startRfc3339=window["start"], endRfc3339=window["end"])
        return [json.loads(row["line"]) for row in data["data"]]


def summarize(panels: Json, window: Json, *, assembly_ready: int = 1, status: int = 202) -> Json:
    """Compare only simultaneous samples, after the first complete 15 s lookback."""
    start, end = instant(window["start"]).timestamp() + 15, instant(window["end"]).timestamp()

    def series(name: str, code: str | None = None) -> dict[float, float]:
        rows = [r for r in panels[name] if r["metric"].get("status") == code]
        if len(rows) > 1:
            raise ValueError("Ambiguous series")
        points: dict[float, float] = {}
        for row in rows:
            for t, value in row["values"]:
                if start <= t < end and math.isfinite(float(value)):
                    if t in points:
                        raise ValueError("Duplicate sample timestamp")
                    points[t] = float(value)
        return points

    signals = {
        "queue": series("queue"), "acceptedPerSec": series("orders", "202"),
        "rejectedPerSec": series("orders", "422"), "deliveredPerSec": series("delivered"),
        "callsPerAssembly": series("productCalls"), "deliveryP95Ms": series("p95"),
    }
    required = ["queue", "acceptedPerSec", "deliveredPerSec"]
    if assembly_ready:
        required.extend(["callsPerAssembly", "deliveryP95Ms"])
    if status == 422:
        required.append("rejectedPerSec")
    shared = set.intersection(*(set(signals[k]) for k in required))
    # A 28 s phase normally leaves 2–3 points. Longer phases need at least half
    # their full steps; a single coincident sample cannot establish the phase.
    full_steps = math.floor((end - start) / tool_limits("metrics")["stepSeconds"])
    if len(shared) < max(2, math.ceil(full_steps / 2)):
        raise ValueError("Insufficient simultaneous metric samples")

    result: Json = dict(start=window["start"], end=window["end"], alignedPoints=len(shared))
    for key, values in signals.items():
        subset = [values[t] for t in shared if t in values]
        scale = 1000 if key == "deliveryP95Ms" else 1
        result[key] = round(median(subset) * scale, 3) if subset else None
    return result


def sample(order: Json, logs: list[Json], trace: Json, window: Json, run: str) -> Json:
    rows = {r["span_id"]: r for r in logs}
    if (trace["traceId"] != order["trace_id"] or rows.get(order["span_id"]) != order
            or order["service"] != "master-api" or order["operation"] != "POST /orders"
            or len(logs) != len(rows) or len(rows) != len(trace["spans"])
            or rows.keys() != {span["id"] for span in trace["spans"]}
            or order["shop_id"] != 2 or order["item_count"] != 8 or order["parent_span_id"]
            or not instant(window["start"]) <= instant(order["timestamp"]) < instant(window["end"])):
        raise ValueError("Mismatched order")
    for span in trace["spans"]:
        event = rows[span["id"]]
        parent = span.get("parentSpanId", span.get("parentId", event["parent_span_id"]))
        if (event["order_id"] != order["order_id"] or event["trace_id"] != trace["traceId"]
                or event["environment"] != "shop-lab" or event["run_id"] != run
                or (parent or "") != event["parent_span_id"]
                or any(event[k] != span["attributes"][k] for k in ("commit_sha", "status", "order_id", "run_id"))):
            raise ValueError("Unrelated trace")
    root = order["span_id"]
    shops, = [r for r in logs if r["service"] == "shops" and r["parent_span_id"] == root]
    if shops["operation"] != "POST /shops" or shops["status"] != 200:
        raise ValueError("Missing shop lookup")
    result = dict(status=order["status"], spans=len(rows))
    if order["status"] == 422 and len(rows) == 2 and shops.get("reason") == order.get("reason") == "shop_missing":
        return dict(result, reason="shop_missing")
    if order["status"] != 202:
        raise ValueError("Unexpected order admission")
    return dict(result, **completed_delivery(rows, root, window))


def completed_delivery(rows: dict[str, Json], root: str, window: Json) -> Json:
    """Follow a single confirmed handoff, even when a failed attempt preceded it."""
    def children(parent: str, service: str, operation: str) -> list[Json]:
        return [r for r in rows.values() if r["parent_span_id"] == parent
                and r["service"] == service and r["operation"] == operation]

    def unique(matches: list[Json]) -> Json:
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous delivery evidence")
        return matches[0]

    check = unique(children(root, "products", "POST /products"))
    publish = unique(children(root, "master-api", "orders publish"))
    attempts = children(publish["span_id"], "assembly", "orders consume")
    assembly = unique([r for r in attempts if r["status"] == 200])
    products = children(assembly["span_id"], "products", "POST /products")
    courier = unique(children(assembly["span_id"], "courier", "POST /deliver"))
    receipt = unique(children(courier["span_id"], "courier", "INSERT deliveries"))
    if (check["status"] != 200 or check["item_count"] != 8 or publish["status"] != 200
            or courier["status"] != 200 or receipt["status"] != 200
            or courier.get("replay") is not False or courier.get("assembly_sha") != assembly["commit_sha"]
            or any(r["status"] != 200 for r in products) or len(products) != assembly["product_calls"]
            or sum(r["item_count"] for r in products) != 8):
        raise ValueError("Incomplete handoff")

    # A missing receipt is not a delayed order. Do not mix evidence across attempts.
    completed = {row["span_id"] for row in (assembly, courier, receipt)}
    for row in rows.values():
        if row["parent_span_id"] and row["parent_span_id"] not in rows:
            raise ValueError("Missing parent")
        if row["operation"] in ("orders consume", "POST /deliver", "INSERT deliveries"):
            if row["status"] != 503 and row["span_id"] not in completed:
                raise ValueError("Ambiguous handoff")
    return dict(productCalls=len(products), assemblySha=assembly["commit_sha"],
                delayed=instant(courier["timestamp"]) >= instant(window["end"]), queueMs=assembly["queue_ms"])


async def observe(probe: Probe, question: Json, window: Json) -> Json:
    run = question["run_id"]
    templates = log_templates(run)
    snapshot, = await probe.logs(templates["cluster"], window, 2)
    if (snapshot["namespace"] != "delivery" or snapshot["run_id"] != run or snapshot["service"] != "kube-state"
            or not instant(window["start"]) <= instant(snapshot["timestamp"]) < instant(window["end"])):
        raise ValueError("Missing deployment evidence")
    replicas, = [r for r in snapshot["deployments"] if r["deployment"] == "assembly"]
    if (replicas["generation"] != replicas["observed"]
            or not replicas["desired"] == replicas["available"] == replicas["ready"]):
        raise ValueError("Unstable deployment")
    order, = await probe.logs(templates["order"], window, 1)
    trace_id = order["trace_id"]
    # Allow for an asynchronous handoff after this window. Remain inside the episode.
    end = min(instant(question["end"]), instant(window["end"]) + timedelta(seconds=90))
    bounds = {"start": window["start"], "end": end.isoformat().replace("+00:00", "Z")}
    rows = await probe.logs(templates["trace"].replace("<<trace>>", trace_id), bounds, tool_limits("logs")["rows"])
    trace = await probe.call("traces-lab__get_tempo_trace", datasourceUid="shop-tempo", trace_id=trace_id, **bounds)
    return dict(sample(order, rows, trace, window, run), assemblyReady=replicas["ready"])


def diagnose(windows: list[Json]) -> str:
    """Recognize only the lab's fixed 4 orders/s, half-large-cart workload."""
    before, mid, after = windows

    def around(value: float | None, target: float) -> bool:
        return value is not None and abs(value - target) < 0.75

    def flowing(w: Json) -> bool:
        return (w["assemblyReady"] == 1 and w["queue"] <= 3 and around(w["acceptedPerSec"], 4)
                and around(w["deliveredPerSec"], 4) and w["status"] == 202 and not w["delayed"])

    if any(w["queue"] is None or (w["assemblyReady"] and w["deliveryP95Ms"] is None) for w in windows):
        raise ValueError("Missing panel data")
    if (not all(flowing(w) and around(w["callsPerAssembly"], 1) and w["productCalls"] == 1 for w in (before, after))
            or before["assemblySha"] != after["assemblySha"]):
        raise ValueError("Baseline and recovery not established")
    if (mid["status"] == 422 and mid["reason"] == "shop_missing" and mid["assemblyReady"] == 1
            and mid["queue"] <= 3 and around(mid["acceptedPerSec"], 2)
            and around(mid["rejectedPerSec"], 2) and around(mid["deliveredPerSec"], 2)):
        return "mismatch"
    if (mid["assemblyReady"] == 0 and mid["queue"] >= 10 and mid["status"] == 202 and mid["delayed"]
            and around(mid["acceptedPerSec"], 4) and around(mid["deliveredPerSec"], 0)
            and mid["assemblySha"] == before["assemblySha"] and mid["productCalls"] == 1):
        return "backlog"
    if (flowing(mid) and mid["assemblySha"] != before["assemblySha"] and mid["productCalls"] == 8
            and around(mid["callsPerAssembly"], 4.5)
            and mid["deliveryP95Ms"] > 1.5 * max(before["deliveryP95Ms"], after["deliveryP95Ms"])):
        return "catalog"
    raise ValueError("No matching diagnosis")


async def confirm_dashboard(probe: Probe, selection: Json, run: str) -> tuple[Json, dict[str, str]]:
    """Use context for discovery only. No dashboard-supplied expression is sent to Prometheus."""
    if selection["uid"] != DASHBOARD_UID:
        raise ValueError("Unexpected dashboard")
    uid = selection["uid"]
    panels = (await probe.call(DASHBOARD, uid=uid))["result"]
    templates = metric_templates(run)
    for name, expr in templates.items():
        targets = [row for row in panels if (row["title"], row.get("refId")) == PANEL_TARGETS[name]]
        if (len(targets) != 1 or targets[0]["datasource"]["uid"] != "shop-prom"
                or targets[0]["query"] != expr.replace(f',run_id="{run}"', "")):
            raise ValueError("Missing or changed dashboard target")
    return dict(selection, verifiedPanels=len(templates)), templates


async def verify(probe: Probe, question: Json, selection: Json) -> Json:
    context, templates = await confirm_dashboard(probe, selection, question["run_id"])
    first = question["windows"][0]
    args = dict(datasourceUid="shop-prom", queryType="range", stepSeconds=tool_limits("metrics")["stepSeconds"],
                startTime=(instant(question["start"]) + timedelta(seconds=15)).isoformat().replace("+00:00", "Z"),
                endTime=question["end"])
    await probe.call(METRICS, deny="query", expr='{__name__=~".+"}', **args)
    await probe.call(LOGS, deny="rows", datasourceUid="shop-loki", startRfc3339=first["start"], endRfc3339=first["end"],
                     logql=log_templates(question["run_id"])["order"], limit=tool_limits("logs")["rows"] + 1)
    panels = {key: (await probe.call(METRICS, expr=expr, **args))["data"]
              for key, expr in templates.items()}
    windows = []
    for w in question["windows"]:
        event = await observe(probe, question, w)
        signals = summarize(panels, w, assembly_ready=event["assemblyReady"], status=event["status"])
        windows.append({**signals, **event})
    cause = diagnose(windows)
    files = {}
    for sha in dict.fromkeys(w["assemblySha"] for w in windows if "assemblySha" in w):
        git = await probe.call("code-lab__get_file_contents", owner="shop", repo="orders", sha=sha,
                               path="assembly.py", with_lines=True, start_line=1, end_line=8)
        lines = json.loads(git["content"])
        if [r["line"] for r in lines] != list(range(1, 9)):
            raise ValueError("Incomplete numbered Git evidence")
        files[sha] = {r["line"]: r["content"].strip() for r in lines}
    baseline = files[windows[0]["assemblySha"]]
    if "return fetch(items)" not in baseline.values():
        raise ValueError("Unexpected baseline")
    location = {}
    if cause == "catalog":
        sha = windows[1]["assemblySha"]
        changed, = [line for line, text in files[sha].items() if baseline[line] != text]
        if baseline[changed] != "return fetch(items)" or files[sha][changed] != "return [fetch([sku])[0] for sku in items]":
            raise ValueError("Code does not explain the observed fan-out")
        location = dict(sha=sha, path="assembly.py", line=changed)
    return dict(cause=cause, context=context, windows=windows, code=location, series=sum(map(len, panels.values())),
                points=sum(len(row["values"]) for data in panels.values() for row in data))


async def calibrate(name: str) -> Json:
    lab = Lab(name)
    question = read(lab.path / "question.json")
    if not lab.delivery or question["profile"] != "delivery" or question["run_id"] != lab.project:
        raise ValueError("Expected an active delivery episode")
    root = lab.vault_path()
    selection = await asyncio.to_thread(local_dashboard, lab)
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        mode = "delivery-lab"
        snapshot = await bundle.pin(field_profile(lab))
        snapshot.install(home, root, "")
        server = StdioServerParameters(
            command=sys.executable, cwd=str(ROOT),
            args=["-s", "-m", "second_brain_gateway", "serve", "--home", str(home),
                  "--revision", snapshot.revision, "--environment", mode],
            env={"PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "gateway")]), "PYTHONSAFEPATH": "1",
                 **{k: os.environ[k] for k in VARIABLES if k in os.environ}},
        )
        async with asyncio.timeout(240), stdio_client(server) as streams:
            async with ClientSession(*streams) as proxy:
                await proxy.initialize()
                visible = {t.name: t.inputSchema for t in (await proxy.list_tools()).tools}
                routes = snapshot.routes[mode]
                if set(visible) != set(routes):
                    raise ValueError("Unexpected Gateway catalog")
                probe = Probe(proxy, {k: r.rule.cost for k, r in routes.items()},
                              {k: r.source for k, r in routes.items()})
                result = await verify(probe, question, selection)
        state = api.status(home, root)
        if any(s["allowed"] != probe.stats[s["id"]]["calls"] or s["errors"] for s in state["sources"]):
            raise ValueError("Unexpected Gateway usage")
        denied = Counter(e["reason"] for e in state["events"] if e["outcome"] == "denied")
        if denied != {"query": 1, "rows": 1}:
            raise ValueError("Unexpected denial history")
        totals = {k: sum(s[k] for s in probe.stats.values()) for k in ("calls", "units", "ms", "textBytes")}
        return dict(result, preset=VERSION, denied=denied, usage=probe.stats, totals=totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="calibration")
    options = parser.parse_args()
    print(json.dumps(asyncio.run(calibrate(options.run)), sort_keys=True, allow_nan=False))
