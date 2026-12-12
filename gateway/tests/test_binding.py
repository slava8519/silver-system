"""Private vault binding, cache admission and a consistent view of the active lock."""
from __future__ import annotations

import argparse
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from second_brain.gateway import api
from second_brain_gateway.bundle import Bundle, installed
from second_brain_gateway.cli import execute
from second_brain_gateway.runtime import Runtime


def profile(name: str) -> Bundle:
    rule = dict(description="Get a local value", cost=1, values={"item": ["one", "two"]}, cacheSeconds=15)
    spec = dict(server={"url": "https://example.test/mcp"}, group="local", tools={"read": rule})
    config = dict(profile=name, sources={"logs": spec},
                  groups={"local": dict(concurrency=2, perMinute=20, unitsPerMinute=30)},
                  environments={"sample": ["logs__read"]})
    schema = {"type": "object", "properties": {"item": {"type": "string"}}}
    return Bundle(dict(config=config, catalog={"logs__read": {"name": "read", "inputSchema": schema}}))


class BindingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.home = base / "private"
        self.vault = base / "vault"
        self.vault.mkdir()
        self.first = profile("first")
        self.first.install(self.home, self.vault, "")

    async def test_old_process_and_new_launch_refuse_missing_or_replaced_vault(self) -> None:
        gateway = Runtime(self.home, self.first, "sample")
        with patch("second_brain_gateway.wire.call", return_value={"structuredContent": {"value": "A"}}) as call:
            for _ in range(2):
                result = await gateway.invoke("logs__read", {"item": "one"})
                self.assertEqual(result["structuredContent"], {"value": "A"})
            call.assert_awaited_once()
            self.vault.rename(self.vault.with_name("old"))
            for replaced in (False, True):
                if replaced:
                    self.vault.mkdir()
                with self.assertRaisesRegex(ValueError, "^stale_profile$"):
                    installed(self.home, self.first.revision)
                for item in ("one", "two"):
                    result = await gateway.invoke("logs__read", {"item": item})
                    self.assertTrue(result["isError"])
                    self.assertIn("gateway/stale_profile", result["content"][0]["text"])
                    self.assertNotIn(str(self.vault), json.dumps(result))
            call.assert_awaited_once()
            with self.assertRaisesRegex(ValueError, "different_vault"):
                self.first.install(self.home, self.vault, self.first.revision)

    async def test_cli_returns_the_digest_of_the_displayed_profile_even_if_it_was_just_replaced(self) -> None:
        second, third = profile("second"), profile("third")
        status = api.status

        def race(*args, **kwargs) -> dict:
            report = status(*args, **kwargs)
            second.install(self.home, self.vault, self.first.revision)
            return report

        with patch.object(api, "status", side_effect=race):
            report = await execute(argparse.Namespace(action="status", home=self.home, vault=self.vault))
        self.assertEqual(report["profile"], "first")
        self.assertEqual(report["active"], self.first.revision)
        self.assertNotIn(str(self.vault), json.dumps(report))
        self.assertNotEqual(report["active"], report["revision"])
        with self.assertRaisesRegex(ValueError, "stale_profile"):
            third.install(self.home, self.vault, report["active"])
        public = api.status(self.home, self.vault)
        self.assertNotIn("active", public)
        self.assertNotIn(second.revision, json.dumps(public))
        self.assertEqual(public["profile"], "second")
