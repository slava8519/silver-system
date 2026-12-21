"""Black-box acceptance tests for G2 logql-builder-v1, dual schemas, prepare_call, and lint."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from second_brain.gateway import api
from second_brain_gateway.builder import (
    LogQLBuilder,
    PolicyError,
    decode_canonical_logql,
    escape_logql_string,
    format_canonical_logql,
    is_canonical_logql,
    parse_canonical_logql,
)
from second_brain_gateway.bundle import Bundle, write_new
from second_brain_gateway.cli import cases, execute, parser
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION_V2
from second_brain_gateway.policy import Profile, RuleV2
from second_brain_gateway.runtime import Runtime

START, END = "2026-01-01T10:00:00Z", "2026-01-01T10:02:00Z"


def _builder_rule_dict(
    *,
    fmt: str = "json",
    fixed_labels: dict | None = None,
    allowed_services: list[str] | None = None,
    allowed_filters: dict | None = None,
    required_filters: list[str] | None = None,
    target: str | None = "query_loki_logs",
    query_field: str = "logql",
) -> dict:
    qb: dict = {
        "engine": "logql",
        "version": "logql-builder-v1",
        "format": fmt,
        "fixedLabels": fixed_labels or {"environment": "shop-lab", "run_id": "demo-one"},
        "allowedServices": allowed_services or ["master-api", "assembly"],
        "allowedFilters": (
            {"operation": ["POST /orders", 'GET /"quoted"\\path'], "shop_id": ["1", "2"], "item_count": ["2", "8"]}
            if allowed_filters is None and fmt == "json"
            else (allowed_filters or {})
        ),
        "requiredFilters": (["operation"] if required_filters is None and fmt == "json" else (required_filters or [])),
    }
    return {
        "kind": "logs",
        "queryMode": "builder",
        "target": target,
        "description": "Search service logs via closed builder",
        "cost": 5,
        "timeout": 15,
        "cacheSeconds": 15,
        "maxBytes": 131072,
        "responseFormat": "json",
        "redact": ["authorization"],
        "textFields": ["data[].line"],
        "redactText": {
            "ruleset": "text-v1",
            "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
            "customKeyNames": [],
            "nationalIdProfiles": ["ru_snils", "ru_inn"],
            "preserveHexIds": True,
            "maxDepth": 32,
            "maxDecodedBytes": 524288,
        },
        "values": {"datasourceUid": ["shop-loki"]},
        "window": {"start": "startRfc3339", "end": "endRfc3339", "seconds": 300},
        "rows": {"field": "limit", "maximum": 25},
        "queryField": query_field,
        "queryBuilder": qb,
    }


def _builder_bundle(
    rule_overrides: dict | None = None,
    *,
    profile_name: str = "study",
    with_trace: bool = False,
    upstream_override: dict | None = None,
) -> tuple[Bundle, dict]:
    rule_data = _builder_rule_dict()
    if rule_overrides:
        rule_data.update(rule_overrides)
    upstream = upstream_override or {
        "name": rule_data.get("target") or "orders",
        "inputSchema": {
            "type": "object",
            "required": ["datasourceUid", "startRfc3339", "endRfc3339", "limit", "logql"],
            "properties": {
                "datasourceUid": {"type": "string"},
                "startRfc3339": {"type": "string"},
                "endRfc3339": {"type": "string"},
                "limit": {"type": "integer", "maximum": 25},
                "logql": {"type": "string"},
            },
            "additionalProperties": False,
        },
    }
    tools: dict = {"orders": rule_data}
    catalog: dict = {"logs__orders": upstream}
    env_tools = ["logs__orders"]
    sources: dict = {
        "logs": {"group": "observability", "server": {"url": "https://logs.example.test/mcp"}, "tools": tools},
    }
    if with_trace:
        trace_rule = {
            "kind": "trace",
            "queryMode": "none",
            "target": "get_tempo_trace",
            "description": "Read trace by exact 32-hex ID",
            "cost": 2,
            "responseFormat": "json",
            "redactText": {
                "ruleset": "text-v1",
                "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
                "nationalIdProfiles": ["ru_snils", "ru_inn"],
                "maxDepth": 32,
                "maxDecodedBytes": 524288,
            },
            "values": {"datasourceUid": ["shop-tempo"]},
            "tokens": {"trace_id": "trace"},
            "window": {"start": "start", "end": "end", "seconds": 1800},
        }
        sources["traces"] = {
            "group": "observability",
            "server": {"url": "https://traces.example.test/mcp"},
            "tools": {"by_id": trace_rule},
        }
        catalog["traces__by_id"] = {
            "name": "get_tempo_trace",
            "inputSchema": {
                "type": "object",
                "required": ["datasourceUid", "trace_id", "start", "end"],
                "properties": {
                    "datasourceUid": {"type": "string"},
                    "trace_id": {"type": "string"},
                    "start": {"type": "string"},
                    "end": {"type": "string"},
                },
            },
        }
        env_tools.append("traces__by_id")

    config = {
        "policyVersion": VERSION_V2,
        "profile": profile_name,
        "sessionUnits": 180,
        "groups": {"observability": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
        "sources": sources,
        "environments": {"delivery": env_tools},
    }
    return Bundle({"config": config, "catalog": catalog}), config


class BuilderGrammarAndModelTests(unittest.TestCase):
    def test_generic_fixed_labels_json_and_raw_modes(self) -> None:
        generic = LogQLBuilder.model_validate({
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "json",
            "fixedLabels": {"cluster": "prod-eu", "namespace": "payments"},
            "allowedServices": ["checkout"],
            "allowedFilters": {"level": ["error", "warn"]},
            "requiredFilters": [],
        })
        self.assertEqual(
            generic.compile("checkout"),
            '{cluster="prod-eu",namespace="payments",service="checkout"} | json',
        )
        self.assertEqual(
            generic.compile("checkout", {}),
            '{cluster="prod-eu",namespace="payments",service="checkout"} | json',
        )
        self.assertEqual(
            generic.compile("checkout", {"level": "error"}),
            '{cluster="prod-eu",namespace="payments",service="checkout"} | json | level="error"',
        )

        raw = LogQLBuilder.model_validate({
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "raw",
            "fixedLabels": {"environment": "shop-lab", "run_id": "demo-one"},
            "allowedServices": ["kube-state"],
        })
        self.assertEqual(raw.compile("kube-state"), '{environment="shop-lab",run_id="demo-one",service="kube-state"}')
        with self.assertRaises(ValueError):
            LogQLBuilder.model_validate({
                "engine": "logql",
                "version": "logql-builder-v1",
                "format": "raw",
                "fixedLabels": {"environment": "shop-lab"},
                "allowedServices": ["kube-state"],
                "allowedFilters": {"op": ["x"]},
            })

    def test_canonical_serializer_escaping_control_chars_and_decoder(self) -> None:
        qb = LogQLBuilder.model_validate(_builder_rule_dict()["queryBuilder"])
        emitted = qb.compile(
            "master-api",
            {"shop_id": "2", "operation": 'GET /"quoted"\\path', "item_count": "8"},
        )
        expected = (
            '{environment="shop-lab",run_id="demo-one",service="master-api"} '
            '| json | item_count="8" | operation="GET /\\"quoted\\"\\\\path" | shop_id="2"'
        )
        self.assertEqual(emitted, expected)
        sel, has_json, flts = parse_canonical_logql(emitted)
        self.assertTrue(has_json)
        self.assertEqual(sel, {"environment": "shop-lab", "run_id": "demo-one", "service": "master-api"})
        self.assertEqual(flts, [("item_count", "8"), ("operation", 'GET /"quoted"\\path'), ("shop_id", "2")])
        self.assertEqual(format_canonical_logql(sel, has_json, flts), emitted)

        for ctrl in ("\x00", "\n", "\r", "\t", "\x7f"):
            with self.subTest(ctrl=repr(ctrl)):
                with self.assertRaises(PolicyError) as ctx:
                    escape_logql_string("a" + ctrl + "b")
                self.assertEqual(ctx.exception.detail, "query_syntax")
                with self.assertRaises(ValueError):
                    LogQLBuilder.model_validate({
                        "engine": "logql",
                        "version": "logql-builder-v1",
                        "fixedLabels": {"env": "prod"},
                        "allowedServices": ["api"],
                        "allowedFilters": {"op": ["a" + ctrl]},
                    })

        malformed = (
            '{environment="shop-lab"} |= "trace"',
            '{environment="shop-lab"} |~ "err.*"',
            '{service="master-api",environment="shop-lab"} | json',
            '{environment="shop-lab",service="master-api"} | json | shop_id="1" | item_count="2"',
            '{environment="shop-lab",service="master-api"} | json | line_format "{{.x}}"',
            '{environment="shop-lab",service="master-api"}  | json',
            '{environment="shop-lab",service="master-api"} | json | op="bad\nval"',
            "x" * 4097,
        )
        for bad in malformed:
            with self.subTest(bad=bad[:60]):
                self.assertFalse(is_canonical_logql(bad))
                with self.assertRaises(PolicyError):
                    decode_canonical_logql(bad)

        # queryMode="ast" rejected in RuleV2 and Profile
        with self.assertRaises(ValueError):
            RuleV2.model_validate({**_builder_rule_dict(), "queryMode": "ast"})


class BuilderSchemasAndPrepareCallTests(unittest.IsolatedAsyncioTestCase):
    def test_tools_list_hides_query_field_and_builder_internals(self) -> None:
        bundle, _ = _builder_bundle()
        defn, = bundle.exposed("delivery")
        self.assertEqual(defn["name"], "logs__orders")
        schema = defn["inputSchema"]
        props = schema["properties"]
        self.assertEqual(set(props), {"datasourceUid", "startRfc3339", "endRfc3339", "limit", "service", "filters"})
        self.assertEqual(props["service"], {"type": "string", "enum": ["master-api", "assembly"]})
        self.assertFalse(props["filters"]["additionalProperties"])
        self.assertEqual(props["filters"]["required"], ["operation"])
        self.assertNotIn("logql", json.dumps(defn))
        self.assertNotIn("fixedLabels", json.dumps(defn))
        self.assertNotIn("queryBuilder", json.dumps(defn))

        # When allowedFilters is empty (json or raw), filters property is omitted completely
        raw_bundle, _ = _builder_bundle({"queryBuilder": _builder_rule_dict(fmt="raw")["queryBuilder"]})
        raw_props = raw_bundle.exposed("delivery")[0]["inputSchema"]["properties"]
        self.assertNotIn("filters", raw_props)
        self.assertNotIn("logql", raw_props)

    async def test_unified_prepare_call_precedence_limits_and_trace_flow(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home, vault = root / "home", root / "vault"
            vault.mkdir()
            bundle, _ = _builder_bundle(with_trace=True)
            bundle.install(home, vault, "")
            rt = Runtime(home, bundle, "delivery")

            valid = {
                "datasourceUid": "shop-loki",
                "startRfc3339": START,
                "endRfc3339": END,
                "limit": 5,
                "service": "master-api",
                "filters": {"operation": "POST /orders", "shop_id": "2"},
            }
            prep = bundle.prepare_call("delivery", "logs__orders", valid)
            self.assertEqual(
                prep.upstream_args["logql"],
                '{environment="shop-lab",run_id="demo-one",service="master-api"} | json | operation="POST /orders" | shop_id="2"',
            )
            self.assertNotIn("service", prep.upstream_args)
            self.assertNotIn("filters", prep.upstream_args)

            # Precedence: unknown route (scope) -> arguments -> scope (service/values) -> rows -> window -> query
            bad_cases = (
                ("logs__missing", valid, "scope", ""),
                ("logs__orders", {**valid, "filters": {}}, "arguments", ""),
                ("logs__orders", {**valid, "filters": {"operation": "POST /orders", "extra": "1"}}, "arguments", ""),
                ("logs__orders", {**valid, "logql": "{injected}"}, "arguments", ""),
                ("logs__orders", {**valid, "service": "courier", "limit": 99, "endRfc3339": "2026-01-01T12:00:00Z"}, "scope", ""),
                ("logs__orders", {**valid, "limit": 26, "endRfc3339": "2026-01-01T12:00:00Z"}, "rows", ""),
                ("logs__orders", {**valid, "limit": True}, "rows", ""),
                ("logs__orders", {**valid, "endRfc3339": "2026-01-01T12:00:00Z"}, "window", ""),
                ("logs__orders", {**valid, "filters": {"operation": "DROP TABLE"}}, "query", "query_syntax"),
                ("logs__orders", {**valid, "filters": {"operation": "a\nb"}}, "query", "query_syntax"),
            )
            for tool, args, exp_reason, exp_detail in bad_cases:
                with self.subTest(tool=tool, exp_reason=exp_reason, args=args):
                    with self.assertRaises(ValueError) as ctx:
                        bundle.prepare_call("delivery", tool, args)
                    self.assertEqual(str(ctx.exception), exp_reason)
                    self.assertEqual(getattr(ctx.exception, "detail", None) or "", exp_detail)

            # Check cli.cases + Runtime.invoke match prepare_call decisions and store base "query" in ledger
            check_payload = {
                "cases": [
                    {"tool": "logs__orders", "arguments": valid, "expect": "allow"},
                    {
                        "tool": "logs__orders",
                        "arguments": {**valid, "filters": {"operation": "DROP TABLE"}},
                        "expect": "deny",
                        "expectReason": "query",
                        "expectDetail": "query_syntax",
                    },
                ]
            }
            self.assertTrue(cases(bundle, "delivery", check_payload)["ok"])

            with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
                denied = await rt.invoke("logs__orders", {**valid, "filters": {"operation": "DROP TABLE"}})
                self.assertTrue(denied["isError"])
                self.assertIn("gateway/query.query_syntax.", denied["content"][0]["text"])
                self.assertNotIn("DROP TABLE", json.dumps(denied))
                call.assert_not_awaited()

                # traces__by_id continues working without a new query language
                call.return_value = {"structuredContent": {"trace": "ok"}}
                trace_res = await rt.invoke(
                    "traces__by_id",
                    {"datasourceUid": "shop-tempo", "trace_id": "a" * 32, "start": START, "end": END},
                )
                self.assertEqual(trace_res["structuredContent"], {"trace": "ok"})

            status_rep = api.status(home, vault)
            reasons = [e.get("reason") for e in status_rep["events"]]
            self.assertIn("query", reasons)
            self.assertNotIn("query_syntax", reasons)
            self.assertEqual(status_rep["sources"][0]["denied"], 1)
            self.assertNotIn("DROP TABLE", json.dumps(status_rep))

    def test_4096_query_limit_65536_input_limit_and_lint_cli(self) -> None:
        # 4096-char compiled query limit -> PolicyError("query", "query_limit")
        long_labels = {f"lbl_{i:02d}_" + "a" * 55: "v" * 96 for i in range(16)}
        long_filters = {f"flt_{i}_" + "b" * 56: ["w" * 128] for i in range(8)}
        big_qb = {
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "json",
            "fixedLabels": long_labels,
            "allowedServices": ["svc"],
            "allowedFilters": long_filters,
            "requiredFilters": list(long_filters),
        }
        big_bundle, _ = _builder_bundle({"queryBuilder": big_qb})
        big_args = {
            "datasourceUid": "shop-loki",
            "startRfc3339": START,
            "endRfc3339": END,
            "limit": 5,
            "service": "svc",
            "filters": {k: vals[0] for k, vals in long_filters.items()},
        }
        with self.assertRaises(PolicyError) as ctx_lim:
            big_bundle.prepare_call("delivery", "logs__orders", big_args)
        self.assertEqual((ctx_lim.exception.reason, ctx_lim.exception.detail), ("query", "query_limit"))

        # 65536-byte input limit -> ValueError("arguments")
        bundle, config = _builder_bundle()
        with self.assertRaisesRegex(ValueError, "^arguments$"):
            bundle.prepare_call("delivery", "logs__orders", {"datasourceUid": "x" * 66000})

        # lint CLI validates schemas, customKeyNames, builder self-check, and shop-lab fixedLabels
        with TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "v2.json"
            write_new(cfg_path, config)
            lint_res = asyncio.run(execute(parser().parse_args(["lint", "--config", str(cfg_path)])))
            assert lint_res is not None
            self.assertTrue(lint_res["ok"])
            self.assertEqual(lint_res["policyVersion"], VERSION_V2)
            self.assertEqual(lint_res["queryModes"], ["builder"])
            self.assertIn("logs__orders", lint_res["limits"])
            self.assertNotIn("url", json.dumps(lint_res))

            bad_shop = deepcopy(config)
            bad_shop["profile"] = "delivery-lab"
            bad_shop["sources"]["logs"]["tools"]["orders"]["queryBuilder"]["fixedLabels"] = {"environment": "shop-lab"}
            bad_path = Path(tmp) / "bad_shop.json"
            write_new(bad_path, bad_shop)
            with self.assertRaisesRegex(ValueError, "^fixedLabels$"):
                asyncio.run(execute(parser().parse_args(["lint", "--config", str(bad_path)])))


if __name__ == "__main__":
    unittest.main()
