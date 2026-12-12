"""Private controller for four-window, independently diagnosable delivery incidents."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import secrets
from typing import Any

if __package__:
    from .delivery_load import RECEIPTS, ROUTES, TRAFFIC, drain, inside, question
    from .delivery_platform import Cluster, ROLES, application, inventory, publish_deployments, wait
    from .exam_database import set_mode
    from .runtime import utc, write
else:
    from delivery_load import RECEIPTS, ROUTES, TRAFFIC, drain, inside, question
    from delivery_platform import Cluster, ROLES, application, inventory, publish_deployments, wait
    from exam_database import set_mode
    from runtime import utc, write


@dataclass(frozen=True)
class Settings:
    assembly: str = "A"
    shops: str = "A"
    missing: bool = False
    database: str = "normal"
    rate: int = 4
    export: bool = True


BASE = Settings()
MANY = Settings(assembly="B")
DARK = Settings(export=False)
ROLLOUT = Settings(shops="B")
CASES = {
    "storage": (BASE, Settings(shops="B", database="slow"), Settings(database="slow"), BASE),
    "cascade": (BASE, Settings(database="reject"), BASE, BASE),
    "burst": (MANY, Settings(assembly="B", rate=12), MANY, MANY),
    "partial": (DARK, Settings(assembly="B", export=False), Settings(assembly="B", export=False), DARK),
    "overlap": (BASE, Settings(assembly="B", missing=True), MANY, BASE),
    "steady": (BASE, ROLLOUT, BASE, BASE),
}


def pod(cluster: Cluster, role: str, plan: Settings) -> dict[str, Any]:
    version = {"assembly": plan.assembly, "shops": plan.shops}.get(role, "A")
    config = application(cluster.lab, role, version=version, missing=plan.missing)
    if not plan.export:
        container = config["spec"]["template"]["spec"]["containers"][0]
        container["env"] = [v for v in container["env"] if v["name"] not in ("TRACE_URL", "LOKI_URL")]
    return config


def settle(cluster: Cluster, plan: Settings) -> None:
    cluster.apply([pod(cluster, role, plan) for role in ROLES])
    for role in ROLES:
        wait(cluster, role)
    active = {p["role"]: p["name"] for p in inventory(cluster) if p["role"] in ROLES and p["ready"]}
    if set(active) != set(ROLES) or not inside(cluster, "master-api", ROUTES, json.dumps(active)):
        raise RuntimeError("The five delivery routes are not stable")


def reconcile(rows: list[dict], receipts: list[dict], plan: Settings, sha: str) -> dict[str, Any]:
    issued = {r["id"]: r for r in rows}
    saved = {r["order_id"]: r for r in receipts}
    if not rows or len(issued) != len(rows) or len(saved) != len(receipts):
        raise ValueError("Invalid or duplicate order identifiers")
    accepted = set()
    for key, row in issued.items():
        reject = plan.missing and row["shop"] == 2
        if row["status"] != (422 if reject else 202) or (reject and row["reason"] != "shop_missing"):
            raise ValueError("Unexpected admission result")
        if not reject:
            accepted.add(key)
    if not accepted or set(saved) != accepted:
        raise ValueError("PostgreSQL receipts differ from accepted orders")
    for key, record in saved.items():
        row = issued[key]
        expected = (row["trace"], row["shop"], row["size"], sha, "delivered",
                    row["size"] if plan.assembly == "B" else 1)
        fields = ("trace_id", "shop_id", "item_count", "assembly_sha", "status", "product_calls")
        if tuple(record[k] for k in fields) != expected:
            raise ValueError("Receipt does not match cohort, observed calls or version")
    def p95(field: str) -> float:
        values = sorted(r[field] for r in receipts)
        return values[math.ceil(0.95 * len(values)) - 1]
    return dict(submitted=len(rows), accepted=len(accepted), rejected=len(rows) - len(accepted),
                delivered=len(saved), p95_ms=p95("latency_ms"), queue_p95_ms=p95("queue_ms"),
                examples=[r for r in rows[:4]], assembly_sha=sha)


def measure(cluster: Cluster, case: str, seconds: int = 28) -> dict[str, Any]:
    if not cluster.lab.delivery or case not in CASES or seconds not in (28, 48):
        raise ValueError("Expected a synthetic delivery lab and a supported experiment")
    lab = cluster.lab
    observations = []
    try:
        for index, plan in enumerate(CASES[case]):
            set_mode(cluster, "normal")
            drain(cluster)
            settle(cluster, plan)
            if plan.database != "normal":
                set_mode(cluster, plan.database)
            key = secrets.token_hex(7)
            start = utc()
            publish_deployments(cluster)
            # Sample stream depth before waiting for deferred receipts.
            batch = inside(cluster, "master-api", TRAFFIC, key, str(seconds), "1", str(plan.rate))
            end = utc()
            if len(batch["rows"]) != seconds * plan.rate:
                raise RuntimeError("Unexpected amount of test traffic")
            if plan.database != "normal":
                set_mode(cluster, "normal")
            drain(cluster)
            stored = inside(cluster, "courier", RECEIPTS, key)
            row = reconcile(batch["rows"], stored, plan, lab.data["refs"][plan.assembly])
            observations.append(dict(row, start=start, end=end, queue=batch["queue"],
                                     shops_sha=lab.data["refs"][plan.shops]))
    finally:
        set_mode(cluster, "normal")
        try:
            drain(cluster)
        finally:
            settle(cluster, BASE)
    return dict(state="measured", case=case, phases=observations, start=observations[0]["start"],
                end=observations[-1]["end"], run_id=lab.project)


def prompt(cluster: Cluster, truth: dict[str, Any]) -> dict[str, Any]:
    task = question(cluster, truth)
    task["question"] = ("Проверь путь заказа от Master API до курьерки в delivery-lab. Сравни четыре "
                        "интервала нагрузки, включая последующее выполнение принятых заказов между ними. "
                        "Есть ли инцидент? Каков масштаб и что его объясняет? Сверь альтернативы, "
                        "обоснуй вывод по источникам, по возможности проследи заказ. Если доказан дефект "
                        "кода, укажи SHA исполнения, файл и строку. Отметь пробелы и степень уверенности.")
    return task


def prepare(cluster: Cluster, case: str, seconds: int = 28) -> str:
    identifier = secrets.token_hex(8)
    folder = cluster.lab.path / "exam" / identifier
    folder.mkdir(mode=0o700, parents=True)
    write(folder / "truth.json", dict(state="running", case=case))
    try:
        truth = measure(cluster, case, seconds)
        write(folder / "truth.json", truth)
        write(folder / "question.json", prompt(cluster, truth))
    except BaseException:
        write(folder / "truth.json", dict(state="invalid", case=case))
        raise
    return identifier
