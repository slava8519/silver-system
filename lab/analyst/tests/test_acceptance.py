from __future__ import annotations

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lab.analyst import acceptance, connections, runtime
from lab.analyst.evidence import observations, PANELS


class AcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        start, end = "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"
        self.question = dict(start=start, end=end)
        phase = dict(**self.question, sha="a"*40, p95_ms=25, control_p95_ms=25, calls_per_order=1, delay_ms=20)
        self.truth = dict(**self.question, case="healthy", phases=[phase, phase], state="ready")
        self.packet = dict(
            question=self.question,
            metrics=[dict(panel=title, series=[
                dict(metric={"cart_size": group}, values=[[1767225620, value]]) for group in ("1", "8")
            ]) for title, value in zip(PANELS, (0.025, 1))],
            sampledOrders=[dict(timestamp=start, request_id="q", service="orders", environment="shop-lab",
                                cart_size=8, pricing_calls=1, instance="svc", commit_sha=phase["sha"])],
            pricingForOneRequest=[dict(request_id="q", service="pricing")],
            releases=[dict(status="ready", timestamp=start, commit_sha=phase["sha"],
                           instance="svc", pricing_delay_ms=20)],
            code=dict(files=[dict(sha=phase["sha"], path="orders.py", lines=[1])]),
        )

    def test_require_complete_correlations(self) -> None:
        acceptance.check_signals(self.packet, self.truth)
        for key in ("metrics", "releases", "sampledOrders", "pricingForOneRequest", "code"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                acceptance.check_signals(dict(self.packet, **{key: {} if key == "code" else []}), self.truth)
        for sample in ("NaN", 0.18):
            self.packet["metrics"][0]["series"][0]["values"][0][1] = sample
            with self.assertRaises(ValueError):
                acceptance.check_signals(self.packet, self.truth)

    def test_transition_or_disjoint_metric_windows_do_not_prove_a_stable_phase(self) -> None:
        point = self.packet["metrics"][0]["series"][0]["values"][0]
        for timestamp in (1767225610, 1767225625):
            point[0] = timestamp
            with self.assertRaises(ValueError):
                acceptance.check_signals(self.packet, self.truth)

    def test_blind_episode_requires_absent_revision(self) -> None:
        self.truth["case"] = "unknown"
        self.packet.update(code={}, releases=[])
        with self.assertRaisesRegex(ValueError, "exposed"):
            acceptance.check_signals(self.packet, self.truth)
        del self.packet["sampledOrders"][0]["commit_sha"]
        acceptance.check_signals(self.packet, self.truth)

    def test_failed_mcp_read_revokes_the_question(self) -> None:
        with tempfile.TemporaryDirectory() as folder, patch.object(acceptance, "collect", return_value={}):
            lab = SimpleNamespace(path=Path(folder))
            runtime.write(lab.path / "truth.json", self.truth)
            with self.assertRaises(KeyError):
                acceptance.publish(lab, self.question)
            self.assertFalse((lab.path / "question.json").exists())
            self.assertEqual(runtime.read(lab.path / "truth.json")["state"], "failed")

    def test_git_must_honour_revision(self) -> None:
        git = Mock()
        refs = {"A": "a"*40, "B": "b"*40}
        comparison = json.dumps({"commits": [{"sha": refs["B"]}]})
        def source(line: str) -> str:
            return json.dumps({"content": json.dumps([{"line": 8, "content": line}])})
        first = source("return quote(items)")
        git.call.side_effect = [comparison, first, source("return sum(quote([item]) for item in items)")]
        connections.verify_git(git, refs)
        git.call.side_effect = [comparison, first, first]
        with self.assertRaisesRegex(RuntimeError, "wrong source"):
            connections.verify_git(git, refs)

    def test_multiple_panel_targets_have_distinct_labels(self) -> None:
        client = Mock()
        panels = [dict(title=name, query="up", refId="A") for name in PANELS]
        panels.append(dict(title=PANELS[0], query="down", refId="B"))
        client.call.side_effect = [json.dumps(panels)] + ['{"data":[]}'] * len(PANELS)
        rows = observations(client, self.question, 5)
        self.assertIn('"panel_ref", "A"', rows[0]["expression"])
        self.assertIn('"panel_ref", "B"', rows[0]["expression"])
        self.assertEqual(len(client.call.call_args_list), 7)
