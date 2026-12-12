"""One completed operation feeds Prometheus, Loki and OTLP/HTTP.

Exports are bounded and independent. A stalled trace backend must not delay
customer requests, stop Loki or hide lost events from the reviewer.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from http.client import HTTPException
import json
import os
from queue import Empty, Full, Queue
import socket
import sys
import threading
import time
from typing import Any
from urllib.request import build_opener, ProxyHandler, Request

BOUNDS = (.001, .0025, .005, .01, .015, .02, .025, .03, .04, .05, .06, .075, .09, .1,
          .125, .15, .175, .2, .225, .25, .275, .3, .35, .4, .5, .6, .75, 1, 1.5, 2, 3,
          4, 5, 7.5, 10, 15, 20, 25, 30, 45, 60, 90, 120, 180, 240, 300)
KINDS = {"server": 2, "client": 3, "producer": 4, "consumer": 5}
HTTP = build_opener(ProxyHandler({}))


def labels(**values: Any) -> str:
    return ",".join(f"{key}={json.dumps(str(value))}" for key, value in values.items())


class Histogram:
    def __init__(self) -> None:
        self.count = 0
        self.seconds = 0.0
        self.buckets = [0] * len(BOUNDS)

    def update(self, seconds: float) -> None:
        self.count += 1
        self.seconds += seconds
        for index, bound in enumerate(BOUNDS):
            if seconds <= bound:
                self.buckets[index] += 1

    def render(self, name: str, tags: str) -> list[str]:
        rows = [f'{name}_bucket{{{tags},le="{bound}"}} {value}'
                for bound, value in zip(BOUNDS, self.buckets)]
        return [*rows, f'{name}_bucket{{{tags},le="+Inf"}} {self.count}',
                f"{name}_sum{{{tags}}} {self.seconds:.9f}", f"{name}_count{{{tags}}} {self.count}"]


def attributes(values: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for key, value in values.items():
        if isinstance(value, bool):
            data = {"boolValue": value}
        elif isinstance(value, int):
            data = {"intValue": str(value)}
        elif isinstance(value, float):
            data = {"doubleValue": value}
        elif value is not None:
            data = {"stringValue": str(value)}
        else:
            continue
        result.append(dict(key=key, value=data))
    return result


def span(event: dict[str, Any], start: int, end: int) -> dict[str, Any]:
    """OTLP JSON uses hex IDs, numeric enum values and decimal strings for int64."""
    fields = {k: v for k, v in event.items()
              if k not in ("trace_id", "span_id", "parent_span_id", "kind", "timestamp", "operation")}
    result = dict(traceId=event["trace_id"], spanId=event["span_id"], name=event["operation"],
                  kind=KINDS[event["kind"]], startTimeUnixNano=str(start), endTimeUnixNano=str(end),
                  status={"code": 2 if event["status"] >= 400 else 1}, attributes=attributes(fields))
    if event["parent_span_id"]:
        result["parentSpanId"] = event["parent_span_id"]
    return result


class Exporter:
    """One bounded FIFO per destination, drained in short batches."""

    def __init__(self, base: str, target: str, resource: dict[str, str]) -> None:
        self.target = target
        self.url = base.rstrip("/") + ("/loki/api/v1/push" if target == "loki" else "/v1/traces")
        self.resource = resource
        self.queue: Queue[tuple[dict[str, Any], int, int]] = Queue(maxsize=1024)
        self.stopping = threading.Event()
        self.dropped = 0
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self.worker, daemon=True, name=target)
        self.thread.start()

    def lost(self, count: int, message: str) -> None:
        with self.lock:
            self.dropped += count
            if self.dropped == count or self.dropped // 100 > (self.dropped - count) // 100:
                print(f"{self.target}: {message}, dropped {self.dropped} events", file=sys.stderr, flush=True)

    def enqueue(self, row: dict[str, Any], start: int, end: int) -> None:
        try:
            self.queue.put_nowait((row, start, end))
        except Full:
            self.lost(1, "full queue")

    def payload(self, batch: list[tuple[dict[str, Any], int, int]]) -> dict[str, Any]:
        if self.target == "loki":
            stream = {k: self.resource[k] for k in ("service", "environment", "run_id")}
            values = [[str(end), json.dumps(row, separators=(",", ":"))] for row, _, end in batch]
            return {"streams": [dict(stream=stream, values=values)]}
        tags = {"service.name": self.resource["service"], "service.version": self.resource["commit_sha"],
                "service.instance.id": self.resource["instance"], "run_id": self.resource["run_id"],
                "deployment.environment.name": self.resource["environment"]}
        scope = {"scope": {"name": "shop.delivery"}, "spans": [span(*item) for item in batch]}
        return {"resourceSpans": [{"resource": {"attributes": attributes(tags)}, "scopeSpans": [scope]}]}

    def worker(self) -> None:
        while not self.stopping.is_set() or not self.queue.empty():
            try:
                first = self.queue.get(timeout=0.1)
            except Empty:
                continue
            batch = [first]
            self.stopping.wait(0.08)
            for _ in range(63):
                try:
                    batch.append(self.queue.get_nowait())
                except Empty:
                    break
            try:
                request = Request(self.url, data=json.dumps(self.payload(batch)).encode(),
                                  headers={"Content-Type": "application/json"})
                with HTTP.open(request, timeout=2) as response:
                    body = response.read(65536)
                if self.target != "loki" and body:
                    errors = int(json.loads(body).get("partialSuccess", {}).get("rejectedSpans", 0))
                    if errors:
                        self.lost(errors, "partial OTLP response")
            except (OSError, HTTPException, ValueError, TypeError, KeyError) as exc:
                self.lost(len(batch), type(exc).__name__)


class Telemetry:
    def __init__(self, service: str) -> None:
        self.labels = dict(environment="shop-lab", service=service, run_id=os.getenv("RUN_ID", "local"))
        self.resource = dict(self.labels, instance=socket.gethostname(), commit_sha=os.getenv("SERVICE_SHA", ""))
        self.exporters = [Exporter(os.environ[key], target, self.resource)
                          for key, target in (("LOKI_URL", "loki"), ("TRACE_URL", "tempo")) if os.getenv(key)]
        self.lock = threading.Lock()
        self.operations: Counter[tuple[str, int]] = Counter()
        self.product_calls: Counter[str] = Counter()
        self.unique = 0
        self.histograms: dict[tuple[str, str], Histogram] = defaultdict(Histogram)
        self.depth: int | None = None

    def record(self, trace_id: str, span_id: str, parent_id: str, name: str, start_ns: int,
               status: int, order_id: str, shop_id: int, item_count: int, **extra: Any) -> None:
        with self.lock:
            end = max(start_ns, time.time_ns())
            seconds = (end - start_ns) / 1e9
            event = dict(self.resource, trace_id=trace_id, span_id=span_id, parent_span_id=parent_id,
                         operation=name, kind=extra.pop("kind", "server"), order_id=order_id, shop_id=shop_id,
                         item_count=item_count, duration_ms=round(seconds * 1000, 3), status=status,
                         timestamp=datetime.fromtimestamp(end / 1e9, timezone.utc).isoformat().replace("+00:00", "Z"),
                         **extra)
            self.operations[name, status] += 1
            if name == "POST /deliver" and extra.get("replay") is False:
                self.unique += 1
            self.histograms["duration", name].update(seconds)
            for field, family in (("latency_ms", "completion"), ("queue_ms", "queue_wait")):
                if extra.get(field) is not None:
                    self.histograms[family, name].update(extra[field] / 1000)
            if extra.get("product_calls") is not None:
                self.product_calls[name] += extra["product_calls"]
            for exporter in self.exporters:
                exporter.enqueue(event, start_ns, end)

    def gauge(self, name: str, value: int) -> None:
        if name != "queue_depth":
            raise ValueError("Unexpected gauge name")
        with self.lock:
            self.depth = value

    def metrics(self) -> bytes:
        rows = ["# TYPE delivery_operations_total counter"]
        with self.lock:
            for (name, status), count in sorted(self.operations.items()):
                tags = labels(**self.labels, operation=name, status=status)
                rows.append(f"delivery_operations_total{{{tags}}} {count}")
            rows.append("# TYPE delivery_product_calls_total counter")
            for name, calls in sorted(self.product_calls.items()):
                tags = labels(**self.labels, operation=name)
                rows.append(f"delivery_product_calls_total{{{tags}}} {calls}")
            if self.labels["service"] == "courier":
                rows.append("# TYPE delivery_unique_total counter")
                rows.append(f"delivery_unique_total{{{labels(**self.labels)}}} {self.unique}")
            previous = ""
            for (family, name), histogram in sorted(self.histograms.items()):
                metric = f"delivery_{family}_seconds"
                if family != previous:
                    rows.append(f"# TYPE {metric} histogram")
                    previous = family
                rows.extend(histogram.render(metric, labels(**self.labels, operation=name)))
            if self.depth is not None:
                rows.append("# TYPE delivery_queue_depth gauge")
                rows.append(f"delivery_queue_depth{{{labels(**self.labels)}}} {self.depth}")
            rows.append("# TYPE delivery_export_errors_total counter")
            for exporter in self.exporters:
                tags = labels(**self.labels, target=exporter.target)
                rows.append(f"delivery_export_errors_total{{{tags}}} {exporter.dropped}")
        return ("\n".join(rows) + "\n").encode()

    def close(self) -> None:
        for exporter in self.exporters:
            exporter.stopping.set()
        for exporter in self.exporters:
            exporter.thread.join(timeout=3)
