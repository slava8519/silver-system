"""Offline checks for the optional traffic pair. Live rollouts use lab.py run."""
from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

from lab.analyst import peers
from lab.analyst.runtime import HERE


class PeerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.sha = "b" * 40
        self.lab = Mock()
        self.lab.data = {"refs": {"B": self.sha, "X": self.sha}}
        self.lab.image.return_value = "shop:" + self.sha
        self.lab.dc.side_effect = self.compose
        self.status = 200
        self.actual = "image-id"
        self.report = dict(service="orders", instance="worker", commit_sha=self.sha, ready=True)
        self.metrics = "# TYPE orders_requests_total counter"
        self.present = {"pricing", "orders", "load"}
        self.targets = []
        self.actions = []
        self.releases = []
        self.lab.release.side_effect = self.releases.append
        patcher = patch.object(peers, "execute", side_effect=self.inspect)
        patcher.start()
        self.addCleanup(patcher.stop)

    def inspect(self, command: list[str]) -> str:
        if command[1:3] == ["image", "inspect"]:
            return "image-id"
        if command[1] == "inspect" and command[-1] == "orders-peer":
            if "Hostname" in command[-2]:
                return self.actual + " worker"
            if "Labels" in command[-2]:
                return "a" * 40
        raise AssertionError(command)

    def compose(self, *args: str, data: bytes | None = None) -> str:
        action, name = args[0], args[-1]
        if action == "ps":
            if name == "--services":
                return "\n".join(sorted(self.present))
            return name if name in self.present else ""
        if action == "rm":
            self.assertLessEqual(set(args[3:]), set(peers.PEERS))
            self.present.difference_update(args[3:])
            self.actions.append(("rm", name))
            return ""
        if action == "up":
            self.assertIn("--no-deps", args)
            self.present.add(name)
            self.actions.append(("up", name))
            return ""
        if action == "exec":
            service = args[2]
            self.assertIn(service, self.present)
            if service == "pricing":
                self.assertEqual(name, peers.DISCOVERY)
                self.targets = json.loads(data)
                return ""
            self.actions.append((name, service))
            if name == "/metrics":
                return "200\n" + self.metrics
            if name == "/ready" and service == "load-peer":
                return '200\n{"ready":true, "service":"load"}'
            if name == "/ready":
                return f"{self.status}\n" + json.dumps(self.report)
        raise AssertionError(args)

    def test_rollout_starts_load_after_identity_and_readiness(self) -> None:
        self.present.update(peers.PEERS)
        self.assertEqual(peers.deploy_peer(self.lab, "B"), self.report)
        self.assertEqual(self.actions, [("rm", "load-peer"), ("up", "orders-peer"),
                                        ("/ready", "orders-peer"), ("up", "load-peer"), ("/ready", "load-peer")])
        self.assertEqual(self.targets, [{"targets": ["orders-peer:8080", "load-peer:8080"]}])
        self.assertEqual([e["status"] for e in self.releases], ["started", "ready"])
        for event in self.releases:
            self.assertEqual(event["instance"], "worker")
            self.assertEqual(event["image_id"], "image-id")
            self.assertEqual(event["commit_sha"], self.sha)
            self.assertEqual(event["previous_sha"], "a" * 40)
        self.assertEqual(peers.peer_metrics(self.lab, "orders-peer"), (self.metrics + "\n").encode())
        peers.stop_peers(self.lab)
        peers.stop_peers(self.lab)
        self.assertEqual(self.present, {"pricing", "orders", "load"})
        self.assertEqual(self.targets, [])
        with self.assertRaises(ValueError):
            peers.peer_metrics(self.lab, "pricing")

    def test_rejection_reports_a_real_failed_probe_without_load(self) -> None:
        self.status = 503
        self.report["ready"] = False
        self.assertEqual(peers.deploy_peer(self.lab, "X", reject=True), self.report)
        self.assertNotIn("load-peer", self.present)
        self.assertEqual(self.targets, [{"targets": ["orders-peer:8080"]}])
        self.assertEqual([e["status"] for e in self.releases], ["started", "failed"])
        self.assertEqual(self.releases[-1]["http_status"], 503)
        self.assertIn("503", self.releases[-1]["reason"])
        self.metrics = 'orders_requests_total{cart_size="1"} 1'
        with self.assertRaisesRegex(RuntimeError, "traffic"):
            peers.deploy_peer(self.lab, "X", reject=True)

    def test_wrong_sha_image_or_probe_cannot_pass(self) -> None:
        self.report["commit_sha"] = "c" * 40
        with self.assertRaisesRegex(RuntimeError, "identity"):
            peers.deploy_peer(self.lab, "B")
        self.report["commit_sha"] = self.sha
        self.actual = "other-image"
        with self.assertRaisesRegex(RuntimeError, "image"):
            peers.deploy_peer(self.lab, "B")
        self.actual = "image-id"
        with self.assertRaisesRegex(RuntimeError, "readiness"):
            peers.deploy_peer(self.lab, "X", reject=True)
        self.status = 503
        with self.assertRaisesRegex(RuntimeError, "readiness"):
            peers.deploy_peer(self.lab, "B")
        self.assertNotIn("load-peer", self.present)
        self.assertNotIn("ready", [e["status"] for e in self.releases])

    def test_peers_are_internal_and_targets_are_opt_in(self) -> None:
        text = (HERE / "compose.yaml").read_text()
        section = text.split("  orders-peer:\n", 1)[1].split("\nvolumes:", 1)[0]
        self.assertNotIn("ports:", section)
        self.assertIn('RPS: "2"', section)
        self.assertIn("http://orders-peer:8080", section)
        self.assertIn("http://pricing:8080", section)
        self.assertIn("targets:/targets:ro", text)
        prom = (HERE / "telemetry/prometheus.yaml").read_text()
        self.assertIn('files: ["/targets/peers.json"]', prom)
        self.assertNotIn("orders-peer:8080", prom)
        self.assertNotIn("load-peer:8080", prom)
