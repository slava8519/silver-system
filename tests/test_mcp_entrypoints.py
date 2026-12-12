from contextlib import redirect_stderr
import io
import json
import subprocess
import sys
from second_brain import mcp_server

if __package__:
    from .mcp_server_fixture import MCPServerFixture, _notify, _rpc
else:
    from mcp_server_fixture import MCPServerFixture, _notify, _rpc


class MCPEntrypointsTests(MCPServerFixture):
    def test_console_entrypoint_main_validates_vault(self):
        missing_parent = self.root.parent / "NoSuchParent" / "MissingVault"
        err = io.StringIO()
        with redirect_stderr(err):
            rc = mcp_server.main(["--vault", str(missing_parent)])
        self.assertEqual(rc, 1)
        self.assertIn("Vault directory not found", err.getvalue())

        not_a_dir = self.root.parent / "regular-file.txt"
        not_a_dir.write_text("file", encoding="utf-8")
        err2 = io.StringIO()
        with redirect_stderr(err2):
            rc2 = mcp_server.main(["--vault", str(not_a_dir)])
        self.assertEqual(rc2, 1)
        self.assertIn("not a directory", err2.getvalue())

        # A not-yet-created vault under an existing parent starts cleanly so vault_check(action="init") works.
        new_vault = self.root.parent / "FreshViaMCP"
        req = json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "vault_check", "arguments": {"action": "init", "language": "en"}},
        }) + "\n"
        out = io.StringIO()
        mcp_server.serve_stdio(new_vault, lang="en", stdin=io.StringIO(req), stdout=out)
        resp = json.loads(out.getvalue().strip())
        self.assertFalse(resp["result"]["isError"], resp)
        self.assertTrue((new_vault / "Directions").is_dir())
        self.assertTrue((new_vault / "Home.md").is_file())

    def test_security_rejections_delete_and_module_entrypoint(self):
        server = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(server.close)

        note = server.call_tool(
            "record_write",
            {"action": "create", "type": "note", "title": "Ephemeral", "body": "To be deleted."},
        )["structuredContent"]
        # read_lines rejects path traversal and internal index paths.
        for bad_path in ("../secret.md", ".second-brain/unified.sqlite3", "Settings/Owner.md"):
            err = server.call_tool("read_lines", {"path": bad_path, "start": 1, "end": 5})
            self.assertTrue(err["isError"], bad_path)

        # record_lifecycle delete dry_run + actual delete.
        del_dry = server.call_tool(
            "record_lifecycle",
            {"action": "delete", "id": note["id"], "revision": note["revision"], "dry_run": True},
        )
        self.assertFalse(del_dry["isError"])
        self.assertTrue(del_dry["structuredContent"]["dryRun"])
        del_ok = server.call_tool(
            "record_lifecycle",
            {"action": "delete", "id": note["id"], "revision": note["revision"]},
        )
        self.assertFalse(del_ok["isError"])
        self.assertFalse(del_ok["structuredContent"]["dryRun"])
        self.assertFalse((self.root / note["path"]).exists())

        # Direct python -m second_brain.mcp_server entrypoint (used by second-brain-mcp script).
        proc = subprocess.Popen(
            [sys.executable, "-m", "second_brain.mcp_server", "--vault", str(self.root), "--lang", "en"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            init_res = _rpc(proc, 1, "initialize", {"protocolVersion": "2024-11-05"})
            self.assertEqual(init_res["result"]["protocolVersion"], "2024-11-05")
            _notify(proc, "notifications/initialized")
            ping_res = _rpc(proc, 2, "ping")
            self.assertEqual(ping_res["result"], {})
            proc.stdin.close()
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(proc.stderr.read(), "")
        finally:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            proc.stdout.close()
            proc.stderr.close()
