"""One executable, five independently deployed roles in the delivery lab."""
from __future__ import annotations

import argparse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import signal
import socket
import threading
import time
from typing import Any

if __package__:
    from .assembly import picking_list
    from .delivery import Deliveries, Orders, elapsed
else:
    from assembly import picking_list
    from delivery import Deliveries, Orders, elapsed

ROUTES = {"master-api": "/orders", "shops": "/shops", "products": "/products", "courier": "/deliver"}
ID = r"[A-Za-z0-9._-]{1,96}"


def parse(payload: Any, role: str) -> dict:
    if not isinstance(payload, dict) or not re.fullmatch(ID, str(payload.get("order_id", ""))):
        raise ValueError("Invalid order")
    items, shop = payload.get("items"), payload.get("shop_id")
    if (not isinstance(payload["order_id"], str) or type(shop) is not int or shop not in (1, 2)
            or not isinstance(items, list) or not 1 <= len(items) <= 8
            or any(type(i) is not int or not 1 <= i <= 999999 for i in items)):
        raise ValueError("Invalid cart")
    if role == "master-api":
        return dict(order_id=payload["order_id"], shop_id=shop, items=items,
                    trace_id=secrets.token_hex(16), parent_id="", start_ns=time.time_ns())
    if (not re.fullmatch("[a-f0-9]{32}", payload.get("trace_id", ""))
            or not re.fullmatch("[a-f0-9]{16}", payload.get("parent_id", ""))):
        raise ValueError("Invalid trace")
    if role == "courier" and (not re.fullmatch("[a-f0-9]{40}", payload.get("assembly_sha", ""))
                              or type(payload.get("product_calls")) is not int
                              or payload["product_calls"] not in (1, len(items))
                              or type(payload.get("start_ns")) is not int
                              or type(payload.get("queue_ms")) not in (int, float)):
        raise ValueError("Missing handoff")
    return payload


class Operation:
    def __init__(self, telemetry: Any, name: str, order: dict, kind: str = "server") -> None:
        self.telemetry, self.name, self.order = telemetry, name, order
        self.span_id = secrets.token_hex(8)
        self.started = time.time_ns()
        self.status = 200
        self.fields: dict[str, Any] = dict(kind=kind)

    def child(self, **fields: Any) -> dict:
        return {**self.order, **fields, "parent_id": self.span_id}

    def __enter__(self) -> Operation:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None:
            self.status = 503
            self.fields["reason"] = exc_type.__name__
        order = self.order
        self.telemetry.record(order["trace_id"], self.span_id, order["parent_id"], self.name, self.started,
                              self.status, order["order_id"], order["shop_id"], len(order["items"]), **self.fields)


def call(role: str, order: dict) -> dict:
    conn = http.client.HTTPConnection(role, 8080, timeout=2)
    try:
        conn.request("POST", ROUTES[role], json.dumps(order), {"Content-Type": "application/json"})
        response = conn.getresponse()
        data = json.loads(response.read(16384))
        if (response.status != 200 or data.get("order_id") != order["order_id"]
                or data.get("trace_id") != order["trace_id"]):
            raise ValueError("Downstream request failed")
        return data
    finally:
        conn.close()


