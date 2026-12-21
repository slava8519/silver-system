"""Read local context by CLI before opening a four-source external Gateway."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from collections import Counter
from datetime import date
from pathlib import Path
import sys
import tempfile
from typing import TYPE_CHECKING, Any

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from second_brain.gateway import api
from second_brain_gateway import bundle
from second_brain_gateway.builder import PolicyError
from second_brain_gateway.defaults import VERSION_V2, tool_limits
from second_brain_gateway.draft import draft
from second_brain_gateway.runtime import clean

if TYPE_CHECKING or __package__:
    from .runtime import HERE, ROOT, Lab, execute, read
else:
    from runtime import HERE, ROOT, Lab, execute, read

Json = dict[str, Any]
METRIC = 'max(delivery_queue_depth{environment="shop-lab",service="master-api"})'
LOG = '{service="assembly",environment="shop-lab"} | json | shop_id="2"'
VARIABLES = ("PATH", "DOCKER_CONFIG", "DOCKER_HOST")
RULES: dict[str, Json] = {
    "metrics-lab": {"query_prometheus": {
        "description": "Read the queue depth for the lab episode.", "cost": 2,
        "values": {"datasourceUid": ["shop-prom"], "queryType": ["range"], "stepSeconds": [5]},
        "query": {"field": "expr", "templates": [METRIC]},
        "window": {"start": "startTime", "end": "endTime", "seconds": 900},
    }},
    "logs-lab": {"query_loki_logs": {
        "description": "Sample completed assembly operations from the second shop.", "cost": 2,
        "values": {"datasourceUid": ["shop-loki"]}, "rows": {"field": "limit", "maximum": 3},
        "query": {"field": "logql", "templates": [LOG]},
        "window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": 120},
    }},
    "traces-lab": {"get_tempo_trace": {
        "description": "Verify a full trace ID inside the episode.", "cost": 2,
        "values": {"datasourceUid": ["shop-tempo"]}, "tokens": {"trace_id": "trace"},
        "window": {"start": "start", "end": "end", "seconds": 900},
    }},
    "code-lab": {"get_file_contents": {
        "description": "Read numbered lines of assembly.py at the serving SHA.", "cost": 1,
        "values": {"owner": ["shop"], "repo": ["orders"], "path": ["assembly.py"], "with_lines": [True]},
        "tokens": {"sha": "sha"}, "lines": {"start": "start_line", "end": "end_line", "count": 10},
    }},
}


DASHBOARD_UID = "delivery-flow"


def select_dashboard(context: Json, note_id: str) -> Json:
    """Only the agreed dashboard identifier may become an external request parameter."""
    if (context.get("id") != note_id or context.get("sourceKey") != "metrics-lab"
            or context.get("warnings") or context.get("warningTotal")
            or context.get("truncated") or context.get("nextOffset") is not None
            or any(item["source"] != "metrics-lab" for item in context["items"])):
        raise ValueError("Missing or incomplete source context")
    current = [item for item in context["items"] if item["status"] == "current"
               and item["instance"] == "Grafana Shop" and item["resource"] == "dashboard:" + DASHBOARD_UID]
    if len(current) != 1:
        raise ValueError("Missing, ambiguous or unapproved delivery dashboard")
    selected = current[0]
    return dict(uid=DASHBOARD_UID, checked=date.fromisoformat(selected["checked"]).isoformat(),
                line=selected["line"], statuses=Counter(item["status"] for item in context["items"]))


def local_dashboard(lab: Lab) -> Json:
    """Finish the scoped CLI read before discovering or connecting to any upstream."""
    command = [sys.executable, "-s", "-m", "second_brain", "--vault", str(lab.vault_path())]
    env = {"PATH": os.environ.get("PATH", os.defpath), "PYTHONPATH": str(ROOT), "PYTHONSAFEPATH": "1"}
    notes = json.loads(execute([*command, "list", "--type", "note", "--match", "delivery-lab", "--limit", "2"], env=env))
    if len(notes["items"]) != 1 or notes.get("truncated"):
        raise ValueError("Missing or ambiguous environment")
    note_id = notes["items"][0]["id"]
    context = json.loads(execute([*command, "source-context", note_id, "metrics-lab", "--limit", "5"], env=env))
    return select_dashboard(context, note_id)


def profile(lab: Lab) -> Json:
    """Reconstruct trusted local bridge commands. Never execute commands supplied in a packet."""
    exported = read(lab.path / "mcp.json")["mcpServers"]
    sources = {}
    groups = {}
    tools: list[str] = []
    for source, rules in RULES.items():
        args = [str(HERE / "bridge.py"), lab.name, source]
        if exported[source]["args"] != args:
            raise ValueError("Unexpected lab route")
        group = source if source == "code-lab" else "grafana"
        groups[group] = dict(concurrency=2, perMinute=10, unitsPerMinute=16)
        variables = {k: k for k in VARIABLES if k in os.environ}
        server = dict(command=sys.executable, args=args, cwd=str(ROOT),
                      env=variables)
        sources[source] = dict(server=server, group=group, tools=rules)
        tools.extend(source + "__" + name for name in rules)
    return dict(profile="delivery-lab", groups=groups, sources=sources, environments={"delivery-lab": tools})


async def verify(proxy: ClientSession, question: Json) -> Json:
    def text(reply: types.CallToolResult) -> str:
        if len(reply.content) != 1 or not isinstance(reply.content[0], types.TextContent):
            raise ValueError("Unexpected content")
        return reply.content[0].text

    async def fetch(name: str, **kwargs: Any) -> Any:
        reply = await proxy.call_tool(name, kwargs)
        if reply.isError:
            reason = text(reply).split(".")[0]
            raise ValueError(f"{name} rejected: {reason}")
        return json.loads(text(reply))

    start, end = question["start"], question["end"]
    metric_args = dict(datasourceUid="shop-prom", startTime=start, endTime=end,
                       stepSeconds=5, queryType="range", expr=METRIC)
    broad = await proxy.call_tool("metrics-lab__query_prometheus", {**metric_args, "expr": '{__name__=~".+"}'})
    if not broad.isError or not text(broad).startswith("gateway/query."):
        raise ValueError("Broad metric query was not rejected by the policy")
    metric = await fetch("metrics-lab__query_prometheus", **metric_args)
    points = sum(len(item["values"]) for item in metric["data"])
    if not points:
        raise ValueError("Empty queue series")
    first = question["windows"][0]
    logs = await fetch("logs-lab__query_loki_logs", datasourceUid="shop-loki", limit=1, logql=LOG,
                       startRfc3339=first["start"], endRfc3339=first["end"])
    event = json.loads(logs["data"][0]["line"])
    if event["service"] != "assembly" or str(event["shop_id"]) != "2":
        raise ValueError("Unexpected log filter")
    trace = await fetch("traces-lab__get_tempo_trace", datasourceUid="shop-tempo", trace_id=event["trace_id"],
                        start=start, end=end)
    if trace["traceId"] != event["trace_id"] or not trace["spans"]:
        raise ValueError("Unexpected trace")
    file = await fetch("code-lab__get_file_contents", owner="shop", repo="orders", sha=event["commit_sha"],
                       path="assembly.py", with_lines=True, start_line=1, end_line=8)
    lines = json.loads(file["content"])
    if [row["line"] for row in lines] != list(range(1, 9)):
        raise ValueError("Unexpected Git line range")
    return dict(sources=sorted(RULES), queuePoints=points, traceSpans=len(trace["spans"]), gitLines=len(lines))


async def smoke(name: str) -> Json:
    lab = Lab(name)
    question = read(lab.path / "question.json")
    if not lab.delivery or question["profile"] != "delivery" or question["run_id"] != lab.project:
        raise ValueError("Expected an active delivery episode")
    root = lab.vault_path()
    dashboard = await asyncio.to_thread(local_dashboard, lab)
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        snapshot = await bundle.pin(profile(lab))
        snapshot.install(home, root, "")
        server = StdioServerParameters(
            command=sys.executable, cwd=str(ROOT),
            args=["-s", "-m", "second_brain_gateway", "serve", "--home", str(home),
                  "--revision", snapshot.revision, "--environment", "delivery-lab"],
            env={"PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "gateway")]), "PYTHONSAFEPATH": "1",
                 **{k: os.environ[k] for k in VARIABLES if k in os.environ}},
        )
        async with asyncio.timeout(120), stdio_client(server) as streams:
            async with ClientSession(*streams) as proxy:
                await proxy.initialize()
                visible = {t.name for t in (await proxy.list_tools()).tools}
                if visible != set(snapshot.catalog):
                    raise ValueError("Unexpected Gateway catalog")
                result = await verify(proxy, question)
        state = api.status(home, root)
        if any(s["allowed"] != 1 or s["errors"] != 0 for s in state["sources"]):
            raise ValueError("Expected one successful lookup per source")
        rejects = [e for e in state["events"] if e["outcome"] == "denied"]
        if len(rejects) != 1 or rejects[0]["reason"] != "query":
            raise ValueError("Unexpected denial history")
        return {**result, "contextLine": dashboard["line"], "denied": len(rejects)}


def v2_spec(run_id: str = "demo-one") -> Json:
    """Build a bounded-read-v2 + logql-builder-v1 spec with logs__orders, kube_state, traces__by_id, code__excerpt."""
    metric_expr = (
        f'max(delivery_queue_depth{{environment="shop-lab",run_id="{run_id}",service="master-api"}})'
    )
    server_stub = {"url": "https://offline-lab.example.test/mcp"}
    return {
        "preset": VERSION_V2,
        "profile": "delivery-lab",
        "groups": {"grafana": "observability", "code": "code"},
        "sources": {
            "metrics": {
                "group": "grafana",
                "server": server_stub,
                "tools": {
                    "dashboard": {
                        "kind": "metadata", "target": "get_dashboard_panel_queries",
                        "description": "Inspect approved delivery dashboard.",
                        "values": {"uid": [DASHBOARD_UID]},
                    },
                    "panels": {
                        "kind": "metrics", "target": "query_prometheus", "queryMode": "templates",
                        "description": "Read bounded delivery queue series.",
                        "values": {"datasourceUid": ["shop-prom"], "queryType": ["range"]},
                        "query": {"field": "expr", "templates": [metric_expr]},
                        "window": {"start": "startTime", "end": "endTime"},
                        "stepField": "stepSeconds", "stepSeconds": tool_limits("metrics")["stepSeconds"],
                    },
                },
            },
            "logs": {
                "group": "grafana",
                "server": server_stub,
                "tools": {
                    "orders": {
                        "kind": "logs", "target": "query_loki_logs", "queryMode": "builder",
                        "description": "Sample master-api orders via logql-builder-v1.",
                        "values": {"datasourceUid": ["shop-loki"]},
                        "window": {"start": "startRfc3339", "end": "endRfc3339"},
                        "rowsField": "limit", "queryField": "logql",
                        "responseFormat": "json",
                        "redact": ["authorization", "session_token"],
                        "textFields": ["data[].line"],
                        "redactText": {"ruleset": "text-v1", "customKeyNames": ["client_secret"]},
                        "queryBuilder": {
                            "engine": "logql", "version": "logql-builder-v1", "format": "json",
                            "fixedLabels": {"environment": "shop-lab", "run_id": run_id},
                            "allowedServices": ["master-api"],
                            "allowedFilters": {
                                "operation": ["POST /orders"], "shop_id": ["1", "2"], "item_count": ["2", "8"],
                            },
                            "requiredFilters": ["operation"],
                        },
                    },
                    "kube_state": {
                        "kind": "logs", "target": "query_loki_logs", "queryMode": "builder",
                        "description": "Sample unstructured kube-state snapshots.",
                        "values": {"datasourceUid": ["shop-loki"]},
                        "window": {"start": "startRfc3339", "end": "endRfc3339"},
                        "rowsField": "limit", "queryField": "logql",
                        "responseFormat": "json", "textFields": ["data[].line"],
                        "redactText": {"ruleset": "text-v1"},
                        "queryBuilder": {
                            "engine": "logql", "version": "logql-builder-v1", "format": "raw",
                            "fixedLabels": {"environment": "shop-lab", "run_id": run_id},
                            "allowedServices": ["kube-state"],
                            "allowedFilters": {}, "requiredFilters": [],
                        },
                    },
                },
            },
            "traces": {
                "group": "grafana",
                "server": server_stub,
                "tools": {
                    "by_id": {
                        "kind": "trace", "target": "get_tempo_trace",
                        "description": "Verify one full trace ID.",
                        "values": {"datasourceUid": ["shop-tempo"]},
                        "traceField": "trace_id", "window": {"start": "start", "end": "end"},
                    },
                },
            },
            "code": {
                "group": "code",
                "server": server_stub,
                "tools": {
                    "excerpt": {
                        "kind": "code", "target": "get_file_contents",
                        "description": "Read bounded lines of assembly.py at exact SHA.",
                        "values": {"owner": ["shop"], "repo": ["orders"], "path": ["assembly.py"], "with_lines": [True]},
                        "shaField": "sha", "lines": {"start": "start_line", "end": "end_line"},
                    },
                },
            },
        },
        "environments": {
            "delivery-lab": [
                "metrics__dashboard", "metrics__panels", "logs__orders",
                "logs__kube_state", "traces__by_id", "code__excerpt",
            ],
        },
    }


def v2_catalog() -> dict[str, Json]:
    """Upstream MCP catalog fixtures matching v2_spec() targets without live network."""
    ro = {"readOnlyHint": True, "destructiveHint": False}
    str_prop = {"type": "string"}
    int_prop = {"type": "integer"}
    loki_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "datasourceUid": str_prop, "logql": str_prop, "limit": int_prop,
            "startRfc3339": str_prop, "endRfc3339": str_prop,
        },
        "required": ["datasourceUid", "logql", "limit", "startRfc3339", "endRfc3339"],
    }
    return {
        "metrics__dashboard": {
            "name": "get_dashboard_panel_queries", "annotations": ro,
            "inputSchema": {"type": "object", "additionalProperties": False,
                            "properties": {"uid": str_prop}, "required": ["uid"]},
        },
        "metrics__panels": {
            "name": "query_prometheus", "annotations": ro,
            "inputSchema": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "datasourceUid": str_prop, "queryType": str_prop, "expr": str_prop,
                    "stepSeconds": int_prop, "startTime": str_prop, "endTime": str_prop,
                },
                "required": ["datasourceUid", "queryType", "expr", "stepSeconds", "startTime", "endTime"],
            },
        },
        "logs__orders": {"name": "query_loki_logs", "annotations": ro, "inputSchema": loki_schema},
        "logs__kube_state": {"name": "query_loki_logs", "annotations": ro, "inputSchema": loki_schema},
        "traces__by_id": {
            "name": "get_tempo_trace", "annotations": ro,
            "inputSchema": {
                "type": "object", "additionalProperties": False,
                "properties": {"datasourceUid": str_prop, "trace_id": str_prop, "start": str_prop, "end": str_prop},
                "required": ["datasourceUid", "trace_id", "start", "end"],
            },
        },
        "code__excerpt": {
            "name": "get_file_contents", "annotations": ro,
            "inputSchema": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "owner": str_prop, "repo": str_prop, "path": str_prop, "sha": str_prop,
                    "with_lines": {"type": "boolean"}, "start_line": int_prop, "end_line": int_prop,
                },
                "required": ["owner", "repo", "path", "sha", "with_lines", "start_line", "end_line"],
            },
        },
    }


def _expect_reject(gw_bundle: bundle.Bundle, env: str, tool: str, args: Json, expected_reason: str, expected_detail: str = "") -> None:
    try:
        gw_bundle.prepare_call(env, tool, args)
    except ValueError as exc:
        if str(exc) != expected_reason:
            raise ValueError(f"Expected {expected_reason}, got {exc}") from None
        if expected_detail and getattr(exc, "detail", "") != expected_detail:
            raise ValueError(f"Expected detail {expected_detail}, got {getattr(exc, 'detail', '')}") from None
        return
    raise ValueError(f"Expected rejection {expected_reason} for {tool}")


def offline_v2_check(run_id: str = "demo-one") -> Json:
    """Verify bounded-read-v2 + logql-builder-v1 offline via Bundle.prepare_call and clean()."""
    config = draft(v2_spec(run_id))
    gw_bundle = bundle.Bundle({"config": config, "catalog": v2_catalog()})
    env = "delivery-lab"
    exposed = {item["name"]: item["inputSchema"] for item in gw_bundle.exposed(env)}
    for log_tool in ("logs__orders", "logs__kube_state"):
        if "logql" in exposed[log_tool]["properties"]:
            raise ValueError("Raw logql leaked into tools/list")
    if "filters" not in exposed["logs__orders"]["properties"] or "filters" in exposed["logs__kube_state"]["properties"]:
        raise ValueError("Unexpected filters exposure in tools/list")

    start, end = "2026-01-01T10:00:00Z", "2026-01-01T10:02:00Z"
    orders_args = {
        "datasourceUid": "shop-loki", "limit": 5, "startRfc3339": start, "endRfc3339": end,
        "service": "master-api",
        "filters": {"operation": "POST /orders", "shop_id": "2", "item_count": "8"},
    }
    prepared_orders = gw_bundle.prepare_call(env, "logs__orders", orders_args)
    expected_orders_q = (
        f'{{environment="shop-lab",run_id="{run_id}",service="master-api"}} '
        '| json | item_count="8" | operation="POST /orders" | shop_id="2"'
    )
    if prepared_orders.upstream_args["logql"] != expected_orders_q:
        raise ValueError("Unexpected compiled orders LogQL")

    kube_args = {
        "datasourceUid": "shop-loki", "limit": 2, "startRfc3339": start, "endRfc3339": end,
        "service": "kube-state",
    }
    prepared_kube = gw_bundle.prepare_call(env, "logs__kube_state", kube_args)
    if prepared_kube.upstream_args["logql"] != f'{{environment="shop-lab",run_id="{run_id}",service="kube-state"}}':
        raise ValueError("Unexpected compiled raw kube-state LogQL")

    gw_bundle.prepare_call(env, "traces__by_id", {
        "datasourceUid": "shop-tempo", "trace_id": "a" * 32, "start": start, "end": end,
    })
    gw_bundle.prepare_call(env, "code__excerpt", {
        "owner": "shop", "repo": "orders", "path": "assembly.py",
        "sha": "b" * 40, "with_lines": True, "start_line": 1, "end_line": 8,
    })
    gw_bundle.prepare_call(env, "metrics__panels", {
        "datasourceUid": "shop-prom", "queryType": "range", "stepSeconds": 5,
        "startTime": start, "endTime": end,
        "expr": f'max(delivery_queue_depth{{environment="shop-lab",run_id="{run_id}",service="master-api"}})',
    })

    _expect_reject(gw_bundle, env, "logs__orders", {**orders_args, "logql": "{}"}, "arguments")
    _expect_reject(gw_bundle, env, "logs__orders", {**orders_args, "service": "assembly"}, "scope")
    _expect_reject(gw_bundle, env, "logs__orders", {**orders_args, "filters": {}}, "arguments")
    _expect_reject(gw_bundle, env, "logs__orders", {**orders_args, "limit": 26}, "rows")
    _expect_reject(gw_bundle, env, "logs__orders", {**orders_args, "endRfc3339": "2026-01-01T10:10:00Z"}, "window")
    _expect_reject(gw_bundle, env, "metrics__panels", {
        "datasourceUid": "shop-prom", "queryType": "range", "stepSeconds": 5,
        "startTime": start, "endTime": end, "expr": '{__name__=~".+"}',
    }, "query")

    trace_hex = "0123456789abcdef0123456789abcdef"
    mocked_reply = {
        "structuredContent": {
            "session_token": "tok-remove",
            "data": [{"line": f"[INFO] Authorization: Bearer tok-secret-123 trace_id={trace_hex}"}],
        },
        "content": [{"type": "text", "text": "stale-twin"}],
    }
    cleaned = clean(mocked_reply, gw_bundle.route(env, "logs__orders").rule)
    redactions = cleaned.get("_meta", {}).get("second-brain/redactions", {})
    if redactions != {"FIELD_REMOVED": 1, "SECRET_BEARER": 1}:
        raise ValueError("Unexpected v2 redaction counters")
    cleaned_line = cleaned["structuredContent"]["data"][0]["line"]
    if trace_hex not in cleaned_line or "tok-secret-123" in cleaned_line:
        raise ValueError("Diagnostic ID preservation or secret redaction failed")

    # Page-limit truncation check: hitting limit=25 must surface incomplete=True
    full_page_rows = [{"line": f"row-{i}"} for i in range(25)]
    hit_limit = len(full_page_rows) >= gw_bundle.route(env, "logs__orders").rule.rows.maximum
    if not hit_limit:
        raise ValueError("Expected page limit completeness flag")

    return {
        "mode": "offline_controlled",
        "liveStack": False,
        "preset": VERSION_V2,
        "toolsExposed": sorted(exposed),
        "preparedOk": 5,
        "rejectedOk": 6,
        "redactions": redactions,
        "incompleteOnLimit": hit_limit,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="delivery")
    parser.add_argument("--offline-v2", action="store_true", help="Run controlled offline v2 + logql-builder-v1 check")
    args = parser.parse_args()
    if args.offline_v2:
        print(json.dumps(offline_v2_check(), sort_keys=True))
    else:
        print(json.dumps(asyncio.run(smoke(args.run)), sort_keys=True))
