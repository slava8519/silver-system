"""Export synthetic connections and probe all four real MCP servers through stdio."""
from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import sys
import time
from typing import Any

if __package__:
    from .bridge import DELIVERY_TOOLS, TOOLS, Stdio, upstream
    from .contract import check
    from .runtime import HERE, Lab, read, request, write
else:
    from bridge import DELIVERY_TOOLS, TOOLS, Stdio, upstream
    from contract import check
    from runtime import HERE, Lab, read, request, write


def export_profile(lab: Lab) -> None:
    docker_path = shutil.which("docker")
    if not docker_path:
        raise RuntimeError("Docker CLI unavailable")
    variables = {"PATH": str(os.path.dirname(docker_path)) + os.pathsep + os.defpath}
    for key in ("DOCKER_CONFIG", "DOCKER_HOST", "DOCKER_CONTEXT"):
        if key in os.environ:
            variables[key] = os.environ[key]
    servers, toml = {}, []
    for source in (DELIVERY_TOOLS if lab.delivery else TOOLS):
        entry = dict(command=sys.executable, args=[str(HERE / "bridge.py"), lab.name, source])
        if source != "second-brain":
            entry["env"] = variables
        servers[source] = entry
        toml.append(f"[mcp_servers.{source}]")
        for key in ("command", "args"):
            toml.append(f"{key} = {json.dumps(entry[key], ensure_ascii=False)}")
        if "env" in entry:
            toml.append(f"[mcp_servers.{source}.env]")
            toml += [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in variables.items()]
        toml.append("")
    write(lab.path / "mcp.json", dict(mcpServers=servers))
    (lab.path / "codex.toml").write_text("\n".join(toml), encoding="utf-8")


def query_window(minutes: int = 3) -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    return tuple(t.strftime("%Y-%m-%dT%H:%M:%SZ") for t in (now - timedelta(minutes=minutes), now))


def telemetry(metrics: Stdio, logs: Stdio, request_id: str, sha: str) -> dict[str, Any]:
    deadline = time.monotonic() + 75
    reason = "Waiting for telemetry"
    while time.monotonic() < deadline:
        start, end = query_window()
        try:
            actual = json.loads(metrics.call("query_prometheus", datasourceUid="shop-prom", stepSeconds=5,
                                startTime=start, endTime=end, expr='orders_requests_total{cart_size="8"}',
                                queryType="range"))["data"]
            if not any(row["values"] and row["values"][-1][0] > time.time() - 20
                       and float(row["values"][-1][1]) > 0 for row in actual):
                raise RuntimeError("Prometheus: no fresh orders")
            lines = json.loads(logs.call("query_loki_logs", datasourceUid="shop-loki", limit=20,
                               startRfc3339=start, endRfc3339=end,
                               logql='{service=~"orders|pricing"} |= "' + request_id + '"'))["data"]
            rows = [json.loads(row["line"]) for row in lines]
            services = {r["service"] for r in rows if r.get("request_id") == request_id}
            if services != {"orders", "pricing"}:
                raise RuntimeError(f"Loki: expected both hops, saw {sorted(services)}")
            if sha and not any(r["service"] == "orders" and r.get("commit_sha") == sha for r in rows):
                raise RuntimeError("Loki: unexpected running commit")
            return dict(request_id=request_id, services=sorted(services), points=sum(len(r["values"]) for r in actual))
        except (RuntimeError, ValueError, KeyError) as error:
            reason = str(error)
            time.sleep(2)
    raise RuntimeError(reason)


def verify_git(git: Stdio, refs: dict[str, str]) -> None:
    changes = json.loads(git.call("commit_read", method="compare", owner="shop", repo="orders",
                                  base=refs["A"], head=refs["B"]))
    if not any(row.get("sha") == refs["B"] for row in changes["commits"]):
        raise RuntimeError("Missing Git revision")
    # HEAD has the same function as both releases, on a different line.
    for version, expected in (("A", "return quote(items)"), ("B", "return sum(quote([item]) for item in items)")):
        raw = json.loads(git.call("get_file_contents", owner="shop", repo="orders", path="orders.py",
                                  sha=refs[version], with_lines=True))
        lines = {row["line"]: row["content"].strip() for row in json.loads(raw["content"])}
        if lines.get(8) != expected:
            raise RuntimeError("Git returned the wrong source for the requested SHA")


def verify(lab: Lab) -> dict[str, Any]:
    """The controller tests live freshness independently of any older challenge window."""
    with ExitStack() as stack:
        clients, catalog = {}, {}
        for source, allowed in TOOLS.items():
            client = stack.enter_context(Stdio(*upstream(lab, source)))
            tools = client.discover()
            names = {t["name"] for t in tools}
            if not allowed <= names:
                raise RuntimeError(f"{source}: missing {allowed - names}")
            if source != "second-brain" and names - allowed and (
                source == "code-lab" or any(n.startswith(("create_", "update_", "delete_")) for n in names)
            ):
                raise RuntimeError(f"Unexpected access: {source}")
            catalog[source] = {"tools": [t for t in tools if t["name"] in allowed]}
            clients[source] = client
        write(lab.path / "catalog.json", catalog)
        contract = check(read(HERE / "profiles/shop-lab.json"), catalog)
        if not contract["complete"]:
            raise RuntimeError(f"MCP contract mismatch: {contract}")
        cards = json.loads(clients["second-brain"].call("record_get", type="note", match="shop-lab"))
        if len(cards["items"]) != 1:
            raise RuntimeError("Missing or ambiguous synthetic environment")
        card = json.loads(clients["second-brain"].call("record_get", id=cards["items"][0]["id"]))
        if "environment/v1" not in card["aliases"] or not all(k in card["body"] for k in TOOLS if k.endswith("-lab")):
            raise RuntimeError("Synthetic environment is incomplete")
        metrics = clients["metrics-lab"]
        panels = json.loads(metrics.call("get_dashboard_panel_queries", uid="orders-latency"))
        if not any("orders_request_duration_seconds_bucket" in row["query"] for row in panels):
            raise RuntimeError("Missing orders histogram panel")
        sample = json.loads(request(lab.url("orders") + "/orders", {"items": list(range(1, 9))}))
        sha = sample.get("commit_sha", "")
        if sha and sha != lab.data["active"]:
            raise RuntimeError("Mismatch between traffic and deployment")
        measured = telemetry(metrics, clients["logs-lab"], sample["request_id"], sha)
        verify_git(clients["code-lab"], lab.data["refs"])
        return {"sources": sorted(catalog), "panels": len(panels), "telemetry": measured,
                "traffic_sha": sha or None, "revision_comparison": True}
