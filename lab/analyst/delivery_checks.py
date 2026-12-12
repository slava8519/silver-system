"""Cross-check synthetic order cohorts against independent MCP observations."""
from __future__ import annotations

from collections import Counter
import math
from typing import Any

if __package__:
    from .bridge import instant
    from .delivery_platform import ROLES
else:
    from bridge import instant
    from delivery_platform import ROLES


def points(packet: dict, phase: dict, title: str, **labels: str) -> dict[float, float]:
    start = instant(phase["start"]).timestamp() + 15
    end = instant(phase["end"]).timestamp()
    matches = [row for panel in packet["metrics"] if panel["panel"] == title for row in panel["series"]
               if all(row["metric"].get(k) == v for k, v in labels.items())]
    if len(matches) != 1:
        raise ValueError(f"Missing or ambiguous panel {title} {labels}")
    return {t: float(v) for t, v in matches[0]["values"] if start <= t < end and math.isfinite(float(v))}


def check_panels(packet: dict, phase: dict, blocked: bool) -> None:
    admitted = 4 * phase["accepted"] / phase["submitted"]
    signals = [points(packet, phase, "Orders by status", status="202"),
               points(packet, phase, "Throughput", panel_ref="A"),
               points(packet, phase, "Throughput", panel_ref="C"),
               points(packet, phase, "Queue depth")]
    expected = [admitted, admitted, 0 if blocked else admitted]
    in_step = [{t for t, value in series.items() if abs(value - rate) <= 0.6}
               for series, rate in zip(signals, expected)]
    in_step.append({t for t, value in signals[-1].items() if (value >= 10 if blocked else value <= 3)})
    for role in ROLES:
        status = 0 if blocked and role == "assembly" else 1
        in_step.append({t for t, value in points(packet, phase, "Scrape health", job=role).items() if value == status})
    if phase["rejected"]:
        in_step.append({t for t, v in points(packet, phase, "Orders by status", status="422").items()
                        if abs(v - (4 - admitted)) <= 0.6})
    if not blocked:
        # The panel averages both equally frequent cart sizes. The reference
        # product_calls is specific to eight-item orders.
        calls = (1 + phase["product_calls"]) / 2
        in_step.append({t for t, value in points(packet, phase, "Products calls per assembly").items()
                        if abs(value - calls) < 0.7})
        in_step.append({t for t, value in points(packet, phase, "Delivery · p95").items()
                        if math.isclose(value * 1000, phase["p95_ms"], rel_tol=0.4)})
    if not set.intersection(*in_step):
        raise ValueError(f"No simultaneous MCP measurements match phase {phase['start']}")
    for role in ROLES:
        if blocked and role == "assembly":
            continue
        for target in ("loki", "tempo"):
            errors = points(packet, phase, "Telemetry export errors", service=role, target=target)
            if not errors or any(errors.values()):
                raise ValueError("Missing or incomplete telemetry export")


