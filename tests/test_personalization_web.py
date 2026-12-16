"""Owner-only HTTP API on temporary loopback vaults."""
from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import uuid

from personalization_fixture import assert_case, cases
from second_brain.core import storage
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.personalization import api


class OwnerPanelTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = storage.initialize(Path(folder.name) / "Test")
        self.http, thread = start_background(self.root)
        self.addCleanup(stop_background, self.http, thread)
        self.rule = dict(action="save", operation="arrivals", scope="vault", key="arrivals.basis", value="meeting_first")

    def request(self, endpoint, data=None, expected=200, *, method="POST", origin=True, binding=True, server=None):
        host = server or self.http
        client = HTTPConnection("127.0.0.1", host.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json", "Cookie": host.owner.cookie}
            if origin:
                headers["Origin"] = f"http://127.0.0.1:{host.server_port}" if origin is True else origin
            if binding:
                headers["X-Brain-Vault"] = host.vault_binding
            client.request(method, "/api/personalization/" + endpoint, json.dumps(data or {}), headers)
            response = client.getresponse()
            result = json.load(response)
            self.assertEqual(response.status, expected, (endpoint, result))
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            return result
        finally:
            client.close()

    def preview(self, payload):
        request = {"payload": payload, "revision": self.request("view")["revision"]}
        return dict(request, token=self.request("preview", request)["token"])

    def test_scoped_http_oracle(self):
        for case, payload, expected in cases(self.root):
            with self.subTest(case=case):
                assert_case(self, self.request("resolve", payload), expected)

    def test_origin_vault_preview_one_use_and_revision_are_all_required(self):
        for headers in ({"origin": False}, {"origin": "http://example.test"}, {"origin": "null"},
                        {"binding": False}, {"method": "GET"}):
            self.request("view", expected=403, **headers)
        restricted, thread = start_background(self.root, binding=Mock(restricted=True, current=lambda: True))
        self.addCleanup(stop_background, restricted, thread)
        for endpoint in ("view", "resolve", "proposals", "preview", "apply"):
            self.request(endpoint, expected=403, server=restricted)
        view = self.request("view")
        self.assertFalse(view["enabled"])
        self.request("apply", self.rule, 400)
        self.request("preview", dict(payload=dict(self.rule, approved=True), revision=view["revision"]), 400)
        self.request("resolve", dict(action="receipt", request_id=str(uuid.uuid4())), 400)
        request = self.preview(self.rule)
        self.request("apply", dict(request, payload=dict(self.rule, value="both")), 409)
        self.request("apply", request, 409)
        with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=0):
            expired = self.preview(self.rule)
        with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=301):
            self.request("apply", expired, 409)
        request = self.preview(self.rule)
        alternate, thread = start_background(self.root)
        self.addCleanup(stop_background, alternate, thread)
        self.request("apply", request, 409, server=alternate)
        other = self.preview(self.rule)
        self.assertEqual(self.request("view"), view)
        self.assertEqual(self.request("apply", request)["status"], "active")
        self.assertEqual(self.request("apply", request, 409)["error"], "review_required")
        self.assertEqual(self.request("apply", other, 409)["error"], "stale_revision")
        items = self.request("view")["items"]
        self.assertEqual(len(items), 1)
        pending = self.preview(dict(action="pause", id=items[0]["id"]))
        forget = self.preview(dict(action="forget", id=items[0]["id"]))
        self.assertEqual(self.request("apply", forget)["status"], "forgotten")
        self.assertEqual(self.request("apply", pending, 409)["error"], "review_required")
        self.assertEqual(self.request("view")["items"], [])

    def test_chat_suggestion_projection_and_scope_edit_without_inbox_files(self):
        area = storage.read_record(storage.create(self.root, "direction", "IT"))["id"]
        inbox = tuple((self.root / "Inbox").iterdir())
        self.request("apply", self.preview(dict(action="configure", enabled=True, proposals=True, learning=False)))
        rule = dict(self.rule, audience="owner", action="preview")
        version = api.read(self.root, rule)["revision"]
        proposal = api.propose(self.root, dict(rule, action="propose", revision=version, request_id=str(uuid.uuid4())))
        group = self.request("proposals")
        self.assertEqual([item["id"] for item in group["items"]], [proposal["id"]])
        self.assertNotIn("signals", group)
        self.request("apply", self.preview(dict(self.rule, id=proposal["id"], scope="direction", scope_id=area)))
        self.assertEqual(self.request("proposals")["items"], [])
        query = dict(action="resolve", operation="arrivals", audience="owner")
        self.assertEqual(self.request("resolve", query)["selected"], [])
        self.assertEqual(self.request("resolve", dict(query, direction_id=area))["selected"][0]["value"], "meeting_first")
        self.assertEqual(tuple((self.root / "Inbox").iterdir()), inbox)
