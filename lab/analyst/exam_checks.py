"""Private admission checks for the blind test. These reads do not count as analyst calls."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from statistics import median
from typing import Any

if __package__:
    from .bridge import DELIVERY_TOOLS, Stdio, exam_question, instant
    from .delivery_checks import check_deployments, points
    from .delivery_evidence import logs, metrics, sources
    from .exam_cases import CASES
    from .exam_read import profile
    from .runtime import Lab, read, utc, write
else:
    from bridge import DELIVERY_TOOLS, Stdio, exam_question, instant
    from delivery_checks import check_deployments, points
    from delivery_evidence import logs, metrics, sources
    from exam_cases import CASES
    from exam_read import profile
    from runtime import Lab, read, utc, write


def observe(lab: Lab, episode: str, truth: dict) -> dict[str, Any]:
    task = exam_question(lab, episode)
    with ExitStack() as stack:
        clients = {}
        for source, entry in profile(lab, episode).items():
            client = Stdio([entry["command"], *entry["args"]], dict(os.environ, **entry.get("env", {})))
            clients[source] = stack.enter_context(client)
            if {r["name"] for r in client.discover()} != DELIVERY_TOOLS[source]:
                raise RuntimeError(f"Unexpected {source} capabilities")
        brain = clients["second-brain"]
        ids = json.loads(brain.call("record_get", match="delivery-lab", type="note"))["items"]
        if len(ids) != 1 or "environment/v1" not in json.loads(brain.call("record_get", id=ids[0]["id"]))["aliases"]:
            raise ValueError("Missing or ambiguous environment")
        prom = clients["metrics-lab"]
        panels = metrics(prom, task)
        dashboard = json.loads(prom.call("get_dashboard_panel_queries", uid="delivery-flow"))
        title = "Database writes · p95"
        query = next(r["query"] for r in dashboard if r["title"] == title)
        raw = prom.call("query_prometheus", datasourceUid="shop-prom", expr=query, queryType="range",
                        startTime=task["start"], endTime=task["end"], stepSeconds=5)
        panels.append(dict(panel=title, expression=query, stepSeconds=5, series=json.loads(raw)["data"]))
        loki = clients["logs-lab"]
        snapshots = logs(loki, '{service="kube-state"}', task, 8)
        samples, gaps = [], []
        for phase in truth["phases"]:
            trace = phase["examples"][2]["trace"]  # shop 1, large cart even in a partial outage
            rows = logs(loki, '{environment="shop-lab"} |= "' + trace + '"', task, 25)
            if truth["case"] == "partial":
                if rows:
                    raise ValueError("Log gap was not reproduced")
                # Check the whole interval for application logs, plus one
                # known-good ID per phase behind the real trace reader.
                confirm_gap(clients["traces-lab"], task, trace)
                gaps.append(trace)
                continue
            data = clients["traces-lab"].call("get_tempo_trace", datasourceUid="shop-tempo",
                                              trace_id=trace, start=task["start"], end=task["end"])
            samples.append(dict(logs=rows, trace=json.loads(data)))
        if gaps and logs(loki, '{environment="shop-lab",service!="kube-state"}', task, 1):
            raise ValueError("Unexpected application logs")
        return dict(question=task, observedAt=utc(), metrics=panels, deployments=snapshots,
                    samples=samples, gaps=gaps, code=sources(clients["code-lab"], samples))


def confirm_gap(client: Stdio, task: dict, trace: str) -> None:
    try:
        raw = client.call("get_tempo_trace", datasourceUid="shop-tempo", trace_id=trace,
                          start=task["start"], end=task["end"])
    except RuntimeError as exc:
        if not any(t in str(exc).lower() for t in ("404", "not found", "no trace")):
            raise
    else:
        if json.loads(raw).get("services"):
            raise ValueError("Trace gap was not reproduced")


def check_trace(sample: dict, phase: dict, database: str, run_id: str, calls: int) -> None:
    trace = sample["trace"]
    example = phase["examples"][2]
    rows = sample["logs"]
    spans = {s["spanId"]: s for service in trace["services"] for s in service["spans"]}
    if (trace["traceId"] != example["trace"] or len(rows) != len(spans)
            or set(spans) != {r["span_id"] for r in rows}):
        raise ValueError("Missing log or trace spans")
    for row in rows:
        span = spans[row["span_id"]]
        if (row["trace_id"] != trace["traceId"] or row["order_id"] != example["id"]
                or row["run_id"] != run_id or row["environment"] != "shop-lab"
                or row["operation"] != span["name"] or row["status"] != span["attributes"]["status"]
                or row["commit_sha"] != span["attributes"]["commit_sha"]
                or row["parent_span_id"] != span.get("parentSpanId", "")):
            raise ValueError("Trace and logs disagree")
    orders = [r for r in rows if r["operation"] == "POST /orders"]
    if (len(orders) != 1 or orders[0]["status"] != 202 or orders[0]["parent_span_id"]
            or not instant(phase["start"]) <= instant(orders[0]["timestamp"]) < instant(phase["end"])):
        raise ValueError("Missing or misplaced admission")
    executions = [r for r in rows if r["operation"] == "orders consume" and r["status"] == 200]
    if len(executions) != 1 or executions[0]["product_calls"] != calls:
        raise ValueError("Assembly execution does not match cohort")
    products = [r for r in rows if r["operation"] == "POST /products"
                and r["parent_span_id"] == executions[0]["span_id"]]
    if len(products) != calls or sum(r["item_count"] for r in products) != example["size"]:
        raise ValueError("Catalogue calls are missing or misattributed")
    for service in ("assembly", "shops"):
        if {r["commit_sha"] for r in rows if r["service"] == service} != {phase[service + "_sha"]}:
            raise ValueError("Wrong deployment in sample")
    writes = [r for r in rows if r["operation"] == "INSERT deliveries"]
    successful = [r for r in writes if r["status"] == 200]
    if len(successful) != 1:
        raise ValueError("Missing completion")
    if database == "slow" and min(r["duration_ms"] for r in writes) < 140:
        raise ValueError("Delayed insert not visible")
    if database == "reject":
        failed = {r["operation"] for r in rows if r["status"] == 503}
        if (not {"INSERT deliveries", "POST /deliver", "orders consume"} <= failed
                or instant(successful[0]["timestamp"]) <= instant(phase["end"])):
            raise ValueError("No matching cascade and retry")


def verify(packet: dict, truth: dict) -> None:
    case = truth["case"]
    windows = [dict(start=p["start"], end=p["end"]) for p in truth["phases"]]
    if (len(truth["phases"]) != 4 or any(packet["question"][k] != truth[k] for k in ("start", "end", "run_id"))
            or packet["question"]["windows"] != windows or packet["code"]["repo"] != "shop/orders"
            or len(packet["samples"]) != (0 if case == "partial" else 4)):
        raise ValueError("Wrong exercise or incomplete observations")
    if case == "partial" and packet.get("gaps") != [p["examples"][2]["trace"] for p in truth["phases"]]:
        raise ValueError("Missing trace gap checks")
    for i, phase in enumerate(truth["phases"]):
        check_deployments(packet, phase, False)
        plan = CASES[case][i]
        def values(title: str, **labels: str) -> list[float]:
            result = list(points(packet, phase, title, **labels).values())
            if not result:
                raise ValueError("No complete windows for " + title)
            return result
        admission = plan.rate / 2 if plan.missing else plan.rate
        if abs(median(values("Orders by status", status="202")) - admission) > 0.75:
            raise ValueError("Admission rate not reproduced")
        if plan.missing and abs(median(values("Orders by status", status="422")) - admission) > 0.6:
            raise ValueError("Missing business rejections")
        writes = median(values("Database writes · p95"))
        if (writes > .12) != (plan.database == "slow"):
            raise ValueError("Unexpected write duration")
        queue = values("Queue depth")
        if plan.rate > 4 or plan.database == "reject":
            if min(phase["queue"], max(queue)) < 10 or phase["queue_p95_ms"] < 1000:
                raise ValueError("No sustained backlog")
        if plan.database == "reject":
            if phase["queue"] != phase["submitted"] or median(values("Throughput", panel_ref="C")) != 0:
                raise ValueError("Expected complete write outage")
        else:
            calls = median(values("Products calls per assembly"))
            if abs(calls - (4.5 if plan.assembly == "B" else 1)) > 1:
                raise ValueError("Unexpected catalogue behaviour")
            if case in ("partial", "overlap"):
                expected_delay = plan.assembly == "B"
                for ms in (phase["p95_ms"], median(values("Delivery · p95")) * 1000):
                    if (ms > 160) != expected_delay:
                        raise ValueError("No matching change and recovery in delivery latency")
            if case == "steady" and (phase["p95_ms"] > 130 or max(queue) > 4):
                raise ValueError("Unstable control")
        if case != "partial":
            calls = 8 if plan.assembly == "B" else 1
            check_trace(packet["samples"][i], phase, plan.database, truth["run_id"], calls)
            code = "return [fetch([sku])[0] for sku in items]" if calls == 8 else "return fetch(items)"
            if not any(f["sha"] == phase["assembly_sha"] and f["path"] == "assembly.py"
                       and row["line"] == 8 and row["content"].strip() == code
                       for f in packet["code"]["files"] for row in f["lines"]):
                raise ValueError("Missing serving source")


def confirm(lab: Lab, episode: str) -> None:
    task = exam_question(lab, episode)
    folder = lab.path / "exam" / episode
    ready = folder / "ready.json"
    ready.unlink(missing_ok=True)
    truth = read(folder / "truth.json")
    write(folder / "truth.json", dict(truth, state="checking"))
    try:
        packet = observe(lab, episode, truth)
        write(folder / "control.json", packet)
        verify(packet, truth)
    except BaseException:
        write(folder / "truth.json", dict(truth, state="invalid"))
        raise
    write(folder / "truth.json", dict(truth, state="ready"))
    write(ready, task)
