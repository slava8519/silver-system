"""Run one HTTP service or the fixed-rate traffic client."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from orders import price_cart
from telemetry import Telemetry

PRICING_URL = os.getenv("PRICING_URL", "http://pricing:8080")
ORDERS_URL = os.getenv("ORDERS_URL", "http://orders:8080")
DELAY_MS = int(os.getenv("DELAY_MS", "20"))
RPS = int(os.getenv("RPS", "5"))
ITEMS = list(range(1, 9))


def post_cart(origin: str, route: str, items: list[int], request_id: str) -> tuple[int, dict[str, Any]]:
    url = urlsplit(origin)
    if url.scheme != "http" or not url.hostname or url.path not in ("", "/"):
        raise ValueError("Expected HTTP origin")
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
    try:
        conn.request("POST", route, json.dumps({"items": items}),
                     {"X-Request-ID": request_id, "Content-Type": "application/json"})
        response = conn.getresponse()
        data = json.loads(response.read(4096))
        if not isinstance(data, dict) or data.get("request_id") != request_id:
            raise ValueError("Missing or mismatched response ID")
        return response.status, data
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    telemetry: Telemetry

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def send_body(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:
        t = self.telemetry
        if self.path == "/ready":
            data = dict(service=t.service, instance=t.instance, commit_sha=t.sha, ready=True)
            self.send_body(200, json.dumps(data).encode())
        elif self.path == "/metrics":
            self.send_body(200, t.metrics(), "text/plain; version=0.0.4; charset=utf-8")
        else:
            self.send_error(404)

    def read_cart(self) -> list[int]:
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 2048:
            raise ValueError("Bad content length")
        payload = json.loads(self.rfile.read(length))
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list) or not 1 <= len(items) <= 8:
            raise ValueError("Expected 1 to 8 items")
        if any(type(sku) is not int or sku not in ITEMS for sku in items):
            raise ValueError("Invalid item ID")
        return items

    def do_POST(self) -> None:
        t = self.telemetry
        if (t.service, self.path) not in (("orders", "/orders"), ("pricing", "/prices")):
            self.send_error(404)
            return
        started = time.monotonic()
        request_id = self.headers.get("X-Request-ID") or uuid.uuid4().hex
        if not re.fullmatch("[a-zA-Z0-9._:-]{1,128}", request_id):
            self.send_error(400)
            return
        calls = 0

        def quote(group: list[int]) -> int:
            nonlocal calls
            calls += 1
            status, data = post_cart(PRICING_URL, "/prices", group, request_id)
            if status != 200 or type(data.get("total")) is not int:
                raise ValueError("Invalid quote")
            return data["total"]

        result: dict[str, Any] = {"request_id": request_id, **t.public_version}
        try:
            items = self.read_cart()
        except (ValueError, RecursionError):
            status, items, result["error"] = 400, [], "invalid_cart"
        else:
            status = 200
            try:
                if t.service == "pricing":
                    time.sleep(DELAY_MS / 1000)
                    result["total"] = sum(sku * 100 for sku in items)
                else:
                    result["total"] = price_cart(items, quote)
            except (OSError, ValueError, http.client.HTTPException):
                status, result["error"] = 502, "pricing_unavailable"
        result["pricing_calls"] = calls
        t.record(request_id, self.path, len(items), status, time.monotonic() - started, calls, result.get("error", ""))
        self.send_body(status, json.dumps(result).encode())


def send_order(t: Telemetry, items: list[int]) -> None:
    started = time.monotonic()
    request_id = uuid.uuid4().hex
    status, error = 0, ""
    try:
        status, response = post_cart(ORDERS_URL, "/orders", items, request_id)
        if status == 200 and response.get("total") != sum(items) * 100:
            status, error = 0, "wrong_total"
    except (TimeoutError, socket.timeout):
        error = "timeout"
    except (OSError, ValueError, http.client.HTTPException):
        error = "undelivered"
    t.record(request_id, "/orders", len(items), status, time.monotonic() - started, error=error)


def generate_load(t: Telemetry) -> None:
    slots = threading.BoundedSemaphore(32)
    with ThreadPoolExecutor(max_workers=32) as pool:
        due, i = time.monotonic(), 0
        while True:
            time.sleep(max(0, due - time.monotonic()))
            items = ITEMS if i % 2 else [1]
            if slots.acquire(blocking=False):
                pool.submit(send_order, t, items).add_done_callback(lambda _: slots.release())
            else:
                t.record(uuid.uuid4().hex, "/orders", len(items), 0, 0, error="overload")
            i += 1
            due += 1 / RPS


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("service", choices=("orders", "pricing", "load"))
    args = parser.parse_args()
    if not 1 <= RPS <= 100 or not 0 <= DELAY_MS <= 2000:
        parser.error("Expected RPS in 1..100 and DELAY_MS in 0..2000")
    Handler.telemetry = Telemetry(args.service)
    host, port = os.getenv("HOST", "0.0.0.0"), int(os.getenv("PORT", "8080"))
    with ThreadingHTTPServer((host, port), Handler) as server:
        if args.service == "load":
            threading.Thread(target=generate_load, args=(Handler.telemetry,), daemon=True).start()
        print(json.dumps({"port": server.server_port, "service": args.service}), flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