class Service:
    def __init__(self, role: str, telemetry: Any) -> None:
        self.role, self.telemetry = role, telemetry
        self.sha = os.environ["SERVICE_SHA"]
        self.missing = int(os.getenv("SHOP_MISSING", "0"))
        self.instance = socket.gethostname()
        self.stop = threading.Event()
        self.orders = Orders() if role in ("assembly", "master-api") else None
        self.db = Deliveries() if role == "courier" else None
        self.worker: threading.Thread | None = None

    def start(self) -> None:
        if self.db:
            self.db.initialize()
        if self.role == "assembly":
            assert self.orders
            self.orders.join()
            self.worker = threading.Thread(target=self.consume, daemon=True)
            self.worker.start()

    def ready(self) -> bool:
        if self.orders:
            self.orders.depth()
        if self.db:
            self.db.ping()
        return not self.stop.is_set() and (self.worker is None or self.worker.is_alive())

    def master(self, op: Operation) -> dict:
        assert self.orders
        order = op.order
        receipt = self.orders.receipt(order["order_id"])
        if receipt is None:
            if not call("shops", op.child())["available"]:
                op.status = 422
                op.fields["reason"] = "shop_missing"
                return dict(reason="shop_missing")
            products = call("products", op.child())["products"]
            if [p["sku"] for p in products] != order["items"]:
                raise ValueError("Unexpected product list")
            op.fields["product_calls"] = 1
            with Operation(self.telemetry, "orders publish", op.child(), "producer") as publish:
                receipt = self.orders.publish(publish.child(queued_ns=time.time_ns()))
        if (receipt["shop_id"], receipt["items"]) != (order["shop_id"], order["items"]):
            op.status = 409
            op.fields["reason"] = "order_conflict"
            return dict(reason="order_conflict")
        op.status = 202
        if receipt["trace_id"] != order["trace_id"]:
            op.fields["original_trace_id"] = receipt["trace_id"]
        return dict(status="queued", trace_id=receipt["trace_id"])

    def handle(self, order: dict) -> tuple[int, dict]:
        with Operation(self.telemetry, "POST " + ROUTES[self.role], order) as op:
            if self.role == "shops":
                available = order["shop_id"] != self.missing
                if not available:
                    op.fields["reason"] = "shop_missing"
                result = dict(available=available)
            elif self.role == "products":
                time.sleep(0.025)
                result = dict(products=[dict(sku=i, bin=f"shelf-{i % 7}") for i in order["items"]])
            elif self.role == "master-api":
                result = self.master(op)
            else:
                assert self.db
                with Operation(self.telemetry, "INSERT deliveries", op.child(), "client"):
                    result, replay = self.db.commit(order)
                op.fields.update(replay=replay, assembly_sha=result["assembly_sha"])
                if not replay:
                    op.fields["latency_ms"] = result["latency_ms"]
            return op.status, {"order_id": order["order_id"], "trace_id": order["trace_id"], **result}

    def assemble(self, order: dict) -> None:
        with Operation(self.telemetry, "orders consume", order, "consumer") as op:
            op.fields.update(queue_ms=elapsed(order["queued_ns"]), product_calls=0)

            def fetch(items: list[int]) -> list[dict]:
                op.fields["product_calls"] += 1
                return call("products", op.child(items=items))["products"]

            picked = picking_list(order["items"], fetch)
            if [row["sku"] for row in picked] != order["items"]:
                raise ValueError("Picking list mismatch")
            receipt = call("courier", op.child(assembly_sha=self.sha, queue_ms=op.fields["queue_ms"],
                                               product_calls=op.fields["product_calls"]))
            if receipt["status"] != "delivered":
                raise ValueError("Missing receipt")

    def consume(self) -> None:
        assert self.orders
        while not self.stop.is_set():
            try:
                for entry in self.orders.deliveries():
                    if entry:
                        key, order = entry
                        self.assemble(order)
                        self.orders.complete(key)
                    if self.stop.is_set():
                        return
            except Exception as exc:
                # The entry remains pending. Retry after the consumer lease expires.
                print(json.dumps({"consumer_error": type(exc).__name__}), flush=True)
                self.stop.wait(0.5)


class Handler(BaseHTTPRequestHandler):
    app: Service

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def send(self, code: int, value: Any) -> None:
        text = isinstance(value, bytes)
        body = value if text else json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; version=0.0.4" if text else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:
        app = self.app
        try:
            if self.path == "/ready":
                ready = app.ready()
                self.send(200 if ready else 503, dict(ready=ready, commit_sha=app.sha, service=app.role,
                                                     instance=app.instance, run_id=os.getenv("RUN_ID")))
            elif self.path == "/metrics":
                if app.orders:
                    app.telemetry.gauge("queue_depth", app.orders.depth())
                self.send(200, app.telemetry.metrics())
            elif app.db and re.fullmatch("/orders/" + ID, self.path):
                receipt = app.db.fetch(self.path.split("/")[-1])
                self.send(200 if receipt else 404, receipt or dict(status="pending"))
            else:
                self.send(404, {})
        except Exception as exc:
            self.send(503, dict(ready=False, reason=type(exc).__name__))

    def do_POST(self) -> None:
        role = self.app.role
        if self.path != ROUTES.get(role):
            self.send(404, {})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid body length")
            order = parse(json.loads(self.rfile.read(length)), role)
        except (ValueError, TypeError, RecursionError):
            self.send(400, dict(reason="invalid_order"))
            return
        try:
            self.send(*self.app.handle(order))
        except Exception as exc:
            self.send(503, dict(order_id=order["order_id"], trace_id=order["trace_id"], reason=type(exc).__name__))


def main() -> None:
    from telemetry import Telemetry

    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=[*ROUTES, "assembly"])
    role = parser.parse_args().role
    app = Service(role, Telemetry(role))
    Handler.app = app
    signal.signal(signal.SIGTERM, lambda *_: app.stop.set())
    while not app.stop.is_set():
        try:
            app.start()
            break
        except Exception as exc:
            print(json.dumps({"startup_error": type(exc).__name__}), flush=True)
            app.stop.wait(1)
    with ThreadingHTTPServer(("0.0.0.0", 8080), Handler) as server:
        server.timeout = 0.3
        while not app.stop.is_set():
            server.handle_request()
    if app.worker:
        app.worker.join(timeout=10)
    app.telemetry.close()


if __name__ == "__main__":
    main()
