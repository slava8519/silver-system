"""Local wire-level checks for the delivery lab. No Docker or installed agents."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Iterator
import unittest
from unittest.mock import patch

from lab.analyst.delivery_app.telemetry import Telemetry

TRACE = "ab" * 16
SPAN = "12" * 8
PARENT = "cd" * 8
SHA = "ef" * 20


@contextmanager
def receiver(response: bytes = b"{}") -> Iterator[tuple[str, dict[str, list[Any]]]]:
    received: dict[str, list[Any]] = defaultdict(list)

    class Collector(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.headers.get("Content-Type") != "application/json":
                self.send_error(415)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received[self.path].append(body)
            reply = response if self.path == "/v1/traces" else b""
            self.send_response(200 if reply else 204)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Collector) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", received
        finally:
            server.shutdown()
            worker.join(timeout=2)


class DeliveryTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        env = patch.dict(os.environ, dict(SERVICE_SHA=SHA, RUN_ID="test", LOKI_URL="", TRACE_URL=""))
        env.start()
        self.addCleanup(env.stop)

    def test_consumed_order_links_otlp_and_loki_without_id_labels(self) -> None:
        with receiver() as (base, received):
            with patch.dict(os.environ, dict(LOKI_URL=base, TRACE_URL=base)):
                telemetry = Telemetry("assembly")
                start = time.time_ns()
                telemetry.record(TRACE, SPAN, PARENT, "orders consume", start, 200, "phase1-12", 1, 8,
                                 product_calls=8, queue_ms=32.4, kind="consumer")
                telemetry.close()
        stream = received["/loki/api/v1/push"][0]["streams"][0]
        self.assertEqual(stream["stream"], dict(environment="shop-lab", service="assembly", run_id="test"))
        timestamp, line = stream["values"][0]
        event = json.loads(line)
        self.assertEqual(event["parent_span_id"], PARENT)
        self.assertEqual((event["order_id"], event["product_calls"]), ("phase1-12", 8))
        self.assertEqual(event["commit_sha"], SHA)
        resource = received["/v1/traces"][0]["resourceSpans"][0]
        attrs = {entry["key"]: entry["value"] for entry in resource["resource"]["attributes"]}
        self.assertEqual(attrs["service.name"], {"stringValue": "assembly"})
        self.assertEqual(attrs["service.version"], {"stringValue": SHA})
        span = resource["scopeSpans"][0]["spans"][0]
        self.assertEqual((span["traceId"], span["spanId"]), (event["trace_id"], event["span_id"]))
        self.assertEqual((span["kind"], span["parentSpanId"]), (5, PARENT))
        self.assertEqual((span["startTimeUnixNano"], span["endTimeUnixNano"]), (str(start), timestamp))
        self.assertIn({"key": "product_calls", "value": {"intValue": "8"}}, span["attributes"])
        self.assertIn({"key": "queue_ms", "value": {"doubleValue": 32.4}}, span["attributes"])

    def test_root_span_error_and_partial_trace_export_are_visible(self) -> None:
        with receiver(b'{"partialSuccess":{"rejectedSpans":"1"}}') as (base, received):
            with patch.dict(os.environ, dict(LOKI_URL=base, TRACE_URL=base)), redirect_stderr(io.StringIO()) as errors:
                telemetry = Telemetry("master-api")
                telemetry.record(TRACE, SPAN, "", "POST /orders", time.time_ns(), 422, "test-2", 2, 1)
                telemetry.close()
        span = received["/v1/traces"][0]["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        self.assertNotIn("parentSpanId", span)
        self.assertEqual(span["status"]["code"], 2)
        self.assertEqual(span["kind"], 2)
        self.assertIn("dropped 1", errors.getvalue())
        metrics = telemetry.metrics().decode()
        self.assertIn('status="422"} 1', metrics)
        self.assertIn('target="tempo"} 1', metrics)
        self.assertIn('target="loki"} 0', metrics)
        self.assertEqual(len(received["/loki/api/v1/push"]), 1)

    def test_metrics_concurrent_requests_bounded_series_seconds_and_exact_counts(self) -> None:
        telemetry = Telemetry("courier")

        def submit(index: int) -> None:
            telemetry.record(TRACE, SPAN, PARENT, "POST /deliver", time.time_ns(), 200,
                             f"order-{index}", 1, 8, product_calls=8, latency_ms=180, queue_ms=10)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(submit, range(100)))
        telemetry.gauge("queue_depth", 7)
        telemetry.gauge("queue_depth", 0)
        lines = telemetry.metrics().decode().splitlines()
        for value in (SHA, TRACE, SPAN, PARENT, "order-", "order_id", "shop_id", "trace_id"):
            self.assertNotIn(value, "\n".join(lines))
        tags = 'environment="shop-lab",service="courier",run_id="test"'
        self.assertEqual([row for row in lines if row.startswith("delivery_queue_depth")],
                         [f"delivery_queue_depth{{{tags}}} 0"])
        tags += ',operation="POST /deliver"'
        self.assertIn(f'delivery_operations_total{{{tags},status="200"}} 100', lines)
        self.assertIn(f'delivery_product_calls_total{{{tags}}} 800', lines)
        self.assertIn(f'delivery_completion_seconds_bucket{{{tags},le="0.175"}} 0', lines)
        self.assertIn(f'delivery_completion_seconds_bucket{{{tags},le="0.2"}} 100', lines)
        self.assertIn(f'delivery_completion_seconds_bucket{{{tags},le="+Inf"}} 100', lines)
        self.assertIn(f'delivery_completion_seconds_sum{{{tags}}} 18.000000000', lines)
        self.assertIn(f'delivery_queue_wait_seconds_sum{{{tags}}} 1.000000000', lines)
        self.assertIn(f'delivery_duration_seconds_count{{{tags}}} 100', lines)

    def test_dashboard_links_to_live_sources_including_independent_depth(self) -> None:
        path = Path(__file__).resolve().parents[1] / "telemetry/delivery.json"
        dashboard = json.loads(path.read_text())
        self.assertEqual(dashboard["uid"], "delivery-flow")
        panels = {p["title"]: p for p in dashboard["panels"]}
        self.assertEqual(len(panels), len({p["id"] for p in dashboard["panels"]}))
        for panel in panels.values():
            self.assertEqual(panel["datasource"]["uid"], "shop-prom")
            for target in panel["targets"]:
                self.assertEqual(target["datasource"]["uid"], "shop-prom")
                self.assertTrue(target["range"])
                if "rate(" in target["expr"]:
                    self.assertIn("[15s]", target["expr"])
        self.assertIn('service="master-api"', panels["Queue depth"]["targets"][0]["expr"])
        self.assertIn("up{", panels["Scrape health"]["targets"][0]["expr"])
        self.assertIn("delivery_queue_wait_seconds_bucket", panels["Queue wait · p95"]["targets"][0]["expr"])