def check_trace(sample: dict, phase: dict, run: str, blocked: bool, files: dict[str, Any]) -> None:
    trace = sample["trace"]
    rows = {r["span_id"]: r for r in sample["logs"]}
    spans = [(svc["serviceName"], span) for svc in trace["services"] for span in svc["spans"]]
    if (len(rows) != len(sample["logs"]) or len(rows) != len(spans)
            or set(rows) != {span["spanId"] for _, span in spans}):
        raise ValueError("Tempo and Loki spans disagree")
    roots = [r for r in rows.values() if not r["parent_span_id"]]
    if len(roots) != 1 or roots[0]["operation"] != "POST /orders":
        raise ValueError("Missing or ambiguous order")
    order = roots[0]
    if not instant(phase["start"]) <= instant(order["timestamp"]) < instant(phase["end"]):
        raise ValueError("Sample is from another phase")
    parents = {"POST /shops": "POST /orders", "orders publish": "POST /orders",
               "orders consume": "orders publish", "POST /deliver": "orders consume",
               "INSERT deliveries": "POST /deliver"}
    owners = {"POST /orders": "master-api", "orders publish": "master-api", "POST /shops": "shops",
              "POST /products": "products", "orders consume": "assembly",
              "POST /deliver": "courier", "INSERT deliveries": "courier"}
    for service, span in spans:
        event = rows[span["spanId"]]
        parent = span.get("parentSpanId", "")
        if (service != event["service"] or service != owners.get(span["name"]) or span["name"] != event["operation"]
                or event["parent_span_id"] != parent or (parent and parent not in rows)
                or event["run_id"] != run or event["environment"] != "shop-lab" or event["shop_id"] != 2
                or event["order_id"] != order["order_id"] or event["trace_id"] != trace["traceId"]
                or any(event[key] != span["attributes"][key] for key in
                       ("commit_sha", "order_id", "run_id", "instance", "status", "item_count"))):
            raise ValueError("Unrelated trace, log or deployment")
        if parent:
            allowed = ("POST /orders", "orders consume") if span["name"] == "POST /products" else (parents.get(span["name"]),)
            if rows[parent]["operation"] not in allowed:
                raise ValueError("Disconnected parent span")
    calls = int(phase["product_calls"])
    expected = {"POST /orders": 1, "POST /shops": 1}
    if phase["rejected"]:
        if order["status"] != 422 or any(r.get("reason") != "shop_missing" for r in rows.values()):
            raise ValueError("Missing rejection reason")
    else:
        expected.update({"POST /products": 1 + calls, "orders publish": 1, "orders consume": 1,
                         "POST /deliver": 1, "INSERT deliveries": 1})
    if Counter(r["operation"] for r in rows.values()) != expected:
        raise ValueError("Incomplete order trace")
    if phase["rejected"]:
        return
    assembly = next(r for r in rows.values() if r["operation"] == "orders consume")
    products = [r for r in rows.values() if r["operation"] == "POST /products"
                and r["parent_span_id"] == assembly["span_id"]]
    sha = phase["assembly_sha"]
    if (assembly["commit_sha"] != sha or assembly["product_calls"] != calls or len(products) != calls
            or order["status"] != 202 or order["item_count"] != 8
            or sum(r["item_count"] for r in products) != 8):
        raise ValueError("No matching assembly call chain")
    if blocked != (instant(assembly["timestamp"]) > instant(phase["end"])):
        raise ValueError("Unexpected time of completion")
    code = "return [fetch([sku])[0] for sku in items]" if calls == 8 else "return fetch(items)"
    if not any(row["line"] == 8 and row["content"].strip() == code for row in files.get(sha, [])):
        raise ValueError("Git lacks the code executed by assembly")


def check_deployments(packet: dict, phase: dict, blocked: bool) -> None:
    snapshots = [s for s in packet["deployments"] if s["run_id"] == packet["question"]["run_id"]
                 and s["namespace"] == "delivery" and s["service"] == "kube-state"
                 and instant(phase["start"]) <= instant(s["timestamp"]) < instant(phase["end"])]
    if len(snapshots) != 1 or sorted(r["deployment"] for r in snapshots[0]["deployments"]) != sorted(ROLES):
        raise ValueError("Missing or duplicate Kubernetes snapshot")
    for row in snapshots[0]["deployments"]:
        replicas = 0 if blocked and row["deployment"] == "assembly" else 1
        if (row["generation"] != row["observed"] or
                not row["desired"] == row["ready"] == row["available"] == replicas):
            raise ValueError("Kubernetes deployment is not at the expected replica count")


def check(packet: dict, truth: dict) -> None:
    question = packet["question"]
    if (any(question[k] != truth[k] for k in ("start", "end")) or len(packet["samples"]) != 3
            or len(truth["phases"]) != 3 or packet["code"]["repo"] != "shop/orders"):
        raise ValueError("Wrong episode")
    files = {f["sha"]: f["lines"] for f in packet["code"]["files"] if f["path"] == "assembly.py"}
    for index, phase in enumerate(truth["phases"]):
        blocked = truth["case"] == "backlog" and index == 1
        if question.get("deployment_log"):
            check_deployments(packet, phase, blocked)
        check_panels(packet, phase, blocked)
        check_trace(packet["samples"][index], phase, question["run_id"], blocked, files)
