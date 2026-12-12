"""A shared operation has one admission key across aliases and independent cached projections."""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from second_brain_gateway.bundle import Bundle
from second_brain_gateway.policy import digest
from second_brain_gateway.runtime import Runtime

from second_brain.gateway import api

TARGET = "internal_event_reader"
ARGS = {"service": "orders", "env": "test"}
REPLY = {"structuredContent": {"result": True, "extra": "private"}}


def profile(masked: str = "masked") -> Bundle:
    def rule(target: str, redact: bool = False) -> dict:
        return {"description": "Review a service", "target": target, "cacheSeconds": 15, "cost": 1,
                "redact": ["extra"] if redact else [], "values": {"service": ["orders", "shops"], "env": ["test"]}}

    aliases = {masked: rule(TARGET, True), "full": rule(TARGET), "different": rule("another_reader")}
    schema = {"type": "object", "properties": {key: {"type": "string"} for key in ARGS}}
    sources = {
        source: {"group": "shared", "server": {"url": f"https://{source}.example.test/mcp"}, "tools": tools}
        for source, tools in (("logs", aliases), ("other", {"full": rule(TARGET)}))
    }
    catalog = {source + "__" + name: {"name": tool["target"], "inputSchema": schema}
               for source, tools in (("logs", aliases), ("other", {"full": rule(TARGET)}))
               for name, tool in tools.items()}
    config = dict(profile="test", groups={"shared": dict(concurrency=2, perMinute=40, unitsPerMinute=40)},
                  sources=sources, environments={
                      "first": ["logs__" + masked], "second": ["logs__full"], "all": list(catalog),
                  })
    return Bundle(dict(config=config, catalog=catalog))


class SharedTargetTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault, self.home = base / "vault", base / "state"
        self.vault.mkdir()
        self.bundle = profile()
        self.bundle.install(self.home, self.vault, "")

    async def test_pending_call_across_environments_and_orderings(self) -> None:
        for first, second in (("first", "second"), ("second", "first")):
            started = asyncio.Event()
            release = asyncio.Event()

            async def block(*args: object) -> dict:
                if not started.is_set():
                    started.set()
                    await release.wait()
                return REPLY

            with self.subTest(first=first), patch("second_brain_gateway.wire.call", side_effect=block) as call:
                a = Runtime(self.home, self.bundle, first)
                b = Runtime(self.home, self.bundle, second)
                pending = asyncio.create_task(a.invoke(a.tools[0]["name"], ARGS))
                try:
                    await asyncio.wait_for(started.wait(), timeout=3)
                    denied = await b.invoke(b.tools[0]["name"], dict(reversed(list(ARGS.items()))))
                    self.assertIn("gateway/duplicate.", str(denied))
                    self.assertEqual(call.await_count, 1)
                finally:
                    release.set()
                    await pending

    async def test_retry_limit_covers_multiple_aliases_and_keeps_other_inputs_independent(self) -> None:
        a = Runtime(self.home, self.bundle, "first")
        b = Runtime(self.home, self.bundle, "second")
        with patch("second_brain_gateway.wire.call", return_value={"isError": True}) as call:
            for gateway in (a, b):
                self.assertIn("gateway/upstream.", str(await gateway.invoke(gateway.tools[0]["name"], ARGS)))
            for gateway in (b, a):
                self.assertIn("gateway/retry_limit.", str(await gateway.invoke(gateway.tools[0]["name"], ARGS)))
            self.assertEqual(call.await_count, 2)
            call.return_value = REPLY
            reader = Runtime(self.home, self.bundle, "all")
            for name in ("logs__different", "other__full"):
                self.assertEqual((await reader.invoke(name, ARGS))["structuredContent"], REPLY["structuredContent"])
            await reader.invoke("logs__full", dict(ARGS, service="shops"))
            self.assertEqual(call.await_count, 5)
        status = api.status(self.home, self.vault)
        self.assertNotIn(TARGET, json.dumps(status))
        self.assertEqual({row["tool"] for row in status["events"] if row["reason"] == "retry_limit"},
                         {"full", "masked"})

    async def test_masking_and_cache_are_alias_specific(self) -> None:
        for pair in (("full", "masked"), ("masked", "full")):
            reader = Runtime(self.home, self.bundle, "all")
            with self.subTest(pair=pair), patch("second_brain_gateway.wire.call", return_value=REPLY) as call:
                for name in (*pair, *pair):
                    result = await reader.invoke("logs__" + name, ARGS)
                    self.assertEqual("private" in str(result), name == "full")
                self.assertEqual(call.await_count, 2)

    async def test_legacy_and_current_leases_share_failures_and_duplicates(self) -> None:
        lease = api.reserve(self.home, self.bundle.revision, "logs", "masked", digest(["logs__masked", ARGS]))
        new = Runtime(self.home, self.bundle, "second")
        with patch("second_brain_gateway.wire.call", return_value={"isError": True}) as call:
            self.assertIn("gateway/duplicate.", str(await new.invoke("logs__full", ARGS)))
            api.finish(self.home, lease, "error")
            self.assertIn("gateway/upstream.", str(await new.invoke("logs__full", ARGS)))
            self.assertIn("gateway/retry_limit.", str(await new.invoke("logs__full", ARGS)))
            self.assertEqual(call.await_count, 1)

    async def test_alias_rename_keeps_current_failures(self) -> None:
        first = Runtime(self.home, self.bundle, "first")
        with patch("second_brain_gateway.wire.call", return_value={"isError": True}) as call:
            for _ in range(2):
                await first.invoke("logs__masked", ARGS)
            renamed = profile("preview")
            renamed.install(self.home, self.vault, self.bundle.revision)
            updated = Runtime(self.home, renamed, "first")
            self.assertIn("gateway/retry_limit.", str(await updated.invoke("logs__preview", ARGS)))
            self.assertEqual(call.await_count, 2)

    async def test_legacy_keys_are_bounded_and_only_add_restrictions(self) -> None:
        keys = tuple(f"{i:064x}" for i in range(64))
        fixed = (self.home, self.bundle.revision, "logs", "masked", "f"*64)
        invalid: tuple[Any, ...] = (keys + ("a"*64,), ("x",), ["a"*64], "a"*64, (None,))
        for bad in invalid:
            with self.subTest(kind=type(bad)), self.assertRaisesRegex(ValueError, "invalid_fingerprint"):
                api.reserve(*fixed, legacy_fingerprints=bad)
        lease = api.reserve(*fixed, legacy_fingerprints=keys)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            api.reserve(*fixed)
        api.finish(self.home, lease, "ok")
