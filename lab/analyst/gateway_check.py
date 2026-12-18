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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="delivery")
    print(json.dumps(asyncio.run(smoke(parser.parse_args().run)), sort_keys=True))
