"""Verify that the portable client editor can change just one MCP server."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / ".agents/skills/brain-environment/scripts/client_config.py"
spec = importlib.util.spec_from_file_location("environment_formats", SCRIPT)
assert spec is not None and spec.loader is not None
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)
JSON_CLIENTS = ("claude", "antigravity")
PRIVATE = "PRIVATE_VALUE_123"


class ClientFormatTests(unittest.TestCase):
    def test_json_round_trip_all_positions_preserves_unrelated_native_settings(self) -> None:
        nested = b'"projects": {"/sandbox": {"mcpServers": {"logs": {"command": "other"}}}}'
        extra = b'"unrelated": [1.00000000000000001, "\\u0123", false, {"text":"}"}]'
        old = b'{\n ' + nested + b',\n ' + extra + b'\n}\n'
        for client in JSON_CLIENTS:
            with self.subTest(client=client):
                raw = old
                self.assertEqual(config.servers(client, raw), {})
                self.assertEqual(config.replace(client, raw, "absent", None), raw)
                for name in ("logs", "docs", "git"):
                    raw = config.replace(client, raw, name, {"command": name, "args": ["}"]})
                current = config.servers(client, raw)
                self.assertEqual(set(current), {"logs", "docs", "git"})
                changed = ({"type": "http", "url": "https://example.invalid", "headers": {"X-Auth": "${VAR}"}}
                           if client == "claude" else {"serverUrl": "https://example.invalid", "disabled": True})
                raw = config.replace(client, raw, "docs", changed)
                self.assertEqual(config.servers(client, raw), {**current, "docs": changed})
                self.assertEqual(config.replace(client, raw, "docs", changed), raw)
                for name in current:
                    updated = config.replace(client, raw, name, None)
                    self.assertEqual(set(config.servers(client, updated)), set(current) - {name})
                    self.assertIn(nested, updated)
                    self.assertIn(extra, updated)
                self.assertIn(nested, raw)
                self.assertIn(extra, raw)

    def test_json_new_or_empty_maps_and_escaped_keys(self) -> None:
        name = 'книга."a"'
        entry = {"command": "second-brain", "args": ["--vault", "/Тест"], "env": {"A": "${VAR}"}}
        for client in JSON_CLIENTS:
            for base in (b"", b"{}", b'  {"mcpServers": {}}', b'{"mcp\\u0053ervers":{\n }}'):
                with self.subTest(client=client, base=base):
                    raw = config.replace(client, base, name, entry)
                    self.assertEqual(json.loads(raw), {"mcpServers": {name: entry}})
                    updated = config.replace(client, raw, name, None)
                    self.assertEqual(json.loads(updated), {"mcpServers": {}})
            raw = b'{"mcpServers":{"alpha":{"status":1},"x":{}}}'
            changed = config.replace(client, raw, "alpha", {"status": True})
            self.assertIs(config.servers(client, changed)["alpha"]["status"], True)

    def test_malformed_client_documents_do_not_leak_values(self) -> None:
        bad = [
            b'{"mcpServers": []}', b'{"mcpServers": {"x":null}}', b"[]", b"\xff", b'{"n":1e309}',
            b'{"mcpServers":{},"mcpServers":{}}', b'{"v": NaN}',
            ('{"mcpServers": {"' + PRIVATE + '":{}, "' + PRIVATE + '":{}}}').encode(),
        ]
        for client in (*JSON_CLIENTS, "codex"):
            raws = ([f"[{PRIVATE}]\nk=1\nk=2".encode(), b"mcp_servers = 2", b"[[mcp_servers.test]]"]
                    if client == "codex" else bad)
            for raw in raws:
                for func, args in ((config.servers, ()), (config.replace, ("test", {"url": PRIVATE}))):
                    with self.assertRaises(ValueError) as failure:
                        func(client, raw, *args)
                    self.assertNotIn(PRIVATE, str(failure.exception))
        with self.assertRaisesRegex(ValueError, "Unsupported MCP client"):
            config.servers("other", b"")
        for entry in ("value", {"x": {"not", "json"}}, {"x": float("inf")}):
            with self.assertRaises(ValueError):
                config.replace("claude", b"", "name", entry)

    def test_without_tomllib_only_codex_is_unavailable(self) -> None:
        with patch.object(config, "tomllib", None):
            with self.assertRaisesRegex(ValueError, "Python 3.11"):
                config.servers("codex", b"")
            with self.assertRaisesRegex(ValueError, "Python 3.11"):
                config.replace("codex", b"", "x", {"command": "foo"})
            for client in JSON_CLIENTS:
                self.assertEqual(config.servers(client, b""), {})

    if config.tomllib is not None:
        def test_codex_explicit_tables_comments_quotes_and_unrelated_arrays(self) -> None:
            before = '''# global
model = "test"
instructions = """
[mcp_servers.logs]
# not a real section
"""
[projects."/demo"]
trust_level = "trusted"
[mcp_servers.other]
url = "https://example.invalid/#frag" # leave exactly
'''
            target = '''[mcp_servers."logs"] # named
command = 'tool#old' # location
args = [
    "foo", # list
    "#argument",
]
description = """
[false.heading]
# old string
"""
[mcp_servers.logs.env]
# keep this
SECRET = "#obsolete"
'''
            after = '''[[profiles]]
value = true
[mcp_servers.logs-extra]
enabled = true
'''
            raw = (before + target + after).encode()
            entry = {"url": "https://example.invalid/new", "enabled": False, "bearer_token_env_var": "LOG_TOKEN",
                     "enabled_tools": ["fetch", "list"], "tool_timeout_sec": 12.5}
            new = config.replace("codex", raw, "logs", entry)
            self.assertEqual(config.servers("codex", new)["logs"], entry)
            self.assertEqual(config.replace("codex", new, "logs", entry), new)
            deleted = config.replace("codex", raw, "logs", None)
            self.assertNotIn("logs", config.servers("codex", deleted))
            for data in (new, deleted):
                self.assertTrue(data.startswith(before.encode()))
                self.assertTrue(data.endswith(after.encode()))
                for comment in (b"# named", b"# location", b"# list", b"# keep this"):
                    self.assertEqual(data.count(comment), 1)
                for literal in (b"#obsolete", b"# old string", b"#argument", b"tool#old"):
                    self.assertNotIn(literal, data)

        def test_codex_escaped_strings_crlf_and_nested_tables(self) -> None:
            name = 'logs.пример"client'
            stdio = {"command": "tool", "args": ['a"b', "c\\d", "x\ny", "\x7f"], "env_vars": ["VAR"],
                     "env": {"a.b": "value"}, "enabled": True}
            for base in (b"", b'model = "a"', b"# settings\r\n[mcp_servers]\r\n"):
                raw = config.replace("codex", base, name, stdio)
                self.assertEqual(config.servers("codex", raw), {name: stdio})
                self.assertTrue(raw.startswith(base))
                if b"\r\n" in base:
                    self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
                deleted = config.replace("codex", raw, name, None)
                self.assertEqual(config.servers("codex", deleted), {})
                self.assertTrue(deleted.startswith(base))

        def test_codex_ambiguous_edits_fail_closed(self) -> None:
            for raw in (b'mcp_servers.x.url = "test"', b'mcp_servers = {x = {url = "test"}}'):
                self.assertEqual(config.servers("codex", raw)["x"]["url"], "test")
                for entry in ({"url": PRIVATE}, None):
                    with self.assertRaises(ValueError) as failure:
                        config.replace("codex", raw, "x", entry)
                    self.assertNotIn(PRIVATE, str(failure.exception))
