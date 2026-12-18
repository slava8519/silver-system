"""Gateway-owned subprocess lifetime, binding and shared MCP transport tests."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import signal
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from mcp import ClientSession, McpError, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl

from second_brain.core.api import initialize
from second_brain.gateway import api
from second_brain.mcp_server import SecondBrainMCPServer, tool_definitions
from second_brain_gateway import installation, local, wire
from second_brain_gateway.bundle import prepare
from second_brain_gateway.runtime import Runtime

from daily_harness import Stdio

ROOT = Path(__file__).resolve().parents[2]


def traced_child(params: StdioServerParameters, **kwargs: object) -> object:
    """Track only the synthetic child. Leave both stdio and the installed MCP intact."""
    assert params.command == sys.executable
    assert params.args[:3] in (["-I", "-m", "second_brain.mcp_server"], ["-s", "-m", "second_brain.mcp_server"])
    capture = (
        "import os,sys; from pathlib import Path; "
        "assert 'GATEWAY_TEST_TOKEN' not in os.environ and sys.flags.isolated; "
        f"sys.path.insert(0, {str(ROOT)!r}); "
        "Path('pid').write_text(str(os.getpid())); "
        "from second_brain.mcp_server import main; "
        "assert main()==0; Path('released').write_text(str(os.getpid()))"
    )
    params.args[:3] = ["-I", "-c", capture]
    return stdio_client(params, **kwargs)

_SERVER = """
import asyncio
from pathlib import Path
import sys
from second_brain.gateway import api
from second_brain.mcp_server import tool_definitions
from second_brain_gateway import wire, local

async def main():
    home, vault = map(Path, sys.argv[1:3])
    session, revision = sys.argv[3:5]
    tools = tool_definitions()
    async with local.LocalSession(home, vault, revision, tools, session=session) as child:
        async def invoke(name, args):
            return await child.call(name, args, lambda: None)
        def begin(channel):
            token = api.local_send(home, session, channel, 'extension')
            return lambda ok: api.local_finish(home, token, 'ok' if ok else 'error')
        def check(channel):
            api.local_check(home, session, channel, 'extension')
        await wire.serve(tools, invoke, daily=child, check_access=check, begin_access=begin)
asyncio.run(main())
"""


def get(url: str) -> dict:
    with urlopen(url, timeout=2) as response:
        return json.load(response)


async def stopped(url: str) -> None:
    async with asyncio.timeout(5):
        while True:
            try:
                await asyncio.to_thread(get, url)
            except HTTPError:
                pass
            except (URLError, OSError):
                return
            await asyncio.sleep(.05)


class LocalTransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.vault, self.home = self.base / "Бумажный архив", self.base / "Local state"
        initialize(self.vault, language="ru")
        self.tools = tool_definitions()
        self.revision = "a" * 64
        self.manifest = {
            "version": 2, "revision": self.revision, "profile": "sample", "groups": [], "sources": [],
            "local": {"modes": ["daily", "investigation"], "tools": [t["name"] for t in self.tools]},
        }
        api.publish(self.home, self.vault, self.manifest)
        self.session = api.local_open(self.home, self.revision, "daily")
        self.addCleanup(api.local_close, self.home, self.session)

    def connection(self, **kwargs: object) -> local.LocalSession:
        return local.LocalSession(self.home, self.vault, self.revision, self.tools, session=self.session, **kwargs)

    async def test_daily_opens_the_exact_pending_request_in_the_owner_browser(self) -> None:
        # Exercise the real child and owner redirect. Substitute only the OS browser handoff.
        home = self.base / "review"
        snapshot = prepare(self.vault, lang="ru")
        snapshot.install(home, self.vault, "")
        browser = """
