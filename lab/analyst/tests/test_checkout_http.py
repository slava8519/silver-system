"""Loopback HTTP checks of the checkout branch from a clean Git clone."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Iterator
import unittest

from lab.analyst.project import create_project
from lab.analyst.tests.test_app import request


class CheckoutTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        repo = self.root / "shop"
        self.revisions = create_project(repo)
        env = {"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_CONFIG_NOSYSTEM": "1"}
        for key in ("D", "X"):
            folder = self.root / key
            subprocess.run(["git", "clone", "--template=", "--local", str(repo), str(folder)],
                           check=True, capture_output=True, timeout=15, env=env)
            subprocess.run(["git", "checkout", "--detach", self.revisions[key]],
                           cwd=folder, check=True, capture_output=True, timeout=15, env=env)

    @contextmanager
    def serve(self, key: str, role: str, pricing: int = 0) -> Iterator[int]:
        env = {"PATH": os.environ.get("PATH", os.defpath), "LOG_DIR": str(self.root),
               "PORT": "0", "HOST": "127.0.0.1", "COMMIT_SHA": self.revisions[key], "DELAY_MS": "1",
               "PRICING_URL": f"http://127.0.0.1:{pricing}"}
        with subprocess.Popen([sys.executable, "-B", "service.py", role], cwd=self.root / key,
                              env=env, stdout=subprocess.PIPE, text=True) as proc:
            try:
                assert proc.stdout is not None
                yield json.loads(proc.stdout.readline())["port"]
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

    def test_orders_repeat_the_whole_batch_even_for_single_items(self) -> None:
        lines = (self.root / "D/service.py").read_text().splitlines()
        self.assertEqual(lines[115].strip(), "price_cart(items, quote)")
        self.assertEqual(lines[116].strip(), 'result["total"] = price_cart(items, quote)')
        with self.serve("D", "pricing") as pricing, self.serve("D", "orders", pricing) as orders:
            self.assertEqual(request(orders, "/ready")[0], 200)
            for size in (1, 8):
                rid = f"order-{size}"
                items = list(range(1, size + 1))
                status, body = request(orders, "/orders", items, rid)
                self.assertEqual(status, 200)
                result = json.loads(body)
                self.assertEqual(result["commit_sha"], self.revisions["D"])
                self.assertEqual(result["total"], 100 * sum(items))
                self.assertEqual(result["pricing_calls"], 2)
                rows = (json.loads(row) for row in (self.root / "pricing.jsonl").read_text().splitlines())
                self.assertEqual([(row["cart_size"], row["status"]) for row in rows if row["request_id"] == rid],
                                 [(size, 200), (size, 200)])

    def test_failed_orders_readiness_keeps_the_process_live(self) -> None:
        for role, expected in (("orders", 503), ("pricing", 200)):
            with self.serve("X", role) as port:
                status, body = request(port, "/ready")
                self.assertEqual(status, expected)
                result = json.loads(body)
                self.assertEqual(result["commit_sha"], self.revisions["X"])
                self.assertIs(result["ready"], role == "pricing")
                status, metrics = request(port, "/metrics")
                self.assertEqual(status, 200)
                self.assertIn(f"# TYPE {role}_requests_total counter", metrics)
                self.assertNotIn(f"{role}_requests_total{{", metrics)
