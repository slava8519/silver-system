"""One long-lived dashboard or MCP session cannot silently change vaults."""

from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.interfaces.gateway_guard import directory_binding
from second_brain.interfaces.mcp.mcp_server import SecondBrainMCPServer
from second_brain.interfaces.web.webserver import start_background, stop_background


class SessionDirectoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")

    def replace(self):
        self.root.rename(self.root.with_name("Original"))
        storage.initialize(self.root)

    def serve(self):
        server, thread = start_background(self.root)
        self.addCleanup(stop_background, server, thread)
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        self.addCleanup(connection.close)
        return connection, server.vault_binding

    def test_dashboard_detects_replacement_during_upload_and_on_restart(self):
        connection, binding = self.serve()
        checked = Event()

        def watch_directory(path):
            identity = directory_binding(path)
            checked.set()
            return identity

        connection.putrequest("POST", "/api/inbox/file?name=work.txt")
        connection.putheader("Content-Type", "application/octet-stream")
        connection.putheader("Origin", f"http://127.0.0.1:{connection.port}")
        connection.putheader("X-Brain-Vault", binding)
        connection.putheader("Content-Length", "6")
        # Ensure the request has passed its first check. Otherwise it can
        # arrive while the folder is absent and exercise only the 404 path.
        with patch("second_brain.interfaces.web.webserver.directory_binding", watch_directory):
            connection.endheaders(b"abc")
            self.assertTrue(checked.wait(timeout=5))
            self.replace()
            connection.send(b"def")
            self.assertEqual(connection.getresponse().status, 409)
        self.assertEqual(list((self.root / "Inbox").iterdir()), [])
        connection.request("GET", "/api/workspace")
        self.assertEqual(connection.getresponse().status, 409)
        new, other = self.serve()
        self.assertNotEqual(binding, other)
        new.request("POST", "/api/inbox/text", json.dumps({"text": "first vault"}),
                    {"Content-Type": "application/json", "X-Brain-Vault": binding})
        self.assertEqual(new.getresponse().status, 409)
        self.assertEqual(list((self.root / "Inbox").iterdir()), [])

    def test_standalone_mcp_keeps_original_directory_for_tools_and_resources(self):
        for create_later in (False, True):
            with self.subTest(create_later=create_later):
                if create_later:
                    self.root = self.root.with_name("Fresh")
                server = SecondBrainMCPServer(self.root)
                self.addCleanup(server.close)
                if create_later:
                    self.assertFalse(server.call_tool("vault_check", {"action": "init"})["isError"])
                self.root.rename(self.root.with_name(self.root.name + "-old"))
                storage.initialize(self.root)
                response = server.call_tool("record_write", {"action": "create", "type": "note", "title": "Elsewhere"})
                self.assertTrue(response["isError"])
                self.assertEqual(list((self.root / "Notes").iterdir()), [])
                result = server.handle_message(json.dumps({
                    "jsonrpc": "2.0", "id": 13, "method": "resources/read", "params": {"uri": "vault://inbox/new"},
                }))
                self.assertIn("error", result)
