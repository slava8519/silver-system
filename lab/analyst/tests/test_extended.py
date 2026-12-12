from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lab.analyst import acceptance, bridge, query, runtime, scenarios

A, B, D, X = (letter * 40 for letter in "abdc")


def observed(p95: float, calls: float, sha: str = A, **extra: object) -> dict:
    return dict(p95_ms=p95, calls_per_order=calls, sha=sha, **extra)


class GradingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = observed(25, 1)
        self.answer = dict(conclusion="code", cart_size=8, code_cart_size=8,
                           calls_per_order=2.75, baseline_p95_ms=25, peak_p95_ms=180, recovery_p95_ms=25,
                           traffic_share=0.25, failed_sha=None, file="orders.py", line=8, commit_sha=B,
                           evidence=["p95 by target", "eight calls for the same order"])

    def test_share_and_actual_serving_sha_both_matter(self) -> None:
        phase = observed(180, 2.75, peer_count=32, count=128, peer_sha=B)
        truth = dict(case="canary", state="ready", phases=[self.base, phase, self.base])
        self.assertTrue(scenarios.grade(truth, self.answer)["passed"])
        for change in (dict(traffic_share=1), dict(commit_sha=A), dict(calls_per_order=8), dict(code_cart_size="all")):
            self.assertFalse(scenarios.grade(truth, dict(self.answer, **change))["passed"])

    def test_dependency_can_have_a_larger_scope_than_the_code_change(self) -> None:
        truth = dict(case="combined", state="ready",
                     phases=[self.base, observed(987, 8, B), observed(124, 1), self.base])
        answer = dict(self.answer, conclusion="code+dependency", cart_size="all", residual_p95_ms=124,
                      calls_per_order=8, traffic_share=1.0, peak_p95_ms=987)
        self.assertTrue(scenarios.grade(truth, answer)["passed"])
        for change in (dict(residual_p95_ms=25), dict(conclusion="code"), dict(code_cart_size="all"), dict(cart_size=8)):
            self.assertFalse(scenarios.grade(truth, dict(answer, **change))["passed"])

    def test_different_file_and_exact_line(self) -> None:
        truth = dict(case="duplicate", state="ready", phases=[self.base, observed(49.5, 2, D), self.base])
        answer = dict(self.answer, cart_size="all", code_cart_size="all", calls_per_order=2, peak_p95_ms=49.5,
                      traffic_share=1.0, file="service.py", line=116, commit_sha=D)
        self.assertTrue(scenarios.grade(truth, answer)["passed"])
        self.assertFalse(scenarios.grade(truth, dict(answer, file="orders.py", line=8))["passed"])
        self.assertFalse(scenarios.grade(truth, dict(answer, traffic_share=1.1))["passed"])
        self.assertFalse(scenarios.grade(truth, dict(answer, residual_p95_ms=124))["passed"])

    def test_failed_release_is_not_the_serving_revision(self) -> None:
        truth = dict(case="rejected", state="ready", phases=[self.base, observed(25, 1, failed_sha=X), self.base])
        answer = dict(self.answer, conclusion="healthy", cart_size=None, code_cart_size=None,
                      failed_sha=X, commit_sha=None, file=None, line=None,
                      peak_p95_ms=25, calls_per_order=1, traffic_share=0)
        self.assertTrue(scenarios.grade(truth, answer)["passed"])
        for change in (dict(failed_sha=None), dict(commit_sha=X), dict(traffic_share=0.05)):
            self.assertFalse(scenarios.grade(truth, dict(answer, **change))["passed"])


