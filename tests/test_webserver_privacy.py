"""OwnerSession enforcement in webserver.py and write_lock recovery in planning_web.py."""

from __future__ import annotations

import hashlib
import http.client
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from second_brain.core import storage
from second_brain.interfaces.web import planning_web, webserver, work_control
from second_brain.planning.api import Planning, Schedule


class WebserverPrivacyTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")

    def _start(self, *, binding: Any = None, dashboard: work_control.Endpoint | None = None) -> webserver.VaultHTTPServer:
        httpd, thread = webserver.start_background(self.root, binding=binding)
        httpd.dashboard = dashboard
        self.addCleanup(webserver.stop_background, httpd, thread)
        return httpd

    def _get(self, httpd: webserver.VaultHTTPServer, path: str) -> tuple[int, dict[str, object]]:
        conn = http.client.HTTPConnection(f"127.0.0.1:{httpd.server_port}", timeout=5)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def _post(
        self,
        httpd: webserver.VaultHTTPServer,
        path: str,
        payload: dict[str, object],
        *,
        cookie: str | None = None,
    ) -> tuple[int, dict[str, object]]:
        host = f"127.0.0.1:{httpd.server_port}"
        headers = {
            "Content-Type": "application/json",
            "Origin": f"http://{host}",
            "X-Brain-Vault": httpd.vault_binding,
        }
        if cookie is not None:
            headers["Cookie"] = cookie
        conn = http.client.HTTPConnection(host, timeout=5)
        try:
            conn.request("POST", path, body=json.dumps(payload), headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def _redeem_owner_cookie(self, httpd: webserver.VaultHTTPServer) -> str:
        key = httpd.dashboard.key if httpd.dashboard is not None else httpd.owner.key
        url = urlsplit(work_control.owner_url(httpd.server_port, key))
        conn = http.client.HTTPConnection(f"127.0.0.1:{httpd.server_port}", timeout=5)
        try:
            conn.request("GET", url.path)
            response = conn.getresponse()
            response.read()
            self.assertEqual(response.status, 303)
            header = response.getheader("Set-Cookie") or ""
            return header.split(";", 1)[0]
        finally:
            conn.close()

    def test_gateway_backed_post_requires_owner_session(self) -> None:
        httpd = self._start(binding=Mock(restricted=False, current=lambda: True))
        status, _ = self._post(httpd, "/api/inbox/text", {"text": "Заметка"})
        self.assertEqual(status, 403)
        status, body = self._post(httpd, "/api/inbox/text", {"text": "Заметка"}, cookie=httpd.owner.cookie)
        self.assertEqual(status, 201)
        self.assertIn("path", body)

    def test_mcp_dashboard_post_requires_owner_session_except_work_stop(self) -> None:
        endpoint = work_control.Endpoint(self.root / "dashboard.web", 0)
        httpd = self._start(dashboard=endpoint)
        httpd.work_control = "instance-1"
        httpd.stop_proof = "proof-hex"
        endpoint = work_control.Endpoint(self.root / "dashboard.web", httpd.server_port, key=endpoint.key)
        httpd.dashboard = endpoint

        status, _ = self._post(httpd, "/api/inbox/text", {"text": "Без сессии"})
        self.assertEqual(status, 403)

        cookie = self._redeem_owner_cookie(httpd)
        status, body = self._post(httpd, "/api/inbox/text", {"text": "С сессией"}, cookie=cookie)
        self.assertEqual(status, 201)
        self.assertIn("path", body)

        bad_stop, _ = self._post(httpd, "/api/work/stop", {"instance": "instance-1", "proof": "wrong"})
        self.assertEqual(bad_stop, 403)
        stop_status, stop_body = self._post(httpd, "/api/work/stop", {"instance": "instance-1", "proof": "proof-hex"})
        self.assertEqual(stop_status, 200)
        self.assertEqual(stop_body, {"stopping": True})

    def test_inbox_resolve_and_people_update_require_owner_session_without_gateway(self) -> None:
        httpd = self._start()
        create_status, created = self._post(httpd, "/api/people/create", {"name": "Анна", "requestId": "p-1"})
        self.assertEqual(create_status, 201)
        get_status, person = self._get(httpd, f"/api/person?id={created['id']}")
        self.assertEqual(get_status, 200)

        status_resolve, _ = self._post(httpd, "/api/inbox/resolve", {"id": "missing", "clarification": "ok"})
        self.assertEqual(status_resolve, 403)

        status_update, _ = self._post(
            httpd,
            "/api/people/update",
            {"id": person["id"], "revision": person["revision"], "focus": "Тест"},
        )
        self.assertEqual(status_update, 403)

        status_ok, updated = self._post(
            httpd,
            "/api/people/update",
            {"id": person["id"], "revision": person["revision"], "focus": "Тест"},
            cookie=httpd.owner.cookie,
        )
        self.assertEqual(status_ok, 200)
        self.assertEqual(updated["focus"], "Тест")


class PlanningWebLockRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.direction = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.project = storage.read_record(storage.create(self.root, "project", "Маяк", direction=self.direction))
        self.planning = Planning(self.root)
        self.plan = self.planning.create_plan("План недели")
        self.task = self.planning.create_task_in_plan(
            self.plan["id"], "Проверить стенд", project=self.project["id"], request_id="t-1"
        )

    def _simulate_interrupted_forecast_tx(self) -> None:
        task_path = self.root / self.task["path"]
        before = task_path.read_bytes()
        after = before.replace(b"\n---\n", b"\nforecast: \"2026-12-29\"\n---\n", 1)
        self.assertNotEqual(before, after)
        journal_entry = [
            {
                "path": self.task["path"],
                "before": before.decode("utf-8"),
                "afterHash": hashlib.sha256(after).hexdigest(),
            }
        ]
        storage.tx_journal(self.root).write_text(json.dumps(journal_entry), encoding="utf-8")
        task_path.write_bytes(after)

    def test_mutating_planning_post_recovers_pending_transaction_before_validating_state(self) -> None:
        preview = Schedule(self.root).preview(self.task["id"], "forecast", "2026-12-20", actor="manual")
        self._simulate_interrupted_forecast_tx()
        self.assertTrue(storage.tx_journal(self.root).exists())

        seen_pending_during_view: list[bool] = []
        orig_view = Planning.view

        def spy_view(service: Planning, plan_id: str, *args: Any, **kwargs: Any) -> Any:
            seen_pending_during_view.append(storage.tx_journal(self.root).exists())
            return orig_view(service, plan_id, *args, **kwargs)

        with patch.object(Planning, "view", spy_view):
            # Preview uses a read lock and leaves pending forecast journal untouched.
            preview_res = planning_web.planning_request(
                self.root,
                "/api/plan/schedule/preview",
                {"id": self.task["id"], "planId": self.plan["id"], "field": "forecast", "value": "2026-12-21"},
                post=True,
            )
            self.assertIsNotNone(preview_res)
            self.assertEqual(seen_pending_during_view[-1], True)
            self.assertTrue(storage.tx_journal(self.root).exists())

            # Mutating POST enters core.write_lock(root) and recovers BEFORE Planning.view validates state.
            with patch.object(planning_web.core, "write_lock", wraps=planning_web.core.write_lock) as write_lock_spy:
                result = planning_web.planning_request(
                    self.root,
                    "/api/plan/schedule/apply",
                    {
                        "id": self.task["id"],
                        "planId": self.plan["id"],
                        "field": "forecast",
                        "value": "2026-12-20",
                        "revision": preview["revision"],
                    },
                    post=True,
                )
        self.assertIsNotNone(result)
        self.assertGreaterEqual(write_lock_spy.call_count, 1)
        self.assertEqual(seen_pending_during_view[-1], False)
        self.assertFalse(storage.tx_journal(self.root).exists())
        self.assertEqual(self.planning.task(self.task["id"])["forecast"], "2026-12-20")
