"""Regression cases for denial before any external MCP call and projection after it."""
from __future__ import annotations

import asyncio
import json
import unittest
import httpx
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from second_brain_gateway.bundle import Bundle, installed, pin, read, write_new
from second_brain_gateway.cli import cases, inspect
from second_brain_gateway.policy import Rule
from second_brain_gateway.runtime import Runtime, clean

from second_brain.gateway import api

VALID = {"service": "shops", "start": "2026-01-01T10:00:00.000000001Z", "end": "2026-01-01T10:05:00.000000001Z",
         "query": '{service="shops"} |= "audit-event-b7e9"', "limit": 4}
RULE = {"description": "Events by ID", "target": "look_up", "cost": 3,
        "values": {"service": ["shops"]}, "window": {"start": "start", "end": "end", "seconds": 300},
        "rows": {"field": "limit", "maximum": 10}, "query": {"field": "query", "templates": ['{service="shops"} |= "<<id>>"']},
        "redact": ["token"], "cacheSeconds": 15}
NAME = "logs__events"


def config() -> dict:
    upstream = {"name": "look_up", "inputSchema": {"type": "object", "required": ["service"],
                "properties": {name: {"type": "string"} if name != "limit" else {"type": "integer", "maximum": 9}
                               for name in VALID}}}
    settings = {"profile": "study", "groups": {"grafana": {"concurrency": 2, "perMinute": 20, "unitsPerMinute": 100}},
                "sources": {"logs": {"group": "grafana", "server": {"url": "https://example.test/mcp"},
                                     "tools": {"events": deepcopy(RULE)}}}, "environments": {"delivery": [NAME]}}
    return {"config": settings, "catalog": {NAME: upstream}}