import sys, subprocess, webbrowser
from http.client import HTTPConnection
from urllib.parse import urlsplit
from second_brain.mcp_server import main
def visit(command, **kwargs):
    url = urlsplit(command[-1] if isinstance(command, list) else command)
    assert url.hostname == "127.0.0.1" and url.path.startswith("/owner/")
    client = HTTPConnection(url.hostname, url.port, timeout=4)
    client.request("GET", url.path)
    response = client.getresponse()
    assert response.status == 303 and "HttpOnly" in response.headers["Set-Cookie"]
    response.read()
    client.close()
    with open("launches", "a") as out:
        print(url.fragment, file=out)
    return True
subprocess.run = webbrowser.open = visit
sys.exit(main())
"""

        def launch(params, **kwargs):
            self.assertIn(params.args[:3], (["-I", "-m", "second_brain.mcp_server"], ["-s", "-m", "second_brain.mcp_server"]))
            params.args[:3] = ["-I", "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r})\n" + browser]
            return stdio_client(params, **kwargs)

        async def serve(tools, invoke, **kwargs):
            result = await invoke("record_write", dict(action="create", title="Пример", type="note"))
            card = result["structuredContent"]
            args = dict(action="delete", id=card["id"], revision=card["revision"])
            reply = await invoke("record_lifecycle", args)
            detail = reply["_meta"]["second-brain/gateway"]
            self.assertEqual(detail["browser"], "opened")
            self.assertNotIn("/owner/", json.dumps(reply))
            key = detail["confirmationId"]
            fragment = "gateway?confirmation=" + key
            self.assertTrue(detail["reviewUrl"].endswith("/#" + fragment))
            self.assertEqual(reply["content"][0]["text"].count(detail["reviewUrl"]), 1)
            await invoke("record_lifecycle", args)
            self.assertEqual((home / "launches").read_text().splitlines(), [fragment])
            self.assertTrue((self.vault / card["path"]).exists())
            pending = api.status(home, self.vault)["local"]["pending"]
            self.assertEqual([(item["id"], item["approved"]) for item in pending], [(key, False)])

        with patch.object(local, "stdio_client", launch), patch.object(wire, "serve", serve), \
                patch.dict(os.environ, SECOND_BRAIN_GATEWAY_NO_BROWSER=""):
            await Runtime(home, snapshot, "daily").serve()

    async def test_sdk_roundtrip_daily_extensions_and_pause(self) -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-s", "-c", _SERVER, str(self.home), str(self.vault), self.session, self.revision],
            env={"PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "gateway")]), "PYTHONSAFEPATH": "1"},
        )
        async with asyncio.timeout(20), stdio_client(params) as streams, ClientSession(*streams) as client:
            info = await client.initialize()
            self.assertIn("vault_search", info.instructions)
            self.assertTrue(info.capabilities.prompts)
            self.assertTrue(info.capabilities.resources)
            self.assertEqual(len((await client.list_resources()).resources), 4)
            self.assertEqual(len((await client.list_resource_templates()).resourceTemplates), 5)
            self.assertEqual(len((await client.list_prompts()).prompts), 6)
            result = await client.get_prompt("project-status", {"project": "Звезда"})
            self.assertIn("Звезда", result.messages[0].content.text)
            with self.assertRaises(McpError):
                await client.get_prompt("project-status", {})
            (self.vault / "Notes" / "Example.md").write_text("one\nДва\n", encoding="utf-8")
            uri = AnyUrl("vault://file/Notes/Example.md?start=2&end=2")
            self.assertEqual((await client.read_resource(uri)).contents[0].text, "Два")
            status = api.status(self.home, self.vault)
            api.pause(self.home, self.vault, "@local", True, status["revision"])
            with self.assertRaisesRegex(McpError, "gateway_denied"):
                await client.read_resource(uri)
            with self.assertRaisesRegex(McpError, "gateway_denied"):
                await client.list_prompts()

    async def test_guest_reuses_web_without_restarting_or_closing_owner(self) -> None:
        async with self.connection(lang="en") as other:
            self.assertEqual(other.starts, 0)
            first = (await other.call("open_web", {}, Mock()))["structuredContent"]
            async with self.connection(web_port=first["port"]) as child:
                web = (await child.call("open_web", {"view": "gateway", "lang": "ru"}, Mock()))["structuredContent"]
                self.assertTrue(web["reused"])
                self.assertNotIn("portFallback", web)
                self.assertIn("?lang=ru#gateway", web["url"])
                self.assertEqual(web["origin"], first["origin"])
                url = web["origin"] + "/api/gateway"
                self.assertEqual(get(url)["profile"], "sample")
                info = await child.call("vault_overview", {"mode": "attention"}, Mock())
                self.assertEqual(info["structuredContent"]["server"]["webPort"], first["port"])
                for _ in range(20):
                    result = await child.call("vault_overview", {"mode": "brief"}, Mock())
                    self.assertFalse(result["isError"])
                again = (await child.call("open_web", {}, Mock()))["structuredContent"]
                self.assertEqual(again["port"], web["port"])
                self.assertEqual(get(url)["profile"], "sample")
                self.assertEqual((child.starts, child.catalog_reads, child.protocol), (1, 1, "2025-03-26"))
                restart = await child.call("open_web", {"restart": True}, Mock())
                self.assertTrue(restart["isError"])
            self.assertEqual(get(url)["profile"], "sample")
        await stopped(url)

    async def test_concurrent_gateways_share_fallback_and_reopen_after_owner_exit(self) -> None:
        state = self.base / "shared"
        with socket.socket() as blocker:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen()
            busy = blocker.getsockname()[1]
            snapshot = prepare(self.vault, web_port=busy)
            snapshot.install(state, self.vault, "")
            clients = [Stdio(), Stdio()]
            for client in clients:
                await client.start(self.vault, state, snapshot)
                self.addAsyncCleanup(client.close)
            replies = await asyncio.gather(*(client.invoke("open_web", {}) for client in clients))
            self.assertFalse(any(reply["isError"] for reply in replies), replies)
            panels = [reply["structuredContent"] for reply in replies]
            owner = 0 if panels[0].get("portFallback") else 1
            guest = 1 - owner
            self.assertTrue(panels[owner]["portFallback"])
            self.assertEqual(panels[owner]["requestedPort"], busy)
            self.assertNotEqual(panels[owner]["port"], busy)
            self.assertTrue(panels[guest]["reused"])
            self.assertNotIn("portFallback", panels[guest])
            self.assertEqual(panels[guest]["origin"], panels[owner]["origin"])
            url = panels[owner]["origin"] + "/api/gateway"
            self.assertTrue(get(url)["configured"])
            await clients[owner].close()
            await stopped(url)
            reopened = (await clients[guest].invoke("open_web", {}))["structuredContent"]
            self.assertTrue(reopened["portFallback"])
            self.assertTrue(get(reopened["origin"] + "/api/gateway")["configured"])
            restart = (await clients[guest].invoke("open_web", {"restart": True}))["structuredContent"]
            self.assertTrue(restart["restarted"])
            self.assertTrue(restart["portFallback"])

    async def test_same_vault_keeps_standalone_and_different_gateway_homes_separate(self) -> None:
        home = self.base / "other"
        api.publish(home, self.vault, self.manifest)
        direct = Stdio()
        await direct.start(self.vault, self.home)
        self.addAsyncCleanup(direct.close)
        standalone = (await direct.invoke("open_web", {}))["structuredContent"]
        # These bare transports have no Daily.verify to renew their grants.
        async with self.connection(web_port=standalone["port"],
                                   verify=lambda: api.local_heartbeat(self.home, self.session)) as first:
            web = (await first.call("open_web", {}, Mock()))["structuredContent"]
            self.assertTrue(web["portFallback"])
            session = api.local_open(home, self.revision, "daily")
            self.addCleanup(api.local_close, home, session)
            async with local.LocalSession(home, self.vault, self.revision, self.tools,
                                          session=session, web_port=web["port"],
                                          verify=lambda: api.local_heartbeat(home, session)) as second:
                isolated = (await second.call("open_web", {}, Mock()))["structuredContent"]
                self.assertTrue(isolated["portFallback"])
                self.assertEqual(len({standalone["origin"], web["origin"], isolated["origin"]}), 3)
            await stopped(isolated["origin"] + "/api/gateway")
            self.assertTrue(get(web["origin"] + "/api/gateway")["configured"])

    async def test_http_guard_even_before_next_watchdog_tick(self) -> None:
        async with self.connection() as child:
            web = (await child.call("open_web", {}, Mock()))["structuredContent"]
            url = web["origin"] + "/api/gateway"
            self.assertTrue(get(url)["configured"])
            original = self.vault.rename(self.base / "original")
            initialize(self.vault, language="en")
            with self.assertRaises(HTTPError) as caught:
                get(url)
            self.assertEqual(caught.exception.code, 409)
            caught.exception.close()
            self.vault.rename(self.base / "replacement")
            original.rename(self.vault)
            # Restore B before the watchdog has had any opportunity to run.
            await stopped(url)
            send = Mock()
            with self.assertRaisesRegex(ValueError, "stale_profile"):
                await child.call("open_web", {}, send)
            send.assert_not_called()

    async def test_real_gateway_client_eof_stops_the_panel(self) -> None:
        state = self.base / "independent"
        snapshot = prepare(self.vault)
        snapshot.install(state, self.vault, "")
        client = Stdio()
        await client.start(self.vault, state, snapshot)
        try:
            web = (await client.invoke("open_web", {"view": "gateway"}))["structuredContent"]
            url = web["origin"] + "/api/gateway"
            self.assertTrue(get(url)["configured"])
            idle = socket.create_connection(("127.0.0.1", web["port"]), timeout=5)
            self.addCleanup(idle.close)
            self.assertTrue(get(url)["configured"])
        finally:
            await client.close()
        self.assertEqual(client.proc.returncode, 0)
        await stopped(url)

    async def test_error_categories_do_not_change_direct_server(self) -> None:
        server = SecondBrainMCPServer(self.vault)
        self.addCleanup(server.close)
        self.assertNotIn("_meta", server.call_tool("record_write", {}))
        async with self.connection() as child:
            created = await child.call("record_write", {"action": "create", "type": "note", "title": "Анкета"}, Mock())
            edit = {"action": "edit", "id": created["structuredContent"]["id"], "revision": "b" * 64, "body": "нет"}
            for name, args, expected in (("record_write", {}, "refused"), ("record_write", edit, "conflict"),
                                         ("record_get", {"id": "missing"}, "technical")):
                error = await child.call(name, args, Mock())
                self.assertTrue(error["isError"])
                self.assertEqual(error["_meta"], {"second-brain/error": expected})

    async def test_roll_back_does_not_restore_lapsed_session(self) -> None:
        async with self.connection() as child:
            web = (await child.call("open_web", {}, Mock()))["structuredContent"]
            second = {**self.manifest, "revision": "b" * 64}
            api.publish(self.home, self.vault, second, expected=self.revision)
            api.publish(self.home, self.vault, self.manifest, expected=second["revision"])
            await stopped(web["origin"] + "/api/gateway")
            with self.assertRaisesRegex(ValueError, "stale_profile"):
                await child.call("open_web", {}, Mock())

    async def test_restricted_child_has_no_extensions(self) -> None:
        async with self.connection(restricted=True) as child:
            with self.assertRaisesRegex(ValueError, "scope"):
                await child.extension(None, Mock())
            for name in ("open_web", "read_lines", "unlisted", "record_get", "personalization_read", "personalization_manage"):
                with self.assertRaisesRegex(ValueError, "scope"):
                    await child.call(name, {}, Mock())
            self.assertEqual(child.starts, 0)
            args = {"id": "missing", "source_key": "test"}
            self.assertTrue((await child.call("record_get", args, Mock()))["isError"])
            self.assertEqual(child.starts, 1)

    async def test_drift_blocks_initial_connection_and_never_charges(self) -> None:
        tools = deepcopy(self.tools)
        tools[0]["description"] = "changed"
        async with local.LocalSession(self.home, self.vault, self.revision, tools) as child:
            send = Mock()
            with self.assertRaisesRegex(ValueError, "schema"):
                await child.call("open_web", {}, send)
            send.assert_not_called()

    async def test_real_eof_no_secret_inheritance_and_no_replay(self) -> None:
        sentinel = self.home / "pid"
        fake_package = self.home / "second_brain"
        fake_package.mkdir()
        (fake_package / "__init__.py").write_text("raise RuntimeError('shadow')", encoding="utf-8")
        with patch.dict(os.environ, GATEWAY_TEST_TOKEN="private"), patch.object(local, "stdio_client", traced_child):
            async with self.connection() as child:
                send = Mock()
                web = (await child.call("open_web", {}, send))["structuredContent"]
                pid = int(sentinel.read_text())
                os.kill(pid, signal.SIGTERM)
                await stopped(web["origin"] + "/api/gateway")
                # Socket closure and process exit can both precede delivery of stdout EOF.
                async with asyncio.timeout(5):
                    while child.connected:
                        await asyncio.sleep(.02)
                self.assertFalse((await child.call("vault_overview", {"mode": "brief"}, send))["isError"])
                self.assertNotEqual(int(sentinel.read_text()), pid)
                self.assertEqual(send.call_count, 2)
                self.assertEqual((child.starts, child.catalog_reads), (2, 2))

    async def test_eof_with_browser_preconnection_reaps_child_gracefully(self) -> None:
        with patch.object(local, "stdio_client", traced_child):
            async with self.connection() as child:
                web = (await child.call("open_web", {}, Mock()))["structuredContent"]
                pid = int((self.home / "pid").read_text())
                idle = socket.create_connection(("127.0.0.1", web["port"]), timeout=5)
                self.addCleanup(idle.close)
                self.assertEqual(get(web["origin"] + "/api/gateway")["profile"], "sample")
            await stopped(web["origin"] + "/api/gateway")
            self.assertEqual(int((self.home / "released").read_text()), pid)
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    async def test_revocation_at_capacity_cancels_only_its_worker_and_drops_queue(self) -> None:
        started = asyncio.Event()
        async def hold(*args: object) -> None:
            started.set()
            await asyncio.sleep(30)

        with patch.object(local, "stdio_client", traced_child):
            async with self.connection() as child:
                web = (await child.call("open_web", {}, Mock()))["structuredContent"]
                send = Mock()
                with patch.object(ClientSession, "call_tool", hold):
                    active = asyncio.create_task(child.call("vault_overview", {}, send))
                    await asyncio.wait_for(started.wait(), timeout=10)
                    queued = asyncio.create_task(child.call("record_write", {}, send))
                    await asyncio.sleep(0)
                    api.local_close(self.home, self.session)
                    async with asyncio.timeout(5):
                        errors = await asyncio.gather(active, queued, return_exceptions=True)
                    self.assertEqual([str(error) for error in errors], ["stale_profile", "stale_profile"])
                    send.assert_called_once_with()
            await stopped(web["origin"] + "/api/gateway")
            self.assertEqual((self.home / "released").read_text(), (self.home / "pid").read_text())

    async def test_changed_installation_refuses_restart_before_dispatch(self) -> None:
        # A non-entrypoint file changed while the first connection was being torn down.
        folder = self.base / "package"
        folder.mkdir()
        module = folder / "__init__.py"
        module.touch()
        dependency = folder / "route.py"
        dependency.write_text("version = 1")
        snapshot = self.base / "lock"
        snapshot.touch()
        with patch.object(installation.second_brain_gateway, "__file__", str(module)):
            pinned = installation.Installation(installation.builds(), snapshot)
            async with self.connection(verify_start=lambda: pinned.check(full=True)) as child:
                send = Mock()
                with patch.object(ClientSession, "call_tool", side_effect=TimeoutError()):
                    with self.assertRaisesRegex(ValueError, "timeout"):
                        await child.call("vault_overview", {}, send)
                dependency.write_text("version = 2")
                with self.assertRaisesRegex(ValueError, "stale_profile"):
                    await child.call("open_web", {}, send)
                send.assert_called_once_with()
                self.assertEqual(child.starts, 1)

    def test_idle_audit_checks_metadata_then_content_on_change_or_deadline(self) -> None:
        folder = self.base / "package"
        folder.mkdir()
        module = folder / "__init__.py"
        module.touch()
        dependency = folder / "route.py"
        dependency.write_text("version = 1")
        snapshot = self.base / "lock"
        snapshot.touch()
        with patch.object(installation.second_brain_gateway, "__file__", str(module)):
            pinned = installation.Installation(installation.builds(), snapshot)
            with patch.object(installation, "builds", wraps=installation.builds) as hashes:
                pinned.audit()
                hashes.assert_not_called()
                with patch.object(installation, "monotonic", return_value=pinned.next_full):
                    pinned.audit()
                hashes.assert_called_once()
                stamp = dependency.stat().st_mtime_ns
                replacement = folder / "update"
                replacement.write_text("version = 2")
                os.utime(replacement, ns=(stamp, stamp))
                replacement.replace(dependency)
                with self.assertRaisesRegex(ValueError, "build_mismatch"):
                    pinned.audit()

    async def test_slow_background_audit_does_not_delay_revocation(self) -> None:
        started = asyncio.Event()
        checked = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        def verify() -> None:
            loop.call_soon_threadsafe(started.set)
            release.wait(5)

        def revoked(*args: object, **kwargs: object) -> None:
            checked.set()
            raise ValueError("stale_profile")

        with patch.object(local, "AUDIT_INTERVAL", .01), patch.object(local, "HEARTBEAT", .02):
            async with self.connection(verify_idle=verify) as child:
                try:
                    async with asyncio.timeout(3):
                        await started.wait()
                        with patch.object(api, "local_root", side_effect=revoked):
                            await checked.wait()
                        with self.assertRaisesRegex(ValueError, "stale_profile"):
                            child.check()
                finally:
                    release.set()

    async def test_bounded_queue_expiry_and_cancellation_before_send(self) -> None:
        ready, release = asyncio.Event(), asyncio.Event()

        async def stall(*args: object) -> None:
            ready.set()
            await release.wait()

        async with self.connection() as child:
            with patch.object(ClientSession, "call_tool", stall), patch.object(local, "QUEUE_TIMEOUT", .05):
                active = asyncio.create_task(child.call("vault_overview", {}, Mock()))
                await asyncio.wait_for(ready.wait(), timeout=10)
                send = Mock()
                waiting = [asyncio.create_task(child.call("open_web", {}, send)) for _ in range(local.MAX_WAITING)]
                await asyncio.sleep(0)
                with self.assertRaisesRegex(ValueError, "queue_full"):
                    await child.call("open_web", {}, send)
                waiting[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiting[0]
                errors = await asyncio.gather(*waiting[1:], return_exceptions=True)
                self.assertEqual({str(e) for e in errors}, {"queue_timeout"})
                release.set()
                with self.assertRaisesRegex(ValueError, "upstream"):
                    await active
            await child.call("vault_overview", {}, Mock())
            send.assert_not_called()

    async def test_timeout_after_send_reconnects_without_replay(self) -> None:
        sent = Mock()
        async with self.connection() as child:
            async def no_response(*args: object) -> None:
                await asyncio.sleep(30)
            with patch.object(ClientSession, "call_tool", no_response), patch.object(local, "OPERATION_TIMEOUT", .02):
                with self.assertRaisesRegex(ValueError, "timeout"):
                    await child.call("record_write", {}, sent)
            self.assertFalse((await child.call("vault_overview", {"mode": "brief"}, Mock()))["isError"])
            self.assertEqual((child.starts, child.catalog_reads), (2, 2))
            sent.assert_called_once_with()
