"""Send bounded cohorts through the private Services and check their final receipts."""
from __future__ import annotations

import json
import math
import secrets
from typing import Any

if __package__:
    from .delivery_platform import Cluster, NS, ROLES, change, inventory, publish_deployments
    from .runtime import utc
else:
    from delivery_platform import Cluster, NS, ROLES, change, inventory, publish_deployments
    from runtime import utc

CASES = ("catalog", "mismatch", "backlog")
ROUTES = """
from urllib.request import urlopen
import json,sys,time
targets=json.loads(sys.argv[1])
deadline=time.monotonic()+35
matches=0
while time.monotonic()<deadline and matches<3:
    try:
        for role,instance in targets.items():
            with urlopen(f"http://{role}:8080/ready",timeout=1) as response:
                status=json.load(response)
            if not status.get("ready") or status.get("service")!=role or status.get("instance")!=instance:
                raise ValueError("Stale endpoint")
        matches+=1
    except (OSError,ValueError):
        matches=0
    time.sleep(0.35)
print(json.dumps(matches==3))
"""
# Send orders from a separate Python process inside the existing cluster.
# Kubernetes DNS and Services handle all application traffic.
TRAFFIC = """
from delivery import Orders
from http.client import HTTPConnection
import json,sys,time
key,seconds,blocked=sys.argv[1:4]
rps=int(sys.argv[4]) if len(sys.argv)>4 else 4
if not 1<=rps<=12: raise ValueError("Unexpected local rate")
out=[]
q=Orders()
if q.depth(): raise RuntimeError("Expected drained queue before measurement")
begin=time.monotonic()
for i in range(int(seconds)*rps):
    # Independent variation of cart size and shop.
    request=dict(order_id=f"{key}-{i:04}",shop_id=1+i%2,items=[1] if i%4<2 else list(range(1,9)))
    conn=HTTPConnection("master-api",8080,timeout=4)
    conn.request("POST","/orders",json.dumps(request),{"Content-Type":"application/json"})
    response=conn.getresponse()
    body=json.loads(response.read())
    conn.close()
    if body.get("order_id")!=request["order_id"] or not body.get("trace_id"):
        raise ValueError("Invalid acceptance receipt")
    out.append(dict(id=request["order_id"],trace=body["trace_id"],status=response.status,
                    size=len(request["items"]),shop=request["shop_id"],reason=body.get("reason")))
    time.sleep(max(0,begin+(i+1)/rps-time.monotonic()))
end=time.monotonic()+45
while blocked=="0" and q.depth() and time.monotonic()<end:
    time.sleep(0.1)
print(json.dumps(dict(rows=out,queue=q.depth())))
"""
RECEIPTS = """
from delivery import Deliveries
import json,sys
with Deliveries().connect() as conn:
    rows=conn.execute("SELECT payload FROM deliveries WHERE order_id LIKE %s ORDER BY order_id",
                      (sys.argv[1]+"-%",)).fetchall()
    print(json.dumps([row[0] for row in rows]))
"""
DRAIN = """
from delivery import Orders
import time
q=Orders()
end=time.monotonic()+70
while q.depth() and time.monotonic()<end:
    time.sleep(0.25)
print(q.depth())
"""


def inside(cluster: Cluster, role: str, script: str, *args: str) -> Any:
    result = cluster.kube("-n", NS, "exec", "deployment/" + role, "--", "python", "-c", script, *args)
    return json.loads(result)


def drain(cluster: Cluster) -> None:
    if inside(cluster, "master-api", DRAIN) != 0:
        raise RuntimeError("The fulfilment queue did not drain")


