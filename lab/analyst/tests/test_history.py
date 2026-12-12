"""One episode and two isolated Second Brain MCP clients, without any Docker service."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from lab.analyst import history


def sample() -> dict[str, Any]:
    common = dict(timestamp="2026-03-01T10:01:30Z", environment="shop-lab", request_id="q1")
    return dict(
        question=dict(start="2026-03-01T10:00:00Z", end="2026-03-01T10:02:00Z", question="Проверь окно."),
        environment=dict(aliases=["environment/v1", "shop-lab"], _path="/never-open/a-vault"),
        observedAt="2026-03-01T10:02:10Z", metrics=[dict(panel="Orders · p95", series=[])],
        sampledOrders=[dict(common, service="orders")], pricingForOneRequest=[dict(common, service="pricing")],
        releases=[], code={"coverage": "No commit SHA"}, truth={"case": "secret-reference"},
        projectHistory={"id": "untrusted-project"}, answer={"prompt": "not for the model"},
    )


class HistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "episode.json"
        self.source.write_text(json.dumps(sample()), encoding="utf-8")
        self.output = self.root / "new pair"

    def test_pair_reuses_observations_and_only_varies_history(self) -> None:
        raw = self.source.read_bytes()
        result = subprocess.run([sys.executable, "-B", history.__file__, self.source, self.output],
                                capture_output=True, cwd=self.root, timeout=30, check=True)
        self.assertEqual(self.source.read_bytes(), raw)
        self.assertEqual(json.loads(result.stdout), {"packets": 2, "reviewer": "private/report.json"})
        report = json.loads((self.output / "private/report.json").read_bytes())
        self.assertEqual(report["sourceSha256"], sha256(raw).hexdigest())
        self.assertTrue(report["sameExceptHistory"])
        self.assertEqual(len(report["packets"]), 2)
        packets = {}
        for name, run in report["packets"].items():
            self.assertRegex(name, r"^[a-f0-9]{24}\.json$")
            path = self.output / "packets" / name
            data = path.read_bytes()
            self.assertEqual(run["packetBytes"], len(data))
            self.assertEqual(run["packetSha256"], sha256(data).hexdigest())
            self.assertGreaterEqual(run["elapsedMs"], 0)
            self.assertEqual(run["textBytes"], sum(c["textBytes"] for c in run["calls"]))
            self.assertGreater(run["textBytes"], 0)
            mode = run["withHistory"]
            self.assertEqual(run["reads"], 4 if mode else 2)
            self.assertEqual(run["verifiedLines"], 3 if mode else 0)
            expected = ["record_get"] * 2 + (["plan_read", "read_lines"] if mode else [])
            self.assertEqual([item["tool"] for item in run["calls"]], expected)
            packets[mode] = json.loads(data)
            for key in history.OBSERVATIONS:
                self.assertEqual(packets[mode][key], sample()[key])
            for marker in (b"secret-reference", b"untrusted-project", b"not for the model", b"_path", b"withHistory"):
                self.assertNotIn(marker, data)
        context = packets[True].pop("projectHistory")
        self.assertEqual(packets[False], packets[True])
        self.assertIn(context["id"], packets[True]["environment"]["body"])
        self.assertEqual(len(context["events"]), 3)
        decision, hypothesis, rule = context["events"]
        self.assertEqual(decision["date"], "2026-02-22")
        self.assertIn("экземплярам", decision["text"])
        self.assertEqual(hypothesis["date"], "2026-02-01")
        self.assertIn("подозревали перегрузку pricing", hypothesis["text"])
        self.assertIn("POST /orders", rule["text"])
        for event in context["events"]:
            self.assertGreater(event["sources"][0]["line"], 0)
            self.assertTrue(event["sources"][0]["path"].startswith("Notes/"))

    def test_changed_source_prevents_publication(self) -> None:
        original = history.Stdio.call

        def moved(client: history.Stdio, name: str, **args: Any) -> str:
            reply = original(client, name, **args)
            if name == "read_lines":
                data = json.loads(reply)
                data["items"][0]["start"] += 1
                return json.dumps(data)
            return reply

        with patch.object(history.Stdio, "call", moved), self.assertRaisesRegex(ValueError, "coordinates"):
            history.generate(self.source, self.output)
        self.assertFalse(self.output.exists())

    def test_invalid_inputs_are_rejected_before_starting_mcp(self) -> None:
        self.output.mkdir()
        foreign = self.root / "other"
        linked = self.root / "link"
        linked.symlink_to(self.source)
        with patch.object(history, "Stdio") as stdio:
            with self.assertRaises(FileExistsError):
                history.generate(self.source, self.output)
            with self.assertRaises(ValueError):
                history.generate(linked, foreign)
            for edit in (dict(environment={"aliases": ["other-lab"]}), dict(metrics=[]),
                         dict(code={"repo": "other/orders"}), dict(warnings=["truncated"]),
                         dict(releases=[dict(environment="shop-lab", timestamp=sample()["question"]["end"])])):
                self.source.write_text(json.dumps(dict(sample(), **edit)), encoding="utf-8")
                with self.assertRaises(ValueError):
                    history.generate(self.source, foreign)
            stdio.assert_not_called()
        self.assertFalse(foreign.exists())
