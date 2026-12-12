from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from lab.analyst import bridge, connections, runtime


def rpc_call(name: str, **args: object) -> dict:
    return {"method": "tools/call", "params": {"name": name, "arguments": args}, "id": 2}


class RuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        pending = patch.object(runtime, "BASE", self.root)
        pending.start()
        self.addCleanup(pending.stop)
        self.lab = runtime.Lab("sample", create=True)

    def test_scoped_cleanup_and_interruption(self) -> None:
        sentinel = self.root / "other"
        sentinel.mkdir()
        (sentinel / "keep").touch()
        with self.assertRaises(ValueError):
            runtime.Lab("other", create=True)
        for name in ("", "a" * 32, "../other", "x/y", "--help", "..", "1"):
            with self.assertRaises(ValueError):
                runtime.Lab(name, create=True)
        (self.root / "linked").symlink_to(sentinel)
        with self.assertRaises(ValueError):
            runtime.Lab("linked")
        with runtime.lock("sample"):
            with self.assertRaises(RuntimeError):
                with runtime.lock("sample"):
                    self.fail("unlocked")
        with patch.object(runtime, "execute", return_value=""), patch.object(self.lab, "dc") as compose:
            self.lab.down(False)
            compose.assert_called_with("down")
            self.assertTrue(self.lab.state.is_file())
            compose.side_effect = RuntimeError("compose down failed")
            with self.assertRaises(RuntimeError):
                self.lab.down(True)
            self.assertTrue(self.lab.state.is_file())
            compose.side_effect = None
            self.lab.down(True)
            compose.assert_called_with("down", "--volumes")
        self.assertFalse(self.lab.path.exists())
        self.assertTrue((sentinel / "keep").exists())

    def test_config_pins_state_and_refuses_mismatch(self) -> None:
        self.assertEqual(len(set(self.lab.data["ports"].values())), len(runtime.PORTS))
        reopened = runtime.Lab("sample")
        self.assertEqual(reopened.data, self.lab.data)
        with patch.dict(os.environ, {"GITEA_PORT": "3"}):
            with self.assertRaises(ValueError):
                self.lab.configure()
        self.lab.data["project"] = "alien"
        self.lab.save()
        with self.assertRaises(ValueError):
            runtime.Lab("sample")

    def test_export_contains_no_tokens_and_starts_without_privileged_mounts(self) -> None:
        with patch("shutil.which", return_value="/usr/local/bin/docker"):
            connections.export_profile(self.lab)
        exported = runtime.read(self.lab.path / "mcp.json")
        self.assertEqual(set(exported["mcpServers"]), set(bridge.TOOLS))
        secrets = self.lab.path / "secrets"
        secrets.mkdir()
        for source in bridge.LIMITS:
            (secrets / source.split("-")[0]).write_text("only-a-test")
            args, env = bridge.upstream(self.lab, source)
            self.assertIn("only-a-test", env.values())
            self.assertNotIn("only-a-test", str(args))
            self.assertIn("--read-only", args)
            self.assertNotIn("-v", args)
        self.assertNotIn("only-a-test", json.dumps(exported))

    def test_only_allowlisted_tools_and_fixed_organization(self) -> None:
        for source, name, args in (
            ("second-brain", "record_write", {}),
            ("second-brain", "plan_read", {"action": "summary"}),
            ("metrics-lab", "get_dashboard_panel_queries", {"uid": "other"}),
            ("logs-lab", "query_loki_logs", {"datasourceUid": "foreign"}),
            ("code-lab", "commit_read", {"owner": "shop", "repo": "restricted"}),
            ("code-lab", "get_file_contents", {"owner": "shop", "repo": "orders", "sha": "main"}),
            ("code-lab", "get_file_contents", {"owner": "shop", "repo": "orders", "sha": "a"*40, "path": "../oops"}),
        ):
            with self.subTest(source=source, name=name), self.assertRaises(ValueError):
                bridge.validate(source, name, args)
        client = Mock()
        reader = bridge.Reader(self.lab, "code-lab", client)
        client.send.return_value = {"result": {"tools": [{"name": "commit_read"}, {"name": "push"}]}}
        safe = reader.handle({"method": "tools/list", "id": 3})
        self.assertEqual(safe["result"]["tools"], [{"name": "commit_read"}])
        self.assertIn("error", reader.handle({"method": "resources/read", "id": 4}))
        self.assertEqual(client.send.call_count, 1)

    def test_stale_session_cannot_access_another_window(self) -> None:
        client = Mock()
        reader = bridge.Reader(self.lab, "metrics-lab", client)
        call = rpc_call("get_dashboard_panel_queries", uid="orders-latency")
        with self.assertRaisesRegex(ValueError, "No current"):
            reader.handle(call)
        for day in ("01", "02"):
            runtime.write(self.lab.path / "question.json", {"start": f"2026-01-{day}T00:00:00Z"})
            with self.assertRaisesRegex(ValueError, "Reconnect"):
                reader.handle(call)
            reader = bridge.Reader(self.lab, "metrics-lab", client)
        client.send.assert_not_called()

    def test_window_clipping_and_budget(self) -> None:
        window = {"start": "2026-01-02T00:00:00.002Z", "end": "2026-01-02T00:01:00Z"}
        runtime.write(self.lab.path / "question.json", window)
        client = Mock()
        client.send.return_value = {"result": {"content": []}}
        reader = bridge.Reader(self.lab, "metrics-lab", client)
        args = dict(datasourceUid="shop-prom", expr="up", startTime=window["start"], endTime=window["end"],
                    stepSeconds=5, queryType="range")
        for _ in range(bridge.LIMITS["metrics-lab"][0]):
            reader.handle(rpc_call("query_prometheus", **args))
        sent = client.send.call_args.args[0]["params"]["arguments"]
        self.assertEqual(sent["startTime"], "2026-01-02T00:00:01Z")
        self.assertEqual(sent["endTime"], "2026-01-02T00:00:59Z")
        with self.assertRaisesRegex(ValueError, "budget"):
            reader.handle(rpc_call("query_prometheus", **args))
        for extra in ({"stepSeconds": 1}, {"endTime": "2026-01-02T00:01:01Z"},
                      {"queryType": "instant"}, {"startTime": "2026-01-02T00:00:01"}):
            with self.assertRaises(ValueError):
                bridge.validate("metrics-lab", "query_prometheus", {**args, **extra}, window)
        with self.assertRaises(ValueError):
            bridge.validate("logs-lab", "query_loki_logs",
                            dict(datasourceUid="shop-loki", startRfc3339=window["start"],
                                 endRfc3339=window["end"], limit=51))


if __name__ == "__main__":
    unittest.main()