def summarize(case: str, index: int, batch: dict[str, Any], receipts: list[dict[str, Any]],
              sha: str) -> dict[str, Any]:
    issued = {r["id"]: r for r in batch["rows"]}
    actual = {r["order_id"]: r for r in receipts}
    if not issued or len(issued) != len(batch["rows"]) or len(actual) != len(receipts):
        raise ValueError("Missing or repeated order IDs")
    expected = set()
    for key, row in issued.items():
        reject = case == "mismatch" and index == 1 and row["shop"] == 2
        if row["status"] != (422 if reject else 202) or (reject and row["reason"] != "shop_missing"):
            raise ValueError("Unexpected order admission")
        if not reject:
            expected.add(key)
    blocked = case == "backlog" and index == 1
    if batch["queue"] != (len(expected) if blocked else 0) or set(actual) != expected:
        raise ValueError("Admission, stream depth and PostgreSQL deliveries disagree")
    durations, calls = [], []
    for key, result in actual.items():
        row = issued[key]
        fields = ("trace_id", "shop_id", "item_count", "assembly_sha", "status")
        if tuple(result[k] for k in fields) != (row["trace"], row["shop"], row["size"], sha, "delivered"):
            raise ValueError("Delivery is not attributable to the submitted order and running build")
        if result["product_calls"] != (row["size"] if case == "catalog" and index == 1 else 1):
            raise ValueError("Unexpected catalogue request count")
        if row["size"] == 8:
            calls.append(result["product_calls"])
        durations.append(result["latency_ms"])
    if not calls:
        raise ValueError("No large orders completed")
    return dict(submitted=len(issued), accepted=len(expected), rejected=len(issued)-len(expected),
                delivered=0 if blocked else len(actual), queue=batch["queue"],
                p95_ms=sorted(durations)[math.ceil(len(durations)*.95)-1], product_calls=sum(calls)/len(calls))


def measure(cluster: Cluster, case: str, quick: bool) -> dict[str, Any]:
    lab = cluster.lab
    seconds = 28 if quick else 90
    phases, batches = [], []
    run = secrets.token_hex(6)
    drain(cluster)
    try:
        for i in range(3):
            if i:
                change(cluster, case, i == 1)
                if i == 2:
                    drain(cluster)
            pods = inventory(cluster)
            expected = set(ROLES) | {"postgres", "redis"}
            if case == "backlog" and i == 1:
                expected.remove("assembly")
            if {p["role"] for p in pods if p["ready"]} != expected:
                raise RuntimeError("Unexpected active deployments")
            key = f"{run}-{i}"
            targets = {p["role"]: p["name"] for p in pods if p["role"] in ROLES}
            if not inside(cluster, "master-api", ROUTES, json.dumps(targets)):
                raise RuntimeError("Services are not routing to the expected Pods")
            blocked = case == "backlog" and i == 1
            start = utc()
            publish_deployments(cluster)
            batch = inside(cluster, "master-api", TRAFFIC, key, str(seconds), str(int(blocked)))
            if not blocked and batch["queue"]:
                raise RuntimeError("Cannot switch revisions with unacknowledged orders")
            phases.append(dict(start=start, end=utc(), pods=pods))
            batches.append(batch)
    finally:
        if len(phases) < 3:
            change(cluster, case, False)
    drain(cluster)
    for i, phase in enumerate(phases):
        sha = lab.data["refs"]["B" if case == "catalog" and i == 1 else "A"]
        receipts = inside(cluster, "courier", RECEIPTS, f"{run}-{i}")
        phase.update(summarize(case, i, batches[i], receipts, sha))
        phase["assembly_sha"] = sha
        if case == "backlog" and i == 1:
            phases[2]["recovered"] = len(receipts)
    if case in ("catalog", "backlog") and phases[1]["p95_ms"] < 2 * max(phases[i]["p95_ms"] for i in (0, 2)):
        raise ValueError("Slowdown not reproduced")
    return dict(case=case, state="measured", quick=quick, phases=phases, start=phases[0]["start"], end=phases[2]["end"])


def question(cluster: Cluster, truth: dict[str, Any]) -> dict[str, Any]:
    start, end = truth["start"], truth["end"]
    from datetime import datetime
    def millis(value: str) -> int:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    dashboard = cluster.lab.url("grafana") + f"/d/delivery-flow/delivery?orgId=1&from={millis(start)}&to={millis(end)}"
    return dict(profile="delivery", run_id=cluster.lab.project, start=start, end=end, dashboard=dashboard,
                deployment_log="kube-state",
                windows=[dict(start=row["start"], end=row["end"]) for row in truth["phases"]],
                question="Проверь путь заказа от Master API до курьерки. Сравни три интервала нагрузки, "
                         "приём, выдачу, очередь и задержку. Проследи конкретный заказ через логи и трассировку. "
                         "Отличи отказ от запоздалой выдачи, проверь альтернативы. Если причина в коде, "
                         "укажи обслуживший запрос SHA, файл и строку. Отметь ограничения источников.")
