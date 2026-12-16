"""Cross-chat dashboard ownership on synthetic vaults."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from second_brain.core.api import initialize
from second_brain.interfaces.web import work_control
from second_brain.mcp_server import SecondBrainMCPServer

if __package__:
    from .mcp_server_fixture import _rpc
else:
    from mcp_server_fixture import _rpc


class SharedDashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.stack.enter_context(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)))
        self.root = initialize(self.home / "Vault", language="en")

    def server(self, root: Path, port: int = 0) -> SecondBrainMCPServer:
        server = SecondBrainMCPServer(root, web_port=port)
        self.stack.callback(server.close)
        return server

    def test_simultaneous_stdio_open_and_owner_crash(self) -> None:
        def open_web(process: subprocess.Popen, seq: int = 1) -> dict:
            params = {"name": "open_web", "arguments": {"view": "inbox"}}
            reply = _rpc(process, seq, "tools/call", params)["result"]
            self.assertFalse(reply["isError"], reply)
            return reply["structuredContent"]

        clients = []
        for _ in range(2):
            process = self.stack.enter_context(subprocess.Popen(
                [sys.executable, "-m", "second_brain.mcp_server", "--vault", str(self.root)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
            ))
            clients.append(process)
            _rpc(process, 0, "initialize")
        with ThreadPoolExecutor(max_workers=2) as pool:
            panels = list(pool.map(open_web, clients))
        self.assertEqual(panels[0]["url"], panels[1]["url"])
        self.assertEqual(sum(bool(p.get("reused")) for p in panels), 1)
        owner = int(bool(panels[0].get("reused")))
        clients[owner].kill()
        clients[owner].wait(timeout=5)
        if os.name == "posix":
            # A different service on the abandoned port never replies to HTTP.
            blocker = self.stack.enter_context(socket.socket())
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            blocker.bind(("127.0.0.1", panels[owner]["port"]))
            blocker.listen()
        reopened = open_web(clients[1 - owner], 2)
        self.assertNotIn("reused", reopened)
        with urlopen(reopened["url"], timeout=3) as response:
            self.assertEqual(response.status, 200)

    def test_scope_and_private_proof_survive_port_reassignment(self) -> None:
        one = self.server(self.root)
        original = one.call_tool("open_web", {})["structuredContent"]
        path = work_control.dashboard_path(self.root, None)
        stale = path.read_bytes()
        one.close()
        self.assertFalse(path.exists())
        other = initialize(self.home / "Other", language="en")
        two = self.server(other, original["port"])
        foreign = two.call_tool("open_web", {})["structuredContent"]
        self.assertEqual(original["port"], foreign["port"])
        # The old address now serves a real Second Brain, but a different vault.
        path.write_bytes(stale)
        guest = self.server(self.root, original["port"])
        info = guest.call_tool("vault_overview", {"mode": "attention"})["structuredContent"]["server"]
        self.assertFalse(info["webRunning"])
        self.assertEqual(path.read_bytes(), stale)
        panel = guest.call_tool("open_web", {})["structuredContent"]
        self.assertTrue(panel["portFallback"])
        self.assertNotEqual(panel["port"], foreign["port"])
        self.assertEqual(two.call_tool("open_web", {})["structuredContent"]["origin"], foreign["origin"])

    def test_reuse_keeps_requested_view_and_opens_browser(self) -> None:
        owner = self.server(self.root)
        first = owner.call_tool("open_web", {})["structuredContent"]
        alias = self.home / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        guest = self.server(alias)
        args = {"view": "plan", "id": "p/#", "present": True, "lang": "ru", "open_browser": True}
        expected = first["origin"] + "/?lang=ru#plan/p%2F%23?present=1"
        with patch("subprocess.run") as launch, patch("webbrowser.open") as browser:
            panel = guest.call_tool("open_web", args)["structuredContent"]
            self.assertTrue(panel["reused"])
            self.assertEqual(panel["url"], expected)
            if sys.platform == "darwin":
                private = launch.call_args.args[0][1]
                launch.assert_called_once_with(["/usr/bin/open", private], stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL, check=True, timeout=5)
            else:
                private = browser.call_args.args[0]
                browser.assert_called_once_with(private)
            self.assertTrue(private.startswith(first["origin"] + "/owner/"))
            self.assertTrue(private.endswith("?lang=ru#plan/p%2F%23?present=1"))
            self.assertNotIn(private, str(panel))
            with urlopen(private, timeout=3) as response:
                self.assertEqual(response.status, 200)
        guest.close()
        with urlopen(first["url"], timeout=3) as response:
            self.assertEqual(response.status, 200)
