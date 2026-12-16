"""Integration checks for independent gateway sessions and the vault-scoped web control."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.client import HTTPConnection
from pathlib import Path
from threading import Barrier, Thread
from types import SimpleNamespace
from typing import Any
from unittest import TestCase
from unittest.mock import patch

from second_brain.core.api import ConflictError, initialize
from second_brain.gateway import api
from second_brain.interfaces.web.webserver import server

REV = "a" * 64
TOOL = "lookup"
DIGEST = "9" * 64


def manifest(revision: str = REV, **limits: int) -> dict[str, Any]:
    group = {"id": "grafana", "concurrency": 2, "perMinute": 20, "unitsPerMinute": 250, **limits}
    rule = {"name": TOOL, "cost": 5, "timeout": 10, "maxWindow": 600, "maxRows": 50}
    return {
        "profile": "training", "revision": revision, "groups": [group],
        "sources": [{"id": name, "group": "grafana", "tools": [dict(rule)]} for name in ("logs", "metrics")],
    }


class GatewayLedgerTests(TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.home = base / "Private #1"
        self.root = base / "Стенд"
        self.root.mkdir()
        self.epoch = 1800000000.0
        clock = SimpleNamespace(time=lambda: self.epoch)
        for module in ("dashboard", "ledger"):
            patched = patch(f"second_brain.gateway.{module}.time", clock)
            patched.start()
            self.addCleanup(patched.stop)

    def state(self) -> dict[str, Any]:
        return api.status(self.home, self.root)

    def reserve(self, fingerprint: str = DIGEST, source: str = "logs", revision: str = REV) -> str:
        return api.reserve(self.home, revision, source, TOOL, fingerprint)

    def test_only_explicit_binding_can_read_or_control_the_gateway(self) -> None:
        self.assertEqual(self.state(), {"configured": False})
        self.assertFalse(self.home.exists())
        with self.assertRaisesRegex(ValueError, "gateway_home_inside_vault"):
            api.publish(self.root / "private", self.root, manifest())
        api.publish(self.home, self.root, manifest())
        if os.name == "posix":
            self.assertEqual((self.home / "gateway.sqlite3").stat().st_mode & 0o077, 0)
        another = self.root.with_name("Other")
        another.mkdir()
        self.assertEqual(api.status(self.home, another), {"configured": False})
        with self.assertRaisesRegex(ValueError, "different_vault"):
            api.publish(self.home, another, manifest())
        with self.assertRaises(ConflictError):
            api.pause(self.home, another, "logs", True, self.state()["revision"])
        self.root.rename(self.root.with_name("Archived"))
        self.root.mkdir()
        self.assertEqual(self.state(), {"configured": False})

    def test_ledger_symlink_is_rejected(self) -> None:
        api.publish(self.home, self.root, manifest())
        private = self.home / "gateway.sqlite3"
        actual = private.rename(self.home / "moved")
        private.symlink_to(actual)
        with self.assertRaises(PermissionError):
            self.state()
        with self.assertRaises(PermissionError):
            self.reserve()

    def test_legacy_binding_requires_activation_for_the_original_vault(self) -> None:
        api.publish(self.home, self.root, manifest(), expected="")
        control = api.pause(self.home, self.root, "logs", True, self.state()["revision"])
        db = sqlite3.connect(self.home / "gateway.sqlite3")
        try:
            db.execute("DROP TABLE vault_binding")
        finally:
            db.close()
        self.assertEqual(self.state(), {"configured": False})
        report = api.status(self.home, self.root, include_active=True)
        self.assertTrue(report["bindingRequired"])
        self.assertEqual(report["active"], REV)
        self.assertNotIn(str(self.root), json.dumps(report, ensure_ascii=False))
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.active_revision(self.home)
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            self.reserve()
        with self.assertRaises(ConflictError):
            api.pause(self.home, self.root, "logs", False, control["revision"])
        other = self.root.with_name("another")
        other.mkdir()
        self.assertEqual(api.status(self.home, other, include_active=True), {"configured": False})
        with self.assertRaisesRegex(ValueError, "different_vault"):
            api.publish(self.home, other, manifest(), expected=REV)
        api.publish(self.home, self.root, manifest(), expected=report["active"])
        self.assertEqual(api.active_revision(self.home), REV)
        self.assertEqual(self.state()["revision"], control["revision"])
        self.assertNotIn("bindingRequired", api.status(self.home, self.root, include_active=True))
        with self.assertRaisesRegex(ValueError, "paused"):
            self.reserve()

    def test_activation_path_must_still_resolve_to_the_same_directory(self) -> None:
        link = self.root.with_name("active")
        link.symlink_to(self.root, target_is_directory=True)
        api.publish(self.home, link, manifest())
        (self.root / "example.md").write_text("Edited", encoding="utf-8")
        api.finish(self.home, self.reserve(), "ok")
        link.unlink()
        with self.assertRaisesRegex(ValueError, "^stale_profile$"):
            self.reserve()
        other = self.root.with_name("another")
        other.mkdir()
        link.symlink_to(other, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "^stale_profile$"):
            api.active_revision(self.home)
        with self.assertRaisesRegex(ValueError, "^stale_profile$"):
            self.reserve()
        self.assertEqual(api.status(self.home, link, include_active=True), {"configured": False})

    def test_manifest_validation_rejects_nonpublic_fields_duplicates_and_invalid_sizes(self) -> None:
        cases = []
        for field, value in [("cost", True), ("maxRows", 100001), ("timeout", 121), ("name", "a" * 57)]:
            data = manifest()
            data["sources"][0]["tools"][0][field] = value
            cases.append(data)
        for key in ("groups", "sources"):
            data = manifest()
            data[key].append(deepcopy(data[key][0]))
            cases.append(data)
        cases.append({**manifest(), "url": "https://not-public.invalid/"})
        cases.append(manifest(perMinute=0))
        for data in cases:
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "invalid_manifest"):
                api.publish(self.home, self.root, data)
        self.assertFalse(self.home.exists())

    def test_activation_cas_keeps_limits_pause_flags_and_invalidates_old_process(self) -> None:
        self.assertEqual(api.active_revision(self.home), "")
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            api.publish(self.home, self.root, manifest(), expected=REV)
        api.publish(self.home, self.root, manifest(), expected="")
        control = self.state()["revision"]
        token = self.reserve()
        paused = api.pause(self.home, self.root, "logs", True, control)
        self.assertNotEqual(paused["revision"], control)
        self.assertEqual(api.active_revision(self.home), REV)
        with self.assertRaisesRegex(ValueError, "paused"):
            self.reserve()
        api.finish(self.home, token, "ok")
        api.publish(self.home, self.root, manifest(), expected=REV)
        self.assertEqual(self.state()["revision"], paused["revision"])
        with self.assertRaisesRegex(ValueError, "revision_reused"):
            api.publish(self.home, self.root, manifest(perMinute=3))
        new = "b" * 64
        api.publish(self.home, self.root, manifest(new, perMinute=1), expected=REV)
        self.assertEqual(api.active_revision(self.home), new)
        self.assertTrue(self.state()["sources"][0]["paused"])
        for expected in ("", REV):
            with self.assertRaisesRegex(ValueError, "stale_profile"):
                api.publish(self.home, self.root, manifest(), expected=expected)
        with self.assertRaises(ConflictError):
            api.pause(self.home, self.root, "logs", False, paused["revision"])
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            self.reserve()
        with self.assertRaisesRegex(ValueError, "rate"):
            self.reserve(source="metrics", revision=new)
        self.epoch += 60
        self.reserve(source="metrics", revision=new)

    def test_simultaneous_clients_share_capacity_before_forwarding(self) -> None:
        api.publish(self.home, self.root, manifest())
        clients = 12
        ready = Barrier(clients)

        def compete(seq: int) -> str:
            ready.wait(timeout=10)
            try:
                return self.reserve(f"{seq:064x}", ("metrics", "logs")[seq % 2])
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=clients) as workers:
            results = list(workers.map(compete, range(clients)))
        self.assertEqual(results.count("concurrency"), clients - 2)
        group, = self.state()["groups"]
        self.assertEqual((group["active"], group["calls"], group["units"]), (2, 2, 10))
        self.assertEqual(sum(row["denied"] for row in self.state()["sources"]), clients - 2)

    def test_weight_is_spent_even_on_error_and_window_is_sliding(self) -> None:
        api.publish(self.home, self.root, manifest(unitsPerMinute=10))
        api.finish(self.home, self.reserve(), "ok")
        self.epoch += 20
        api.finish(self.home, self.reserve(source="metrics"), "error")
        self.epoch += 39.9
        with self.assertRaisesRegex(ValueError, "budget"):
            self.reserve()
        self.epoch += 0.1
        self.reserve()
        group, = self.state()["groups"]
        self.assertEqual((group["active"], group["calls"], group["units"]), (1, 2, 10))

    def test_inflight_deduplication_retry_cutoff_and_resource_cooldown(self) -> None:
        api.publish(self.home, self.root, manifest())
        first = self.reserve()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.reserve()
        api.finish(self.home, first, "error")
        api.finish(self.home, first, "error")
        api.finish(self.home, self.reserve(), "error")
        with self.assertRaisesRegex(ValueError, "retry_limit"):
            self.reserve()
        api.finish(self.home, self.reserve("e" * 64), "error")
        for source in self.state()["sources"]:
            self.assertEqual(source["cooldown"], 60)
            with self.assertRaisesRegex(ValueError, "cooldown"):
                self.reserve(source=source["id"])
        self.assertEqual(self.state()["sources"][0]["errors"], 3)
        self.epoch += 60
        self.reserve()

    def test_timeout_and_abandoned_session_keep_slots_until_grace_expires(self) -> None:
        api.publish(self.home, self.root, manifest())
        late = self.reserve()
        api.finish(self.home, self.reserve(source="metrics"), "timeout")
        self.epoch += 11
        self.assertEqual(self.state()["groups"][0]["active"], 2)
        api.finish(self.home, late, "ok")
        with self.assertRaisesRegex(ValueError, "concurrency"):
            self.reserve("e" * 64)
        self.assertEqual([row["errors"] for row in self.state()["sources"]], [1, 1])
        self.epoch += 29
        self.assertEqual(self.state()["groups"][0]["active"], 0)
        self.reserve()

    def test_no_arguments_or_arbitrary_diagnostics_in_ledger_or_response(self) -> None:
        api.publish(self.home, self.root, manifest())
        private = "private-example-do-not-log"
        with self.assertRaisesRegex(ValueError, "invalid_fingerprint"):
            self.reserve(private)
        with self.assertRaisesRegex(ValueError, "unknown_tool"):
            api.reserve(self.home, REV, "logs", private, DIGEST)
        api.reject(self.home, REV, private, TOOL, "query")
        api.reject(self.home, REV, "logs", private, "schema")
        for _ in range(35):
            api.reject(self.home, REV, "logs", TOOL, private)
        api.finish(self.home, self.reserve(), "error", private)
        snapshot = self.state()
        self.assertEqual(snapshot["sources"][0]["denied"], 35)
        self.assertEqual(len(snapshot["events"]), 30)
        self.assertEqual({row["reason"] for row in snapshot["events"]}, {"policy", "upstream"})
        for value in (private, DIGEST, REV):
            self.assertNotIn(value, json.dumps(snapshot))
        self.assertNotIn(private.encode(), (self.home / "gateway.sqlite3").read_bytes())
        self.epoch += 86401
        self.assertFalse(self.state()["events"])
        self.assertEqual(self.state()["sources"][0]["denied"], 0)

    def test_dashboard_scoped_to_server_vault_and_revision(self) -> None:
        initialize(self.root)
        env = patch.dict(os.environ, SECOND_BRAIN_GATEWAY_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        httpd = server(self.root, 0)
        worker = Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def request(data: dict[str, Any] | None = None, expected: int = 200) -> dict[str, Any]:
            client = HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            try:
                client.request("GET" if data is None else "POST", "/api/gateway",
                               body=None if data is None else json.dumps(data),
                               headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{httpd.server_port}",
                                        "X-Brain-Vault": httpd.vault_binding, "Cookie": httpd.owner.cookie, "X-Brain-Language": "en"})
                response = client.getresponse()
                result = json.load(response)
                self.assertEqual(response.status, expected, result)
                return result
            finally:
                client.close()

        self.assertEqual(request(), {"configured": False})
        api.publish(self.home, self.root, manifest())
        data = {"source": "logs", "paused": True, "revision": request()["revision"]}
        request({**data, "paused": 1}, 400)
        request({**data, "home": str(self.home)}, 400)
        paused = request(data)
        self.assertTrue(paused["sources"][0]["paused"])
        self.assertIn("Refresh", request(data, 409)["error"])
        resumed = request({**data, "paused": False, "revision": paused["revision"]})
        self.assertFalse(resumed["sources"][0]["paused"])
        self.reserve()
