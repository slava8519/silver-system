"""Loopback delivery flow, with the two storage clients replaced in Python."""
from __future__ import annotations

from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

from lab.analyst.delivery_app import delivery, service, telemetry
from lab.analyst.project import create_delivery

ORDER = {"order_id": "M-1", "shop_id": 1, "items": list(range(1, 9))}
SHA = "8" * 40


class DeliveryFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.env = patch.dict(os.environ, {"SERVICE_SHA": SHA, "RUN_ID": "loopback", "SHOP_MISSING": "0",
                                           "LOKI_URL": "", "TRACE_URL": ""})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.apps: dict[str, service.Service] = {}
        self.ports: dict[str, int] = {}
        self.stream, self.storage = Mock(), Mock()
        self.stream.receipt.return_value = None
        self.stream.publish.side_effect = lambda order: order
        self.stream.depth.return_value = 0
        self.events = Mock()
        with patch.object(service, "Orders", return_value=self.stream), patch.object(
                service, "Deliveries", return_value=self.storage):
            for role in (*service.ROUTES, "assembly"):
                t = telemetry.Telemetry(role)
                t.exporters.append(self.events)
                app = self.apps[role] = service.Service(role, t)
                handler = type("Endpoint", (service.Handler,), {"app": app})
                server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
                thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
                thread.start()
                self.addCleanup(server.server_close)
                self.addCleanup(thread.join, 2)
                self.addCleanup(server.shutdown)
                self.ports[role] = server.server_port
        self.events.target = "test"
        self.events.dropped = 0

        def local(role: str, port: int, timeout: int) -> HTTPConnection:
            self.assertEqual(port, 8080)
            return HTTPConnection("127.0.0.1", self.ports[role], timeout=timeout)

        route = patch.object(service.http.client, "HTTPConnection", side_effect=local)
        route.start()
        self.addCleanup(route.stop)

    def request(self, role: str, path: str, order: dict | None = None) -> tuple[int, dict]:
        conn = HTTPConnection("127.0.0.1", self.ports[role], timeout=3)
        try:
            if order is not None:
                conn.request("POST", path, json.dumps(order))
            else:
                conn.request("GET", path)
            response = conn.getresponse()
            raw = response.read()
            return response.status, {"metrics": raw.decode()} if path == "/metrics" else json.loads(raw)
        finally:
            conn.close()

    def test_trace_crosses_the_pending_interval_and_one_database_commit(self) -> None:
        status, accepted = self.request("master-api", "/orders", ORDER)
        self.assertEqual(status, 202)
        self.assertRegex(accepted["trace_id"], "^[a-f0-9]{32}$")
        self.storage.fetch.return_value = None
        self.assertEqual(self.request("courier", "/orders/M-1")[0], 404)
        queue_item = self.stream.publish.call_args.args[0]
        self.stream.depth.return_value = 1
        self.assertRegex(self.request("master-api", "/metrics")[1]["metrics"], r"delivery_queue_depth\{[^}]+\} 1")
        self.storage.commit.side_effect = lambda order: (dict(order, latency_ms=80.5, status="delivered"), False)
        self.apps["assembly"].assemble(queue_item)
        self.storage.commit.assert_called_once()
        delivered = self.storage.commit.call_args.args[0]
        self.assertEqual(delivered["product_calls"], 1)
        self.assertEqual(delivered["assembly_sha"], SHA)
        self.assertGreaterEqual(delivered["queue_ms"], 0)
        self.storage.fetch.return_value = delivered
        self.assertEqual(self.request("courier", "/orders/M-1"), (200, delivered))
        events = [entry.args[0] for entry in self.events.enqueue.call_args_list]
        self.assertEqual({e["trace_id"] for e in events}, {accepted["trace_id"]})
        self.assertEqual({e["service"] for e in events}, set(self.apps))
        self.assertEqual(len(events), 8)
        by_id = {e["span_id"]: e for e in events}
        path = []
        current = next(e for e in events if e["operation"] == "INSERT deliveries")
        while current:
            path.append(current["operation"])
            current = by_id.get(current["parent_span_id"])
        self.assertEqual(path, ["INSERT deliveries", "POST /deliver", "orders consume", "orders publish",
                                "POST /orders"])

    def test_accepted_orders_are_idempotent_and_protected_against_reuse(self) -> None:
        status, accepted = self.request("master-api", "/orders", ORDER)
        self.stream.receipt.return_value = self.stream.publish.call_args.args[0]
        self.assertEqual((status, accepted), self.request("master-api", "/orders", ORDER))
        code, conflict = self.request("master-api", "/orders", dict(ORDER, items=[1]))
        self.assertEqual((code, conflict["reason"]), (409, "order_conflict"))
        self.stream.publish.assert_called_once()

    def test_rollout_changes_assembly_requests_without_changing_picked_items(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            repo = Path(work) / "shop"
            refs = create_delivery(repo)
            self.assertEqual(len(set(refs.values())), 3)
            self.storage.commit.side_effect = lambda order: (dict(order, latency_ms=51.2, status="delivered"), False)
            for label, count in (("A", 1), ("B", 8)):
                source = subprocess.check_output(["git", "show", refs[label] + ":assembly.py"], cwd=repo,
                                                 timeout=5, env={"PATH": os.environ["PATH"]})
                path = Path(work) / f"{label}.py"
                path.write_bytes(source)
                self.assertIn("fetch(", source.decode().splitlines()[7])
                lookup = runpy.run_path(str(path))["picking_list"]
                order = dict(ORDER, order_id=label)
                self.assertEqual(self.request("master-api", "/orders", order)[0], 202)
                self.events.reset_mock()
                app = self.apps["assembly"]
                with patch.object(service, "picking_list", lookup), patch.object(app, "sha", refs[label]):
                    app.assemble(self.stream.publish.call_args.args[0])
                requests = [row.args[0] for row in self.events.enqueue.call_args_list
                            if row.args[0]["service"] == "products"]
                self.assertEqual(len(requests), count)
                handoff = self.storage.commit.call_args.args[0]
                self.assertEqual(handoff["items"], ORDER["items"])
                self.assertEqual(handoff["product_calls"], count)
                self.assertEqual(handoff["assembly_sha"], refs[label])

    def test_missing_shop_is_a_business_failure_before_publish(self) -> None:
        self.apps["shops"].missing = 2
        status, failure = self.request("master-api", "/orders", dict(ORDER, shop_id=2))
        self.assertEqual((status, failure["reason"], failure["order_id"]), (422, "shop_missing", "M-1"))
        self.assertEqual({call.args[0]["trace_id"] for call in self.events.enqueue.call_args_list},
                         {failure["trace_id"]})
        self.stream.publish.assert_not_called()
        self.assertEqual(self.request("master-api", "/orders", ORDER)[0], 202)
        self.stream.publish.assert_called_once()

    def test_invalid_orders_do_not_access_any_backend(self) -> None:
        for bad in (dict(shop_id=True), dict(items=[]), dict(order_id="one/two"), dict(items=[False])):
            self.assertEqual(self.request("master-api", "/orders", dict(ORDER, **bad))[0], 400)
        self.assertEqual(self.request("shops", "/orders", ORDER)[0], 404)
        self.assertFalse(self.events.enqueue.called or self.stream.receipt.called)

    def test_downstream_unavailability_leaves_pending_message_without_ack(self) -> None:
        self.request("master-api", "/orders", ORDER)
        queue_item = self.stream.publish.call_args.args[0]
        self.storage.commit.side_effect = OSError("down")
        self.stream.deliveries.return_value = [("1-0", queue_item)]
        app = self.apps["assembly"]
        with patch.object(app.stop, "wait", side_effect=lambda _: app.stop.set()), patch("builtins.print"):
            app.consume()
        self.stream.complete.assert_not_called()
        self.storage.commit.assert_called_once()
        self.assertEqual(self.events.enqueue.call_args.args[0]["status"], 503)
        self.storage.ping.side_effect = OSError("down")
        self.assertEqual(self.request("courier", "/ready")[0], 503)

    def test_recover_unacknowledged_entry_then_commit_and_delete(self) -> None:
        stream = delivery.Orders.__new__(delivery.Orders)
        stream.client = client = Mock()
        stream.consumer = "new-pod"
        client.xautoclaim.return_value = ["0-0", [("2-0", {"order": json.dumps(ORDER)})], []]
        self.assertEqual(next(stream.deliveries()), ("2-0", ORDER))
        client.xreadgroup.assert_not_called()
        client.pipeline.assert_not_called()
        transaction = client.pipeline.return_value = MagicMock()
        stream.complete("2-0")
        client.pipeline.assert_called_once_with(transaction=True)
        batch = transaction.__enter__.return_value
        batch.xack.assert_called_once_with(delivery.STREAM, delivery.GROUP, "2-0")
        batch.xdel.assert_called_once_with(delivery.STREAM, "2-0")
        batch.execute.assert_called_once_with()

    def test_conflicting_submission_during_publish_cannot_replace_the_original_receipt(self) -> None:
        self.stream.publish.side_effect = lambda order: dict(order, items=[42])
        code, conflict = self.request("master-api", "/orders", ORDER)
        self.assertEqual((code, conflict["reason"]), (409, "order_conflict"))

    def test_replayed_handoff_returns_the_committed_receipt_and_rejects_another_trace(self) -> None:
        order = dict(service.parse(ORDER, "master-api"), assembly_sha=SHA, queue_ms=0, product_calls=1)
        db = delivery.Deliveries()
        first = dict(order_id=ORDER["order_id"], trace_id=order["trace_id"], latency_ms=51.2)
        connection = MagicMock()
        conn = connection.__enter__.return_value
        conn.execute.return_value.fetchone.side_effect = [[first], None, [first], None, [first]]
        with patch.object(db, "connect", return_value=connection):
            self.assertEqual(db.commit(order), (first, False))
            self.assertIn("ON CONFLICT (order_id) DO NOTHING RETURNING payload", conn.execute.call_args.args[0])
            self.assertEqual(db.commit(order), (first, True))
            with self.assertRaisesRegex(ValueError, "different trace"):
                db.commit(dict(order, trace_id="different"))

    def test_lost_ack_records_two_requests_but_one_completion(self) -> None:
        order = dict(service.parse(ORDER, "master-api"), assembly_sha=SHA, queue_ms=0, product_calls=1,
                     parent_id="a" * 16)
        first = dict(order_id=ORDER["order_id"], trace_id=order["trace_id"], latency_ms=51.2,
                     assembly_sha=SHA, status="delivered")
        self.storage.commit.side_effect = [(first, False), (first, True)]
        for _ in range(2):
            self.assertEqual(self.request("courier", "/deliver", order), (200, first))
        events = [entry.args[0] for entry in self.events.enqueue.call_args_list
                  if entry.args[0]["operation"] == "POST /deliver"]
        self.assertEqual([e["replay"] for e in events], [False, True])
        self.assertEqual([e.get("latency_ms") for e in events], [51.2, None])
        metrics = self.request("courier", "/metrics")[1]["metrics"]
        self.assertRegex(metrics, r"delivery_completion_seconds_count\{[^}]+\} 1\n")
        self.assertRegex(metrics, r"delivery_unique_total\{[^}]+\} 1\n")