class PolicyTests(unittest.TestCase):
    def test_exact_intervals_and_numeric_bounds(self) -> None:
        rule = Rule.model_validate(RULE)
        rule.check(VALID)
        for end in ("2026-01-01T10:05:00.000000002Z", "2026-01-01T10:05:00+05:00", VALID["start"], "yesterday"):
            with self.assertRaisesRegex(ValueError, "window"):
                rule.check(dict(VALID, end=end))
        for kind, factor in (("milliseconds", 1000), ("seconds", 1)):
            policy = Rule.model_validate({**RULE, "window": {**RULE["window"], "format": kind}})
            policy.check(dict(VALID, start=0, end=300 * factor))
            for end in (True, 300 * factor + 1):
                with self.assertRaisesRegex(ValueError, "window"):
                    policy.check(dict(VALID, start=0, end=end))

    def test_explicit_types_git_and_extra_fields(self) -> None:
        rule = Rule.model_validate({"description": "Read code", "values": {"path": ["app.py"], "lines": [True]},
                                    "cost": 1, "tokens": {"sha": "sha"}, "lines": {"start": "a", "end": "b", "count": 10}})
        args = {"a": 5, "b": 14, "path": "app.py", "sha": "a"*40, "lines": True}
        rule.check(args)
        for field in ({"a": 0}, {"b": 15}, {"a": True}, {"sha": "HEAD"}, {"path": "../app.py"},
                      {"lines": 1}, {"ref": "main"}):
            with self.assertRaises(ValueError):
                rule.check({**args, **field})
        with self.assertRaises(ValueError):
            Rule.model_validate({"description": "Empty", "cost": 1, "values": {"key": [1]}, "optional": ["key"]})
        for update in ({"rows": {"field": "start", "maximum": 90}}, {"optional": ["query"]},
                       {"row": "typo"}, {"noArguments": True}, {"cost": True}):
            with self.assertRaises(ValueError):
                Rule.model_validate({**RULE, **update})

    def test_redact_both_representations_and_exclude_metadata(self) -> None:
        rule = Rule.model_validate(RULE)
        raw = {"items": [{"a": "ok", "TOKEN": "secret", "nested": {"token": 10}}]}
        text = {"type": "text", "text": json.dumps(raw), "_meta": {"info": "secret"}}
        for data in ({"structuredContent": raw, "content": [{"type": "text", "text": "secret"}]}, {"content": [text]}):
            reply = clean(data, rule)
            self.assertNotIn("secret", json.dumps(reply))
            self.assertEqual(json.loads(reply["content"][0]["text"]), {"items": [{"nested": {}, "a": "ok"}]})
        embedded = {"structuredContent": {"lines": [{"line": json.dumps({"token": "secret", "service": "shops"})}]}}
        filtered = clean(embedded, rule)
        self.assertNotIn("secret", json.dumps(filtered))
        self.assertEqual(json.loads(filtered["structuredContent"]["lines"][0]["line"]), {"service": "shops"})
        for item in ({"type": "image"}, {"type": "text", "text": "secret"}, {"type": "text", "text": '"secret"'}):
            with self.assertRaisesRegex(ValueError, "redaction"):
                clean({"content": [item]}, rule)
        with self.assertRaisesRegex(ValueError, "response_size"):
            clean({"content": [{"type": "text", "text": "a"*140000}]}, rule)

    def test_reject_remote_schema_and_duplicate_keys(self) -> None:
        data = config()
        data["catalog"][NAME]["inputSchema"]["$ref"] = "https://example.test/schema"
        with self.assertRaisesRegex(ValueError, "schema"):
            Bundle(data)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text('{"limit": 2, "limit": 3}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate_key"):
                read(path)
            with self.assertRaises(FileExistsError):
                write_new(path, {})

    def test_mask_bom_and_nested_serialized_objects_without_losing_encoding(self) -> None:
        rule = Rule.model_validate(RULE)
        obj = {"token": "private", "ok": 3}
        encoded = "\ufeff" + json.dumps(obj)
        fields = {"message": json.dumps(encoded), "array": "  \ufeff" + json.dumps([obj])}
        for data in ({"structuredContent": fields},
                     {"content": [{"type": "text", "text": "\ufeff" + json.dumps(fields)}]}):
            output = clean(data, rule)
            self.assertNotIn("private", json.dumps(output))
            parsed = json.loads(output["content"][0]["text"])
            self.assertEqual(json.loads(json.loads(parsed["message"])), {"ok": 3})
            self.assertEqual(json.loads(parsed["array"]), [{"ok": 3}])
        for value in ("\ufeff{bad", json.dumps('{"token":')):
            with self.assertRaisesRegex(ValueError, "redaction"):
                clean({"structuredContent": {"message": value}}, rule)

    def test_offline_checks(self) -> None:
        bundle = Bundle(config())
        check = {"cases": [{"tool": NAME, "arguments": VALID, "expect": "allow"},
                           {"tool": NAME, "arguments": dict(VALID, limit=200), "expect": "deny"}]}
        self.assertTrue(cases(bundle, "delivery", check)["ok"])
        check["cases"][0]["expect"] = "deny"
        self.assertFalse(cases(bundle, "delivery", check)["ok"])


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_inspection_pin_and_old_locks_agree_on_explicit_read_conflicts(self) -> None:
        for hints in ({"readOnlyHint": False}, {"destructiveHint": True},
                      {"readOnlyHint": True, "destructiveHint": True},
                      {"readOnlyHint": False, "destructiveHint": True}):
            data = config()
            entry = data["catalog"][NAME]
            entry["annotations"] = dict(hints, title="Private server metadata")
            server = data["config"]["sources"]["logs"]["server"]
            with (self.subTest(hints=hints),
                  patch("second_brain_gateway.wire.discover", return_value=[entry]),
                  patch("second_brain_gateway.wire.call") as call):
                report = await inspect(server)
                self.assertNotIn("Private server metadata", json.dumps(report))
                item = report["tools"][0]
                self.assertEqual(item["reason"], "read_only_conflict")
                for key, value in hints.items():
                    self.assertIs(item[key], value)
                with self.assertRaisesRegex(ValueError, "^read_only_conflict$"):
                    await pin(data["config"])
                with self.assertRaisesRegex(ValueError, "^read_only_conflict$"):
                    Bundle(data)
                call.assert_not_awaited()

    async def test_absent_hints_are_distinct_from_positive_hints_and_unselected_tools(self) -> None:
        data = config()
        entry = data["catalog"][NAME]
        other = dict(entry, name="write", annotations={"readOnlyHint": False})
        server = data["config"]["sources"]["logs"]["server"]
        for declared in (False, True):
            if declared:
                entry["annotations"] = {"readOnlyHint": True, "destructiveHint": False}
            with patch("second_brain_gateway.wire.discover", return_value=[entry, other]):
                current, conflicting = (await inspect(server))["tools"]
                self.assertNotIn("reason", current)
                self.assertEqual("readOnlyHint" in current, declared)
                self.assertEqual("destructiveHint" in current, declared)
                self.assertEqual(conflicting["reason"], "read_only_conflict")
                self.assertEqual((await pin(data["config"])).catalog, {NAME: entry})


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "private"
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.bundle = Bundle(config())
        self.bundle.install(self.home, self.vault, "")
        self.gateway = Runtime(self.home, self.bundle, "delivery")

    async def test_zero_forwarded_for_wide_and_malformed_requests(self) -> None:
        with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
            for changes in ({"query": ".*"}, {"query": '{service="shops"} |= "id" | json'},
                            {"service": "*"}, {"service": None}, {"limit": True}, {"limit": 0},
                            {"limit": 10}, {"limit": 11}, {"bypass": True}, {"end": "2026-12-01T00:00:00Z"}):
                result = await self.gateway.invoke(NAME, {**VALID, **changes})
                self.assertTrue(result["isError"])
            self.assertTrue((await self.gateway.invoke("logs__unknown", VALID))["isError"])
            call.assert_not_awaited()
        report = api.status(self.home, self.vault)
        self.assertEqual(report["sources"][0]["denied"], 10)
        self.assertNotIn("audit-event-b7e9", json.dumps(report))

    async def test_pause_and_new_revision_invalidate_even_cached_data(self) -> None:
        with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
            call.return_value = {"structuredContent": {"token": "secret", "result": "OK"}}
            for _ in range(2):
                result = await self.gateway.invoke(NAME, VALID)
                self.assertEqual(result["structuredContent"], {"result": "OK"})
            report = api.status(self.home, self.vault)
            api.pause(self.home, self.vault, "logs", True, report["revision"])
            self.assertIn("paused", str(await self.gateway.invoke(NAME, VALID)))
            changed = config()
            changed["config"]["sources"]["logs"]["server"]["url"] = "https://example.test/other"
            after = Bundle(changed)
            with self.assertRaisesRegex(ValueError, "stale_profile"):
                after.install(self.home, self.vault, "")
            other = self.root / "other"
            other.mkdir()
            with self.assertRaisesRegex(ValueError, "different_vault"):
                after.install(self.home, other, self.bundle.revision)
            self.assertFalse((self.home / (after.revision + ".json")).exists())
            after.install(self.home, self.vault, self.bundle.revision)
            self.assertIn("stale_profile", str(await self.gateway.invoke(NAME, VALID)))
            call.assert_awaited_once()
            self.assertEqual(call.await_args.args[1]["name"], "look_up")
        path = self.home / (after.revision + ".json")
        path.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "bundle"):
            installed(self.home, after.revision)

    async def test_identical_arguments_do_not_share_cache_across_rule_aliases(self) -> None:
        data = config()
        data["config"]["sources"]["logs"]["tools"]["unmasked"] = {**RULE, "redact": []}
        data["catalog"]["logs__unmasked"] = deepcopy(data["catalog"][NAME])
        data["config"]["environments"]["delivery"].append("logs__unmasked")
        bundle = Bundle(data)
        bundle.install(self.home, self.vault, self.bundle.revision)
        gateway = Runtime(self.home, bundle, "delivery")
        with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
            call.return_value = {"structuredContent": {"token": "private", "level": "warn"}}
            unmasked = await gateway.invoke("logs__unmasked", VALID)
            self.assertIn("private", str(unmasked))
            self.assertNotIn("private", str(await gateway.invoke(NAME, VALID)))
            self.assertEqual(call.await_count, 2)

    async def test_session_budget_and_group_balance_are_separate(self) -> None:
        data = config()
        data["config"]["sessionUnits"] = 3
        bundle = Bundle(data)
        bundle.install(self.home, self.vault, self.bundle.revision)
        first = Runtime(self.home, bundle, "delivery")
        second = Runtime(self.home, bundle, "delivery")
        with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
            call.return_value = {"structuredContent": {"result": True}}
            await first.invoke(NAME, VALID)
            self.assertIn("session_budget", str(await first.invoke(NAME, VALID)))
            await second.invoke(NAME, VALID)
            self.assertEqual(call.await_count, 2)
        report = api.status(self.home, self.vault)
        self.assertEqual(report["groups"][0]["units"], 6)
        self.assertIn("session_budget", [event["reason"] for event in report["events"]])

    async def test_uncertain_timeout_and_cancel_keep_lease(self) -> None:
        with patch("second_brain_gateway.wire.call", side_effect=TimeoutError("secret")):
            reply = await self.gateway.invoke(NAME, VALID)
            self.assertNotIn("secret", str(reply))
            self.assertIn("timeout", str(reply))
            self.assertIn("duplicate", str(await self.gateway.invoke(NAME, VALID)))
        with patch("second_brain_gateway.wire.call", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.gateway.invoke(NAME, dict(VALID, limit=5))
        self.assertEqual(api.status(self.home, self.vault)["groups"][0]["active"], 2)

    async def test_http_transport_timeout_after_dispatch_keeps_lease(self) -> None:
        from mcp import types

        tool = types.Tool.model_validate(self.bundle.catalog[NAME])
        with patch("second_brain_gateway.wire._session") as session:
            client = session.return_value.__aenter__.return_value
            client.list_tools.return_value = types.ListToolsResult(tools=[tool])
            for limit, error in ((1, httpx.WriteTimeout("private")),
                                 (2, ExceptionGroup("transport", [httpx.ReadTimeout("private")]))):
                client.call_tool.side_effect = error
                args = dict(VALID, limit=limit)
                reply = await self.gateway.invoke(NAME, args)
                self.assertIn("gateway/timeout", str(reply))
                self.assertNotIn("private", str(reply))
                self.assertIn("duplicate", str(await self.gateway.invoke(NAME, args)))
        self.assertEqual(api.status(self.home, self.vault)["groups"][0]["active"], 2)

    async def test_ledger_failure_preserves_cancellation_and_clean_result(self) -> None:
        with patch.object(api, "finish", side_effect=OSError("private")), \
                patch("second_brain_gateway.wire.call") as call:
            call.return_value = {"structuredContent": {"token": "private", "ok": 1}}
            reply = await self.gateway.invoke(NAME, VALID)
            self.assertIn("accounting_failed", str(reply))
            self.assertNotIn("private", str(reply))
            self.assertEqual(reply["structuredContent"], {"ok": 1})
            self.assertFalse(self.gateway.cache)
            call.side_effect = asyncio.CancelledError
            with self.assertRaises(asyncio.CancelledError):
                await self.gateway.invoke(NAME, dict(VALID, limit=2))

    async def test_cache_hit_refreshes_recency(self) -> None:
        with patch("second_brain_gateway.wire.call", return_value={"structuredContent": {"ok": 1}}) as call:
            await self.gateway.invoke(NAME, VALID)
            first = next(iter(self.gateway.cache))
            await self.gateway.invoke(NAME, dict(VALID, limit=5))
            await self.gateway.invoke(NAME, VALID)
            self.assertEqual(next(reversed(self.gateway.cache)), first)
            self.assertEqual(call.await_count, 2)
