"""Deterministic checks for the controller. Live Compose episodes are a separate test."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from lab.analyst import scenarios
from lab.analyst.runtime import read


class FakeLab:
    def clear_peers(self) -> None:
        pass

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = {"refs": {version: str(i) * 40 for i, version in enumerate("ANBC")}}
        self.deploys: list[tuple[str, int, bool]] = []
        self.elapsed = 0

    def deploy(self, tag: str, delay: int, expose: bool) -> None:
        self.deploys.append((tag, delay, expose))
        self.elapsed = 0

    def sleep(self, seconds: int) -> None:
        self.elapsed += seconds

    def url(self, service: str) -> str:
        return "http://" + service

    def request(self, url: str) -> bytes:
        service = url.split("/")[2]
        tag, delay, _ = self.deploys[-1]
        orders_per_size = int(self.elapsed * 2.5)
        calls = 8 if tag == "B" else 1
        lines = []
        for size in (1, 8):
            n, ms = orders_per_size, delay
            multiplier = calls if size == 8 else 1
            if service == "pricing":
                if calls > 1:
                    n = 0 if size == 8 else n * (1 + calls)
            else:
                ms *= multiplier

            labels = f'environment="shop-lab",cart_size="{size}",status_class="2xx"'
            prefix = service + "_request_duration_seconds"
            lines.append(f"{service}_requests_total{{{labels}}} {n}")
            lines.append(f"{prefix}_count{{{labels}}} {n}")
            lines.append(f"{prefix}_sum{{{labels}}} {n * ms / 1000}")
            for bound in ("0.025", "0.175", "0.2", "+Inf"):
                count = n if ms / 1000 <= float(bound) else 0
                lines.append(f'{prefix}_bucket{{{labels},le="{bound}"}} {count}')
            if service == "orders":
                lines.append(f"orders_pricing_calls_total{{{labels}}} {n * multiplier}")
        return "\n".join(lines).encode()


class ScenarioTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lab = FakeLab(Path(tmp.name))
        for target, replacement in ((scenarios.time, {"sleep": self.lab.sleep}),
                                    (scenarios, {"request": self.lab.request})):
            mocked = patch.multiple(target, **replacement)
            mocked.start()
            self.addCleanup(mocked.stop)

    def test_blind_output_and_grading(self) -> None:
        for case, conclusion, calls, size, ms in (
            ("regression", "code", 8, 8, 170),
            ("unknown", "unknown", 8, 8, 165),
            ("dependency", "dependency", 1, "all", 190),
            ("healthy", "healthy", 1, None, 24),
        ):
            with self.subTest(case=case):
                self.lab.deploys.clear()
                task = scenarios.run_case(self.lab, case, quick=True)
                self.assertEqual(set(task), {"start", "end", "dashboard", "question"})
                self.assertNotIn(case, str(task))
                self.assertNotIn("commit_sha", str(task))
                self.assertIn("/d/orders-latency/order-latency?orgId=1&from=", task["dashboard"])
                self.assertTrue(all(expose == (case != "unknown") for _, _, expose in self.lab.deploys))
                if case == "dependency":
                    self.assertEqual(self.lab.deploys[-2], ("A", 180, True))
                answer: dict[str, Any] = dict(
                    conclusion=conclusion, cart_size=size, baseline_p95_ms=24, peak_p95_ms=ms,
                    recovery_p95_ms=23, calls_per_order=calls, evidence=["metric", "log"],
                    commit_sha=None, file=None, line=None,
                )
                if case == "regression":
                    answer.update(commit_sha=self.lab.data["refs"]["B"], file="orders.py", line=8)
                result = scenarios.score(self.lab, answer)
                self.assertTrue(result["passed"], result)
                self.assertTrue(result["requires_evidence_review"])
                for changed in ({"evidence": ["x", "x"]}, {"peak_p95_ms": 2000},
                                {"calls_per_order": True}, {"cart_size": 0},
                                {"commit_sha": self.lab.data["refs"]["C"]}, {"line": 11}):
                    self.assertFalse(scenarios.score(self.lab, {**answer, **changed})["passed"])

    def test_failure_invalidates_previous_grade_and_rolls_back(self) -> None:
        scenarios.run_case(self.lab, "healthy", quick=False)
        previous = read(self.lab.path / "truth.json")
        self.assertEqual(previous["phases"][0]["count"], 450)
        self.assertEqual(self.lab.elapsed, 210)
        original = self.lab.request

        def intermittent_failure(url: str) -> bytes:
            if self.lab.deploys[-1][0] == "B":
                raise OSError("collector is not reachable")
            return original(url)

        with patch.object(scenarios, "request", intermittent_failure):
            with self.assertRaises(OSError):
                scenarios.run_case(self.lab, "regression", quick=True)
        self.assertEqual(self.lab.deploys[-1], ("A", 20, True))
        self.assertEqual(read(self.lab.path / "truth.json")["state"], "failed")
        with self.assertRaises(RuntimeError):
            scenarios.score(self.lab, {})

    def test_no_data_cannot_pass_as_healthy(self) -> None:
        with patch.object(scenarios, "request", return_value=b"# no samples"):
            with self.assertRaises(RuntimeError):
                scenarios.run_case(self.lab, "healthy", quick=True)
        self.assertEqual(read(self.lab.path / "truth.json")["state"], "failed")
