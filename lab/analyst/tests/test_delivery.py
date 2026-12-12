"""Controller, workload isolation and evidence checks without Docker or Kubernetes."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from lab.analyst import bridge, connections, delivery, delivery_build, delivery_checks, delivery_load
from lab.analyst import delivery_platform as platform
from lab.analyst import runtime


class DeliveryLifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        update = patch.object(runtime, "BASE", self.root)
        update.start()
        self.addCleanup(update.stop)
        self.lab = runtime.Lab("sample", create=True, delivery=True)
        self.lab.data.update(loaded={"A": "image:a", "B": "image:b"}, telemetry={"LOKI_URL": "local"})

    def test_isolated_profile_and_pins(self) -> None:
        self.assertEqual(len(runtime.versions(True)), len(runtime.versions()) + 3)
        for ref in runtime.versions(True).values():
            self.assertRegex(ref, r"@sha256:[a-f0-9]{64}$")
        with patch("shutil.which", return_value="/tools/docker"):
            connections.export_profile(self.lab)
        exported = runtime.read(self.lab.path / "mcp.json")
        self.assertEqual(set(exported["mcpServers"]), set(bridge.DELIVERY_TOOLS))
        with self.assertRaises(ValueError):
            bridge.upstream(runtime.Lab("basic", create=True), "traces-lab")
        platform.monitoring(self.lab)
        jobs = runtime.read(self.lab.path / "delivery-prom.json")["scrape_configs"]
        self.assertEqual({j["job_name"] for j in jobs}, set(platform.ROLES))
        self.assertTrue(all(j["static_configs"][0]["targets"][0].startswith(self.lab.project) for j in jobs))
        self.assertEqual(len(set(platform.PORTS.values())), 5)

    def test_workloads_are_scoped_and_expose_only_the_intended_secrets(self) -> None:
        for name in platform.ROLES:
            spec = platform.application(self.lab, name)["spec"]["template"]["spec"]
            self.assertFalse(spec["automountServiceAccountToken"])
            container = spec["containers"][0]
            self.assertTrue(container["securityContext"]["runAsNonRoot"])
            self.assertEqual(container["imagePullPolicy"], "Never")
            keys = {item["name"] for item in container["env"] if "valueFrom" in item}
            self.assertEqual(keys, {"PGPASSWORD"} if name == "courier" else
                             {"REDIS_PASSWORD"} if name in ("master-api", "assembly") else set())
        for name in platform.STORES:
            pvc, svc, deployment = platform.storage(name, "image:test")
            self.assertEqual(pvc["kind"], "PersistentVolumeClaim")
            self.assertEqual(svc["spec"]["type"], "ClusterIP")
            self.assertEqual(deployment["spec"]["strategy"]["type"], "Recreate")

    def test_wrong_lab_and_swapped_vault_rejected(self) -> None:
        runtime.Lab("classic", create=True)
        with self.assertRaisesRegex(ValueError, "belongs"):
            delivery.execute(argparse.Namespace(command="down", run="classic", purge=True))
        vault = self.lab.path / "vault"
        other = self.root / "other"
        other.mkdir()
        vault.symlink_to(other)
        with self.assertRaises(ValueError):
            delivery_build.seed_vault(self.lab)
        with self.assertRaises(ValueError):
            bridge.upstream(self.lab, "second-brain")
        vault.unlink()
        vault.mkdir()
        runtime.write(vault / ".delivery-lab.json", {"project": "another"})
        with self.assertRaises(ValueError):
            self.lab.vault_path()

    def test_failed_series_keeps_diagnostics_and_only_stops_its_own_cluster(self) -> None:
        output = self.root / "results"
        with patch.object(delivery, "start", side_effect=RuntimeError("test")), patch.object(delivery, "stop") as stop:
            with self.assertRaisesRegex(RuntimeError, "test"):
                delivery.suite(output, True)
        cluster, purge = stop.call_args.args
        self.assertTrue(purge)
        self.assertNotEqual(cluster.lab.path, self.lab.path)
        self.assertEqual(runtime.read(output / "report.json")["id"], cluster.lab.name)
        with self.assertRaises(FileExistsError):
            delivery.suite(output, True)

    def test_rejected_evidence_is_never_published(self) -> None:
        with patch.object(delivery, "collect", side_effect=ValueError("broken")), patch.object(delivery.time, "sleep"):
            with self.assertRaises(ValueError):
                delivery.publish(self.lab, {}, {})
        self.assertFalse((self.lab.path / "question.json").exists())
        self.assertFalse((self.lab.path / "evidence.json").exists())


class DeliveryAcceptanceTests(unittest.TestCase):
    def test_replica_observations_are_allowlisted_and_match_the_window(self) -> None:
        cluster = Mock()
        cluster.kube.return_value = json.dumps(dict(items=[
            dict(metadata=dict(name=role, generation=4, annotations={"test": "private"}),
                 spec=dict(replicas=int(role != "assembly"), template={"env": "private"}),
                 status=dict(observedGeneration=4, availableReplicas=int(role != "assembly"),
                             readyReplicas=int(role != "assembly"))) for role in platform.ROLES]))
        data = platform.deployments(cluster)
        self.assertNotIn("private", json.dumps(data))
        phase = dict(start="2026-01-01T00:00:00Z", end="2026-01-01T00:00:30Z")
        observed = dict(namespace="delivery", service="kube-state", timestamp=phase["start"],
                        run_id="run", deployments=data)
        packet = dict(question=dict(run_id="run"), deployments=[observed])
        delivery_checks.check_deployments(packet, phase, True)
        with self.assertRaises(ValueError):
            delivery_checks.check_deployments(packet, phase, False)
        observed["timestamp"] = phase["end"]
        with self.assertRaises(ValueError):
            delivery_checks.check_deployments(packet, phase, True)

    def test_trace_and_time_scope_apply_to_both_return_formats(self) -> None:
        window = dict(start="2026-01-01T00:00:00Z", end="2026-01-01T00:00:30Z", profile="delivery", run_id="run")
        query = dict(start=window["start"], end=window["end"], trace_id="a"*32, datasourceUid="shop-tempo")
        bridge.validate("traces-lab", "get_tempo_trace", query, window)
        for change in (dict(end="2026-01-01T00:00:31Z"), dict(trace_id="other"), dict(datasourceUid="wrong")):
            with self.assertRaises(ValueError):
                bridge.validate("traces-lab", "get_tempo_trace", dict(query, **change), window)
        span = dict(startTimeMs=1767225600000, durationMs=50, attributes={"run_id": "run"})
        trace = dict(traceId=query["trace_id"], services=[dict(spans=[dict(span, spanId="id")])])
        data = dict(traceId=trace["traceId"], datasourceUid="shop-tempo", spans=[dict(span, id="id")])
        result = dict(structuredContent=data, content=[dict(type="text", text=json.dumps(trace))])
        bridge.check_trace_response(result, query, window)
        data["spans"][0]["durationMs"] = 31000
        with self.assertRaises(ValueError):
            bridge.check_trace_response(result, query, window)

    def test_backlog_must_eventually_match_exactly_and_only_once(self) -> None:
        row = dict(id="o1", trace="t", status=202, size=8, shop=2)
        receipt = dict(order_id="o1", trace_id="t", product_calls=1, shop_id=2, item_count=8,
                       assembly_sha="v", latency_ms=30000, status="delivered")
        group = dict(rows=[row], queue=1)
        result = delivery_load.summarize("backlog", 1, group, [receipt], "v")
        self.assertEqual((result["delivered"], result["accepted"], result["queue"]), (0, 1, 1))
        for failed in ([], [receipt, receipt], [dict(receipt, trace_id="t2")], [dict(receipt, assembly_sha="x")]):
            with self.assertRaises(ValueError):
                delivery_load.summarize("backlog", 1, group, failed, "v")
        mismatch = dict(queue=0, rows=[dict(row, shop=1), dict(row, id="o2", status=422, reason="shop_missing")])
        accepted = dict(receipt, shop_id=1)
        result = delivery_load.summarize("mismatch", 1, mismatch, [accepted], "v")
        self.assertEqual(result["rejected"], 1)
        with self.assertRaises(ValueError):
            delivery_load.summarize("mismatch", 1, mismatch, [accepted, dict(receipt, order_id="o2")], "v")

    def test_missing_values_do_not_masquerade_as_zero(self) -> None:
        phase = dict(start="2026-01-01T00:00:00Z", end="2026-01-01T00:00:30Z")
        packet = dict(metrics=[dict(panel="Queue", series=[dict(metric={}, values=[
            [1767225610, "0"], [1767225615, "NaN"], [1767225620, "1"], [1767225630, "2"]])])])
        self.assertEqual(delivery_checks.points(packet, phase, "Queue"), {1767225620: 1})
        with self.assertRaises(ValueError):
            delivery_checks.points(packet, phase, "Queue", job="missing")
        packet["metrics"].append(deepcopy(packet["metrics"][0]))
        with self.assertRaises(ValueError):
            delivery_checks.points(packet, phase, "Queue")
