"""A shared operation has one admission key across aliases and independent cached projections."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import tempfile
from pathlib import Path
from typing import Any
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from second_brain_gateway.bundle import Bundle, write_new
from second_brain_gateway.cli import execute, parser
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION_V2
from second_brain_gateway.draft import draft
from second_brain_gateway.policy import Profile, digest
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


def _v2_shared_data(*, session_units: int = 180) -> dict[str, Any]:
    redact_text = {
        "ruleset": "text-v1",
        "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
        "customKeyNames": [],
        "nationalIdProfiles": ["ru_snils", "ru_inn"],
        "preserveHexIds": True,
        "maxDepth": 32,
        "maxDecodedBytes": 524288,
    }
    common = {
        "kind": "logs",
        "target": "query_loki_logs",
        "description": "Shared Loki orders query",
        "cost": 5,
        "cacheSeconds": 30,
        "responseFormat": "json",
        "textFields": ["data[].line"],
        "redactText": redact_text,
        "values": {"datasourceUid": ["shop-loki"]},
        "window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": 300},
        "rows": {"field": "limit", "maximum": 25},
    }
    builder_rule = {
        **common,
        "queryMode": "builder",
        "redact": ["secret_token"],
        "queryField": "logql",
        "queryBuilder": {
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "json",
            "fixedLabels": {"environment": "shop-lab", "run_id": "demo-one"},
            "allowedServices": ["master-api"],
            "allowedFilters": {"operation": ["POST /orders"], "shop_id": ["1", "2"]},
            "requiredFilters": ["operation"],
        },
    }
    canon_tmpl = (
        '{environment="shop-lab",run_id="demo-one",service="master-api"} '
        '| json | operation="POST /orders" | shop_id="<<id>>"'
    )
    tmpl_rule = {
        **common,
        "queryMode": "templates",
        "redact": [],
        "query": {"field": "logql", "templates": [canon_tmpl]},
    }
    schema = {
        "type": "object",
        "required": ["datasourceUid", "startRfc3339", "endRfc3339", "limit", "logql"],
        "properties": {
            "datasourceUid": {"type": "string"},
            "startRfc3339": {"type": "string"},
            "endRfc3339": {"type": "string"},
            "limit": {"type": "integer", "maximum": 25},
            "logql": {"type": "string"},
        },
    }
    config = {
        "policyVersion": VERSION_V2,
        "profile": "shared-v2",
        "sessionUnits": session_units,
        "groups": {"obs": {"concurrency": 2, "perMinute": 40, "unitsPerMinute": 80}},
        "sources": {"logs": {"group": "obs", "server": {"url": "https://logs.example.test/mcp"},
                             "tools": {"orders": builder_rule, "orders_tmpl": tmpl_rule}}},
        "environments": {"builder_env": ["logs__orders"], "tmpl_env": ["logs__orders_tmpl"],
                         "all": ["logs__orders", "logs__orders_tmpl"]},
    }
    catalog = {name: {"name": "query_loki_logs", "inputSchema": schema} for name in ("logs__orders", "logs__orders_tmpl")}
    return {"config": config, "catalog": catalog}


class SharedBuilderTargetTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault, self.home = base / "vault", base / "state"
        self.vault.mkdir()
        self.data = _v2_shared_data()
        self.bundle = Bundle(self.data)
        self.bundle.install(self.home, self.vault, "")
        self.b_args = {
            "datasourceUid": "shop-loki",
            "startRfc3339": "2026-01-01T10:00:00Z",
            "endRfc3339": "2026-01-01T10:02:00Z",
            "limit": 10,
            "service": "master-api",
            "filters": {"operation": "POST /orders", "shop_id": "2"},
        }
        self.t_args = {
            "datasourceUid": "shop-loki",
            "startRfc3339": "2026-01-01T10:00:00Z",
            "endRfc3339": "2026-01-01T10:02:00Z",
            "limit": 10,
            "logql": '{environment="shop-lab",run_id="demo-one",service="master-api"} | json | operation="POST /orders" | shop_id="2"',
        }

    def test_mixed_builder_and_template_fingerprint_and_rejections(self) -> None:
        prep_b = self.bundle.prepare_call("all", "logs__orders", self.b_args)
        prep_t = self.bundle.prepare_call("all", "logs__orders_tmpl", self.t_args)
        self.assertEqual(prep_b.upstream_args, prep_t.upstream_args)
        self.assertEqual(prep_b.canonical_args, prep_t.canonical_args)
        self.assertEqual(prep_b.fingerprint, prep_t.fingerprint)
        self.assertNotEqual(prep_b.cache_key, prep_t.cache_key)
        self.assertEqual(set(prep_b.legacy_fingerprints), set(prep_t.legacy_fingerprints))

        bad_variants = (
            {"query": {"field": "logql", "templates": ['{environment="shop-lab",run_id="demo-one",service="master-api"}  | json | operation="POST /orders"']}},
            {"query": {"field": "logql", "templates": ['{environment="shop-lab",run_id="demo-one",service="master-api"} |= "<<id>>"']}},
            {"query": {"field": "logql", "templates": ['{environment="shop-lab",run_id="demo-one",service="master-api"} | json | operation="POST /orders" | unapproved_secret_col="x"']}},
            {"query": {"field": "logql", "templates": ['{environment="shop-lab",run_id="demo-one",service="master-api"} | json | shop_id="1"']}},
            {"query": {"field": "logql", "templates": ['{environment="shop-lab",run_id="demo-one",service="master-api"} | json | operation="POST /orders" | shop_id="999"']}},
            {"window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": 600}},
            {"rows": {"field": "limit", "maximum": 50}},
        )
        for patch_rule in bad_variants:
            with self.subTest(patch_rule=patch_rule), self.assertRaises(ValueError):
                bad_cfg = deepcopy(self.data["config"])
                bad_cfg["sources"]["logs"]["tools"]["orders_tmpl"].update(patch_rule)
                Profile.model_validate(bad_cfg)

        # lint and draft accept canonical mixed target
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "mixed.json"
            write_new(cfg_path, self.data["config"])
            lint_res = asyncio.run(execute(parser().parse_args(["lint", "--config", str(cfg_path)])))
            assert lint_res is not None
            self.assertEqual(lint_res["queryModes"], ["builder", "templates"])
        draft_spec = {
            "preset": VERSION_V2,
            "profile": "mixed",
            "groups": {"obs": "observability"},
            "sources": {"logs": {
                "group": "obs",
                "server": {"url": "https://logs.example.test/mcp"},
                "tools": {
                    "orders": {"kind": "logs", "description": "b", "target": "query_loki_logs", "queryMode": "builder",
                               "values": {"datasourceUid": ["shop-loki"]}, "window": {"start": "s", "end": "e"},
                               "rowsField": "limit", "queryField": "logql",
                               "queryBuilder": self.data["config"]["sources"]["logs"]["tools"]["orders"]["queryBuilder"]},
                    "orders_tmpl": {"kind": "logs", "description": "t", "target": "query_loki_logs", "queryMode": "templates",
                                    "values": {"datasourceUid": ["shop-loki"]}, "window": {"start": "s", "end": "e"},
                                    "rowsField": "limit",
                                    "query": {"field": "logql", "templates": ['{environment="shop-lab",run_id="demo-one",service="master-api"} | json | operation="POST /orders"']}},
                },
            }},
            "environments": {"all": ["logs__orders", "logs__orders_tmpl"]},
        }
        Profile.model_validate(draft(draft_spec))

    async def test_shared_dedup_retry_cache_pause_budget_and_accounting_v2(self) -> None:
        started, release = asyncio.Event(), asyncio.Event()
        reply = {"structuredContent": {"secret_token": "hidden", "ok": True}}

        async def slow_call(*_a: object) -> dict:
            if not started.is_set():
                started.set()
                await release.wait()
            return reply

        with patch("second_brain_gateway.wire.call", side_effect=slow_call):
            rt_b = Runtime(self.home, self.bundle, "builder_env")
            rt_t = Runtime(self.home, self.bundle, "tmpl_env")
            pending = asyncio.create_task(rt_b.invoke("logs__orders", self.b_args))
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                dup = await rt_t.invoke("logs__orders_tmpl", self.t_args)
                self.assertIn("gateway/duplicate.", str(dup))
            finally:
                release.set()
                await pending

        # Alias-specific cache & masking across builder and templates
        rt_all = Runtime(self.home, self.bundle, "all")
        with patch("second_brain_gateway.wire.call", return_value=reply) as call:
            b_out = await rt_all.invoke("logs__orders", self.b_args)
            t_out = await rt_all.invoke("logs__orders_tmpl", self.t_args)
            self.assertNotIn("hidden", str(b_out))
            self.assertIn("hidden", str(t_out))
            self.assertEqual(call.await_count, 2)

        # Shared retry_limit after 2 errors + legacy alias reservation + accounting_failed
        err_args_b = {**self.b_args, "limit": 9}
        err_args_t = {**self.t_args, "limit": 9}
        with patch("second_brain_gateway.wire.call", return_value={"isError": True}) as call:
            await rt_all.invoke("logs__orders", err_args_b)
            await rt_all.invoke("logs__orders_tmpl", err_args_t)
            locked = await rt_all.invoke("logs__orders", err_args_b)
            self.assertIn("gateway/retry_limit.", str(locked))
            self.assertEqual(call.await_count, 2)

        leg_args_b = {**self.b_args, "limit": 8}
        leg_args_t = {**self.t_args, "limit": 8}
        prep_t = self.bundle.prepare_call("all", "logs__orders_tmpl", leg_args_t)
        lease = api.reserve(self.home, self.bundle.revision, "logs", "orders_tmpl", digest(["logs__orders_tmpl", prep_t.upstream_args]))
        self.assertIn("gateway/duplicate.", str(await rt_all.invoke("logs__orders", leg_args_b)))
        api.finish(self.home, lease, "ok")

        with patch.object(api, "finish", side_effect=OSError("disk")), \
                patch("second_brain_gateway.wire.call", return_value=reply):
            acct = await rt_all.invoke("logs__orders", {**self.b_args, "limit": 7})
            self.assertIn("accounting_failed", acct["_meta"]["second-brain/warning"])
            self.assertEqual(len(acct["content"]), 1)

        # Pause, session_budget exhaustion, and stale revision
        st = api.status(self.home, self.vault)
        api.pause(self.home, self.vault, "logs", True, st["revision"])
        self.assertIn("gateway/paused.", str(await rt_all.invoke("logs__orders", {**self.b_args, "limit": 6})))
        api.pause(self.home, self.vault, "logs", False, api.status(self.home, self.vault)["revision"])

        low_budget = Bundle(_v2_shared_data(session_units=5))
        low_budget.install(self.home, self.vault, self.bundle.revision)
        self.assertIn("stale_profile", str(await rt_all.invoke("logs__orders", self.b_args)))
        rt_low = Runtime(self.home, low_budget, "builder_env")
        with patch("second_brain_gateway.wire.call", return_value=reply):
            await rt_low.invoke("logs__orders", self.b_args)
            self.assertIn("session_budget", str(await rt_low.invoke("logs__orders", {**self.b_args, "limit": 5})))
