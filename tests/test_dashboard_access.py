"""Owner actions require a browser launch independent of the public MCP address."""
from __future__ import annotations

from http.client import HTTPConnection
import json
import socket
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from second_brain.core import storage
from second_brain.interfaces.web import webserver, work_control
from second_brain.mcp_server import SecondBrainMCPServer


class DashboardBinding(unittest.TestCase):
    def test_loopback_startup_does_not_wait_for_reverse_dns(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = storage.initialize(Path(folder) / "Vault")
            with patch.object(socket, "getfqdn", side_effect=AssertionError("unexpected DNS lookup")):
                with webserver.server(root, port=0) as httpd:
                    self.assertGreater(httpd.server_port, 0)
                    self.assertEqual(httpd.server_name, "127.0.0.1")
                    self.assertEqual(httpd.socket.getsockname(), (httpd.server_name, httpd.server_port))


class DashboardAccess(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = storage.initialize(Path(folder.name) / "Vault")
        self.http, thread = webserver.start_background(self.root)
        self.addCleanup(webserver.stop_background, self.http, thread)
        self.host = f"127.0.0.1:{self.http.server_port}"
        self.headers = {"Origin": "http://" + self.host, "X-Brain-Vault": self.http.vault_binding}

    def request(self, target, headers=None, *, extra=(), post=False):
        client = HTTPConnection(self.host, timeout=4)
        try:
            client.putrequest("POST" if post else "GET", target)
            for name, value in [*(headers or {}).items(), *extra]:
                client.putheader(name, value)
            if post:
                client.putheader("Content-Type", "application/json")
                client.putheader("Content-Length", "2")
            client.endheaders(b"{}" if post else None)
            response = client.getresponse()
            return response.status, response.headers, response.read()
        finally:
            client.close()

    def test_busy_server_drops_excess_connection_before_spawning_a_worker(self):
        left, right = socket.socketpair()
        with left, right, patch.object(self.http, "max_connections", 0):
            self.http.process_request(left, ("127.0.0.1", 0))
            self.assertEqual(left.fileno(), -1)
            self.assertFalse(self.http.connections)
        self.assertEqual(self.request("/")[0], 200)

    def test_owner_launch_one_use_and_not_part_of_the_public_page(self):
        url = work_control.owner_url(self.http.server_port, self.http.owner.key, "?lang=en", "#gateway")
        link = urlsplit(url)
        target = link.path + "?" + link.query
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertIn(b'name="brain-vault"', body)
        self.assertIn(b'data-owner="0"', body)
        self.assertNotIn(self.http.owner.cookie.encode(), body)
        self.assertNotIn(link.path.encode(), body)
        self.assertEqual(self.request("/api/person?id=unknown&personal=1")[0], 403)
        self.assertEqual(self.request("/api/gateway", self.headers, post=True)[0], 403)
        self.assertEqual(self.request("/api/personalization/view", self.headers, post=True)[0], 403)
        status, headers, _ = self.request(target)
        self.assertEqual((status, headers["Location"]), (303, "/?lang=en"))
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertEqual(self.request(target)[0], 403)
        authorized = {**self.headers, "Cookie": headers["Set-Cookie"].split(";")[0]}
        self.assertIn(b'data-owner="1"', self.request("/", authorized)[2])
        self.assertEqual(self.request("/api/personalization/view", authorized, post=True)[0], 200)
        self.assertEqual(self.request("/api/gateway", authorized, post=True)[0], 400)

    def test_owner_grant_expires_and_cannot_move_between_servers(self):
        owner = self.http.owner
        with patch("time.time", return_value=100):
            old = urlsplit(work_control.owner_url(owner.port, owner.key)).path
        with patch("time.time", return_value=700):
            self.assertEqual(self.request(old)[0], 403)
        other = urlsplit(work_control.owner_url(owner.port + 1, owner.key)).path
        self.assertEqual(self.request(other)[0], 403)

    def test_bound_gateway_dashboard_requires_owner_for_browser_edits(self):
        self.http.gateway = Mock(restricted=False, current=lambda: True)
        self.assertEqual(self.request("/api/inbox/text", self.headers, post=True)[0], 403)
        owner = dict(self.headers, Cookie=self.http.owner.cookie)
        self.assertEqual(self.request("/api/inbox/text", owner, post=True)[0], 400)

    def test_open_browser_keeps_owner_url_out_of_mcp_and_diagnostics(self):
        with patch.object(Path, "home", return_value=self.root.parent):
            mcp = SecondBrainMCPServer(self.root)
            try:
                launcher = "subprocess.run" if sys.platform == "darwin" else "webbrowser.open"
                with patch(launcher) as launch:
                    result = mcp.call_tool("open_web", dict(view="gateway", open_browser=True))
                self.assertFalse(result["isError"], result)
                arg = launch.call_args.args[0]
                url = urlsplit(arg[-1] if isinstance(arg, list) else arg)
                self.assertTrue(url.path.startswith("/owner/"))
                self.assertEqual(url.fragment, "gateway")
                self.assertNotIn(url.path, json.dumps(result))
                self.assertNotIn(url.path, json.dumps(mcp.call_tool("vault_overview", {"mode": "attention"})))
                request = "ab" * 12
                with patch(launcher) as launch:
                    targeted = mcp.call_tool("open_web", dict(view="gateway", open_browser=True,
                                                              confirmation_id=request))
                arg = launch.call_args.args[0]
                review = urlsplit(arg[-1] if isinstance(arg, list) else arg)
                self.assertEqual(review.fragment, "gateway?confirmation=" + request)
                self.assertTrue(review.path.startswith("/owner/"))
                self.assertNotEqual(review.path, url.path)
                self.assertNotIn(review.path, json.dumps(targeted))
                self.assertEqual(targeted["structuredContent"]["url"], f"http://{url.netloc}/#{review.fragment}")
                with patch(launcher) as unexpected:
                    for invalid in (dict(view="gateway", confirmation_id=request + "&source=logs"),
                                    dict(view="gateway", confirmation_id=request, id="environment"),
                                    dict(view="inbox", confirmation_id=request)):
                        self.assertTrue(mcp.call_tool("open_web", dict(invalid, open_browser=True))["isError"])
                    unexpected.assert_not_called()
                browser = HTTPConnection(url.netloc, timeout=4)
                try:
                    browser.request("GET", url.path)
                    self.assertEqual(browser.getresponse().status, 303)
                finally:
                    browser.close()
            finally:
                mcp.close()

    def test_every_mutation_checks_origin_binding_and_duplicates(self):
        for headers, extra in [
            ({}, ()), ({"Origin": self.headers["Origin"]}, ()),
            ({"X-Brain-Vault": self.http.vault_binding}, ()),
            (self.headers, (("Host", self.host),)), (self.headers, (("Origin", self.headers["Origin"]),)),
            (self.headers, (("Sec-Fetch-Site", "cross-site"),)),
            (self.headers, (("X-Brain-Vault", self.http.vault_binding),)),
        ]:
            with self.subTest(headers=headers, extra=extra):
                self.assertEqual(self.request("/api/inbox/text", headers, extra=extra, post=True)[0], 403)
        self.assertEqual(self.request("/api/inbox/text", self.headers, post=True)[0], 400)

    def test_restricted_profile_cannot_open_an_owner_session_or_write(self):
        other, thread = webserver.start_background(self.root, binding=Mock(restricted=True, current=lambda: True))
        self.addCleanup(webserver.stop_background, other, thread)
        self.host = f"127.0.0.1:{other.server_port}"
        headers = dict(self.headers, Origin="http://" + self.host, Cookie=other.owner.cookie)
        self.assertEqual(self.request("/api/inbox/text", headers, post=True)[0], 403)
        self.assertEqual(self.request("/api/person?id=x&personal=1", headers)[0], 403)

    def test_switch_from_nested_english_route_persists_russian(self):
        self.assertIn(b'<html lang="en">', self.request("/en/")[2])
        status, headers, body = self.request("/en/?lang=ru")
        self.assertEqual(status, 200)
        self.assertIn(b'<html lang="ru">', body)
        self.assertIn(b'src="/workspace.js"', body)
        self.assertIn("=ru;", headers["Set-Cookie"])
