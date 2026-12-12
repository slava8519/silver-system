"""Loopback HTTP integration tests for exact checkout versions. No Docker required."""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from lab.analyst.project import create_project


def request(port: int, endpoint: str, items: list[int] | None = None, rid: str = "probe") -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        if items is None:
            conn.request("GET", endpoint)
        else:
            conn.request("POST", endpoint, json.dumps({"items": items}), {"X-Request-ID": rid})
        response = conn.getresponse()
        return response.status, response.read().decode()
    finally:
        conn.close()


class AppTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        repo = self.root / "shop"
        self.revisions = create_project(repo)
        env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CONFIG_NOSYSTEM": "1"}
        for tag in ("A", "N", "B"):
            target = self.root / tag
            subprocess.run(["git", "clone", "--template=", "--local", str(repo), str(target)],
                           check=True, capture_output=True, timeout=15, env=env)
            subprocess.run(["git", "checkout", "--detach", self.revisions[tag]],
                           cwd=target, check=True, capture_output=True, timeout=15, env=env)

    @contextmanager
    def server(self, service: str, tag: str = "A", **settings: str) -> Iterator[int]:
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "LOG_DIR": str(self.root),
            "PORT": "0", "HOST": "127.0.0.1", "COMMIT_SHA": self.revisions[tag],
            "DELAY_MS": "1", **settings,
        }
        with subprocess.Popen([sys.executable, "-B", "service.py", service], cwd=self.root / tag,
                              env=env, stdout=subprocess.PIPE, text=True) as proc:
            try:
                assert proc.stdout is not None
                port = json.loads(proc.stdout.readline())["port"]
                ready = json.loads(request(port, "/ready")[1])
                self.assertTrue(ready["ready"])
                self.assertEqual(ready["commit_sha"], self.revisions[tag])
                yield port
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def logs(self, service: str) -> list[dict[str, Any]]:
        return [json.loads(row) for row in (self.root / f"{service}.jsonl").read_text().splitlines()]

    def test_real_calls_cost_and_correlation_across_versions(self) -> None:
        with self.server("pricing") as pricing:
            url = f"http://127.0.0.1:{pricing}"
            for index, tag in enumerate(("A", "B", "A", "N")):
                with self.server("orders", tag, PRICING_URL=url) as orders:
                    for size in (1, 8):
                        rid = f"trace-{index}-{size}"
                        status, data = request(orders, "/orders", list(range(1, size + 1)), rid)
                        self.assertEqual(status, 200)
                        result = json.loads(data)
                        self.assertEqual(result["total"], 100 if size == 1 else 3600)
                        expected = size if tag == "B" else 1
                        self.assertEqual(result["pricing_calls"], expected)
                        row = self.logs("orders")[-1]
                        self.assertEqual(row["request_id"], rid)
                        self.assertEqual(row["commit_sha"], self.revisions[tag])
                        self.assertEqual(row["pricing_calls"], expected)
                        self.assertTrue(row["timestamp"].endswith("Z"))
                        calls = [r for r in self.logs("pricing") if r["request_id"] == rid]
                        self.assertEqual(len(calls), expected)
                        self.assertTrue(all(r["commit_sha"] == self.revisions["A"] for r in calls))
                    metrics = request(orders, "/metrics")[1]
                    labels = 'environment="shop-lab",route="/orders",cart_size="8",status_class="2xx"'
                    self.assertIn('orders_request_duration_seconds_bucket{' + labels + ',le="+Inf"} 1', metrics)
                    self.assertIn("orders_pricing_calls_total{" + labels + "} " + str(expected), metrics)
                    self.assertNotIn("trace-", metrics)
                    self.assertNotIn(self.revisions[tag], metrics)

    def test_load_and_missing_revision(self) -> None:
        with self.server("pricing", EXPOSE_REVISION="0", DELAY_MS="15") as pricing:
            with self.server("orders", EXPOSE_REVISION="0", PRICING_URL=f"http://127.0.0.1:{pricing}") as orders:
                with self.server("load", EXPOSE_REVISION="0", ORDERS_URL=f"http://127.0.0.1:{orders}") as load:
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        if 'cart_size="8",status_class="2xx"' in request(load, "/metrics")[1]:
                            break
                        time.sleep(0.05)
                    self.assertIn("load_requests_total", request(load, "/metrics")[1])
                self.assertEqual({row["cart_size"] for row in self.logs("load")}, {1, 8})
                status, body = request(orders, "/orders", [1])
                self.assertEqual(status, 200)
                self.assertNotIn("commit_sha", body)
                self.assertTrue(all(r["duration_ms"] >= 14 for r in self.logs("pricing")))
                for service in ("orders", "pricing", "load"):
                    for row in self.logs(service):
                        self.assertNotIn("commit_sha", row)
                        self.assertEqual(row["status"], 200)

    def test_rejects_bad_inputs_and_reports_dependency_error(self) -> None:
        with self.server("orders", PRICING_URL="http://127.0.0.1:0") as orders:
            for cart in ([], [0], [1] * 9, [True]):
                self.assertEqual(request(orders, "/orders", cart)[0], 400)
            self.assertEqual(request(orders, "/orders", [1])[0], 502)
            self.assertEqual(self.logs("orders")[-1]["error"], "pricing_unavailable")
            self.assertIn('status_class="5xx"', request(orders, "/metrics")[1])