class RolloutTests(unittest.TestCase):
    def setUp(self) -> None:
        self.phase = dict(start="2026-01-01T00:00:00Z", end="2026-01-01T00:00:32Z",
                          instance="first", sha=A, revision="A", delay_ms=20, calls_per_order=2.75,
                          peer_count=32, primary_count=96, primary_calls=1, peer_calls=8,
                          primary_p95_ms=25, peer_p95_ms=175, peer_sha=B, peer_instance="other")
        self.orders = [dict(instance="first", commit_sha=A, pricing_calls=1),
                       dict(instance="other", commit_sha=B, pricing_calls=8)]
        release = dict(timestamp=self.phase["start"], instance="other", status="ready", commit_sha=B,
                       pricing_delay_ms=20, target="orders-peer:8080")
        self.packet = dict(releases=[release], sampledOrders=self.orders, code=dict(files=[
            dict(sha=sha, lines=[1], path=path) for sha in (A, B) for path in ("orders.py", "service.py")]))
        self.panels = {name: [dict(metric=dict(instance=target, cart_size="8"), values=[[1767225620, value]])
                              for target, value in zip(("orders:8080", "orders-peer:8080"), values)]
                       for name, values in (("Order traffic by target", [3, 1]), ("Orders · p95 by target", [0.025, 0.175]))}

    def test_both_targets_must_have_metrics_orders_and_serving_code(self) -> None:
        def check() -> None:
            acceptance.check_rollout(self.packet, self.phase, self.orders, self.panels, 1, "canary")
        check()
        for rows in (self.orders, self.packet["releases"], self.packet["code"]["files"],
                     self.panels["Order traffic by target"], self.panels["Orders · p95 by target"]):
            removed = rows.pop()
            with self.assertRaises(ValueError):
                check()
            rows.append(removed)
        self.orders[1]["commit_sha"] = A
        with self.assertRaises(ValueError):
            check()

    def test_rejected_requires_successful_scrapes_and_no_orders(self) -> None:
        phase = {k: v for k, v in self.phase.items() if not k.startswith("peer_")}
        phase.update(failed_sha=X, failed_instance="other", calls_per_order=1)
        self.orders.pop()
        self.packet["releases"][0].update(status="failed", http_status=503, commit_sha=X)
        traffic = self.panels["Order traffic by target"]
        serving = traffic.pop()
        coverage = dict(metric=dict(instance="orders-peer:8080", panel_ref="availability"), values=[[1767225620, 1]])

        def check() -> None:
            acceptance.check_rollout(self.packet, phase, self.orders, self.panels, 1, "rejected")

        with self.assertRaisesRegex(ValueError, "coverage"):
            check()
        traffic.append(coverage)
        check()
        traffic.append(serving)
        with self.assertRaisesRegex(ValueError, "traffic"):
            check()
        traffic.pop()
        self.packet["releases"][0]["status"] = "ready"
        with self.assertRaisesRegex(ValueError, "Rejected"):
            check()

    def test_slow_primary_is_not_an_isolated_canary(self) -> None:
        base = dict(self.phase, p95_ms=25, control_p95_ms=25, client_p95_ms=25, pricing_mean_ms=20,
                    peer_revision="A", peer_calls=1, peer_p95_ms=25, count=128, control_calls=1, calls_per_order=1)
        peak = dict(base, peer_revision="B", peer_calls=8, peer_p95_ms=175, calls_per_order=2.75,
                    p95_ms=170, client_p95_ms=170)
        scenarios.validate_phases("canary", [base, peak, base])
        for key, value in (("primary_p95_ms", 170), ("peer_p95_ms", 25)):
            with self.assertRaisesRegex(RuntimeError, "isolate"):
                scenarios.validate_phases("canary", [base, dict(peak, **{key: value}), base])

    def test_limit_numbered_reads_without_dropping_the_requested_lines(self) -> None:
        args = dict(owner="shop", repo="orders", sha=A, path="service.py", with_lines=True)
        for extra in ({}, {"start_line": 1, "end_line": 61}, {"end_line": True}):
            with self.assertRaisesRegex(ValueError, "start_line"):
                bridge.validate("code-lab", "get_file_contents", dict(args, **extra))
        bridge.validate("code-lab", "get_file_contents", dict(args, start_line=80, end_line=127))

    def test_one_shot_measurement_does_not_store_arguments_or_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime, "BASE", Path(tmp).resolve()):
            lab = runtime.Lab("sample", create=True)
            runtime.write(lab.path / "mcp.json", dict(mcpServers={"second-brain": dict(command="fake", args=[])}))
            with patch.object(query, "Stdio") as stdio, patch("sys.stdout", new=io.StringIO()), \
                    patch("sys.argv", ["query.py", "--measure", "--run", "sample", "second-brain",
                                       "record_get", '{"match":"input-marker"}']):
                stdio.return_value.__enter__.return_value.call.return_value = "output-marker"
                self.assertEqual(query.main(), 0)
            raw = (lab.path / "reads.jsonl").read_text()
            self.assertNotIn("marker", raw)
            self.assertEqual(json.loads(raw)["textBytes"], 13)
