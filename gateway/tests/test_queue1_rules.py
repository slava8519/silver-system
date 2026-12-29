"""Queue 1 unit and integration tests for R2.1, R2.2, R2.4a, and R3.1 anti-recursion."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from second_brain.gateway import api
from second_brain_gateway.bundle import Bundle, pin, write_new
from second_brain_gateway.cli import execute, parser
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION, VERSION_V2, defaults
from second_brain_gateway.draft import draft
from second_brain_gateway.external import check_identity, check_launch, check_route
from second_brain_gateway.policy import Profile, Rule
from second_brain_gateway.policy_v2 import RuleV2, is_pagination_field
from second_brain_gateway.runtime import Runtime, clean


def _redact_text() -> dict:
    return {
        "ruleset": "text-v1",
        "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
        "customKeyNames": [],
        "nationalIdProfiles": ["ru_snils", "ru_inn"],
        "preserveHexIds": True,
        "maxDepth": 32,
        "maxDecodedBytes": 524288,
    }


def _base_v2_spec(tools: dict, *, group_kind: str = "observability") -> dict:
    return {
        "preset": VERSION_V2,
        "profile": "q1-study",
        "groups": {"g": group_kind},
        "sources": {"src": {"group": "g", "server": {"url": "https://api.example.test/mcp"}, "tools": tools}},
        "environments": {"dev": [f"src__{name}" for name in tools]},
    }


def _base_rule_v2(**overrides: object) -> dict:
    rule: dict = {
        "kind": "records",
        "queryMode": "none",
        "description": "Read collection",
        "cost": 2,
        "responseFormat": "json",
        "redactText": _redact_text(),
        "scopeFields": ["team"],
        "values": {"team": ["demo-a"]},
    }
    rule.update(overrides)
    return rule


class R21RecordsAndScopeTests(unittest.TestCase):
    def test_defaults_v1_unchanged_and_v2_includes_records(self) -> None:
        v1 = defaults(VERSION)
        self.assertNotIn("records", v1["tools"])
        self.assertNotIn("supportedKinds", v1)
        v2 = defaults(VERSION_V2)
        self.assertEqual(
            v2["tools"]["records"],
            {"cost": 2, "timeout": 15, "maxBytes": 131072, "windowSeconds": 2678400,
             "rows": 100, "stepSeconds": 0, "lines": 0},
        )
        self.assertIn("records", v2["supportedKinds"])

    def test_is_pagination_field_word_boundaries(self) -> None:
        for positive in ("page", "pageNumber", "page_num", "nextPageToken", "nextCursor",
                         "pageOffset", "row_offset", "after", "before", "PAGE_INDEX"):
            self.assertTrue(is_pagination_field(positive), positive)
        for negative in ("homepage", "pageTitle", "timezoneOffset", "pageSize", "cursorId", "team"):
            self.assertFalse(is_pagination_field(negative), negative)

    def test_records_and_metrics_none_via_draft_and_rule_v2(self) -> None:
        spec = _base_v2_spec(
            {
                "collection": {
                    "kind": "records",
                    "queryMode": "none",
                    "description": "Team records",
                    "scopeFields": ["team"],
                    "values": {"team": ["demo-a"], "page": [1, 2], "pageTitle": ["overview"]},
                    "rowsField": "limit",
                    "window": {"start": "from", "end": "to"},
                    "redact": ["email"],
                    "textFields": ["items[].title"],
                },
                "by_cursor": {
                    "kind": "records",
                    "description": "Cursor records",
                    "scopeFields": ["team_id"],
                    "tokens": {"team_id": "id", "nextCursor": "id"},
                    "rowsField": "limit",
                },
                "aggregate_metrics": {
                    "kind": "metrics",
                    "queryMode": "none",
                    "description": "Aggregate panel without step",
                    "scopeFields": ["panel"],
                    "values": {"panel": ["latency"]},
                    "window": {"start": "from", "end": "to"},
                },
            },
            group_kind="local",
        )
        # local group is refused when metrics is present
        with self.assertRaisesRegex(ValueError, "scope"):
            draft(spec)

        # records alone works in local, observability, or other
        rec_only = _base_v2_spec(
            {"collection": spec["sources"]["src"]["tools"]["collection"],
             "by_cursor": spec["sources"]["src"]["tools"]["by_cursor"]},
            group_kind="local",
        )
        cfg = draft(rec_only)
        p = Profile.model_validate(cfg)
        col_rule = p.rule("src__collection")
        self.assertNotIn("scopeFields", col_rule.input_schema()["properties"])
        col_rule.check({"team": "demo-a", "page": 2, "pageTitle": "overview", "limit": 100,
                        "from": "2026-01-01T00:00:00Z", "to": "2026-01-31T00:00:00Z"})
        with self.assertRaisesRegex(ValueError, "rows"):
            col_rule.check({"team": "demo-a", "page": 1, "pageTitle": "overview", "limit": 101,
                            "from": "2026-01-01T00:00:00Z", "to": "2026-01-31T00:00:00Z"})

        # metrics/none + records work together in observability
        obs_cfg = draft(_base_v2_spec(spec["sources"]["src"]["tools"], group_kind="observability"))
        obs_p = Profile.model_validate(obs_cfg)
        agg_rule = obs_p.rule("src__aggregate_metrics")
        self.assertNotIn("scopeFields", agg_rule.input_schema()["properties"])
        self.assertNotIn("stepField", agg_rule.input_schema()["properties"])
        agg_rule.check({"panel": "latency", "from": "2026-01-01T00:00:00Z", "to": "2026-01-01T00:30:00Z"})

    def test_scope_pagination_and_collision_parity_draft_and_rulev2(self) -> None:
        # Missing scopeFields on records/none or metrics/none
        with self.assertRaises(ValueError):
            RuleV2.model_validate(_base_rule_v2(scopeFields=[]))
        with self.assertRaises(ValueError):
            RuleV2.model_validate(_base_rule_v2(
                kind="metrics", scopeFields=[], window={"start": "s", "end": "e", "seconds": 1800},
            ))
        with self.assertRaises(ValueError):
            draft(_base_v2_spec({"rec": {"kind": "records", "description": "r", "values": {"team": ["a"]}}}))

        # Identical pagination validation in RecordsV2 and RuleV2
        bad_pagination = [
            {"values": {"team": ["a"], "page": [1]}, "rows": None, "rowsField": None},
            {"values": {"team": ["a"], "page": [0]}, "rows": {"field": "limit", "maximum": 10}, "rowsField": "limit"},
            {"values": {"team": ["a"], "page": [True]}, "rows": {"field": "limit", "maximum": 10}, "rowsField": "limit"},
            {"values": {"team": ["a"], "page": ["*"]}, "rows": {"field": "limit", "maximum": 10}, "rowsField": "limit"},
            {"values": {"team": ["a"], "page": [1]}, "scopeFields": ["team", "page"],
             "rows": {"field": "limit", "maximum": 10}, "rowsField": "limit"},
            {"values": {"team": ["a"]}, "tokens": {"page": "id"},
             "rows": {"field": "limit", "maximum": 10}, "rowsField": "limit"},
        ]
        for case in bad_pagination:
            with self.subTest(case=case):
                r_patch = {k: v for k, v in case.items() if k != "rowsField"}
                with self.assertRaises(ValueError):
                    RuleV2.model_validate(_base_rule_v2(**r_patch))
                d_patch = {k: v for k, v in case.items() if k != "rows" and v is not None}
                with self.assertRaises(ValueError):
                    draft(_base_v2_spec({"rec": {"kind": "records", "description": "r", "scopeFields": ["team"], **d_patch}}))

        # RuleV2 rejects pagination field in integers
        with self.assertRaises(ValueError):
            RuleV2.model_validate(_base_rule_v2(
                integers=[{"field": "page", "minimum": 1, "maximum": 5}],
                rows={"field": "limit", "maximum": 10},
            ))

        # Wildcards rejected when scopeFields / metrics-none / records-none
        for wc in ("", " ", "*", ".*"):
            with self.assertRaises(ValueError):
                RuleV2.model_validate(_base_rule_v2(values={"team": [wc]}))

        # _expand_common preserves tokens without overwriting traceField/shaField and rejects collisions
        trace_cfg = draft(_base_v2_spec({
            "tr": {
                "kind": "trace",
                "description": "Trace with extra token",
                "tokens": {"tenant": "id"},
                "optional": ["tenant"],
                "scopeFields": ["env"],
                "values": {"env": ["prod"]},
                "window": {"start": "s", "end": "e"},
                "traceField": "trace_id",
            },
        }))
        tr_rule = Profile.model_validate(trace_cfg).rule("src__tr")
        self.assertEqual(tr_rule.tokens, {"tenant": "id", "trace_id": "trace"})
        self.assertEqual(tr_rule.optional, ["tenant"])
        self.assertEqual(tr_rule.scopeFields, ["env"])

        with self.assertRaises(ValueError):
            draft(_base_v2_spec({
                "tr": {
                    "kind": "trace",
                    "description": "Collision with traceField",
                    "tokens": {"trace_id": "id"},
                    "window": {"start": "s", "end": "e"},
                    "traceField": "trace_id",
                },
            }))

    def test_incomplete_meta_and_cache(self) -> None:
        rule = RuleV2.model_validate(_base_rule_v2(rows={"field": "limit", "maximum": 10}))
        # Explicit markers
        for payload in (
            {"structuredContent": {"items": [1], "incomplete": True}},
            {"structuredContent": {"items": [1], "hasMore": True}},
            {"structuredContent": {"items": [1], "has_more": True}},
            {"structuredContent": {"items": [1], "nextCursor": "c2"}},
            {"structuredContent": {"items": [1], "nextPageToken": "tok"}},
            {"structuredContent": {"items": [1, 2, 3]}},
            {"structuredContent": {"custom": [1, 2, 3]}},
            {"content": [{"type": "text", "text": json.dumps([1, 2, 3])}]},
        ):
            res = clean(payload, rule, requested_rows=3)
            self.assertTrue(res["_meta"]["second-brain/incomplete"], payload)

        # Explicit termination overrides full length
        for payload in (
            {"structuredContent": {"items": [1, 2, 3], "hasMore": False}},
            {"structuredContent": {"items": [1, 2, 3], "has_more": False}},
            {"structuredContent": {"items": [1, 2, 3], "incomplete": False}},
            {"structuredContent": {"items": [1, 2, 3], "nextCursor": ""}},
            {"structuredContent": {"items": [1, 2, 3], "nextCursor": None}},
            {"structuredContent": {"items": [1, 2]}},
        ):
            res = clean(payload, rule, requested_rows=3)
            self.assertNotIn("second-brain/incomplete", res.get("_meta", {}), payload)

        # Preserved alongside redactions and re-checked against maxBytes
        redacted_rule = RuleV2.model_validate(_base_rule_v2(
            rows={"field": "limit", "maximum": 10}, redact=["secret"], maxBytes=256,
            redactText={**_redact_text(), "maxDecodedBytes": 1024},
        ))
        res_red = clean({"structuredContent": {"items": [{"secret": "x", "id": 1}, {"id": 2}]}},
                        redacted_rule, requested_rows=2)
        self.assertTrue(res_red["_meta"]["second-brain/incomplete"])
        self.assertEqual(res_red["_meta"]["second-brain/redactions"]["FIELD_REMOVED"], 1)

        # Runtime passes requested_rows=args[limit] and keeps _meta["second-brain/incomplete"] on cache hit
        async def run_runtime() -> None:
            with TemporaryDirectory() as tmp:
                base = Path(tmp).resolve()
                home, vault = base / "home", base / "vault"
                vault.mkdir()
                cfg = draft(_base_v2_spec({
                    "rec": {
                        "kind": "records",
                        "description": "Records",
                        "scopeFields": ["team"],
                        "values": {"team": ["demo-a"]},
                        "rowsField": "limit",
                    },
                }))
                cfg["sources"]["src"]["tools"]["rec"]["cacheSeconds"] = 30
                cat = {"src__rec": {"name": "rec", "inputSchema": {
                    "type": "object", "required": ["team", "limit"],
                    "properties": {"team": {"type": "string"}, "limit": {"type": "integer"}},
                }}}
                bundle = Bundle({"config": cfg, "catalog": cat})
                bundle.install(home, vault, "")
                rt = Runtime(home, bundle, "dev")
                with patch("second_brain_gateway.wire.call", new_callable=AsyncMock) as call:
                    call.return_value = {"structuredContent": {"items": [{"id": 1}, {"id": 2}]}}
                    first = await rt.invoke("src__rec", {"team": "demo-a", "limit": 2})
                    second = await rt.invoke("src__rec", {"team": "demo-a", "limit": 2})
                    call.assert_awaited_once()
                    self.assertTrue(first["_meta"]["second-brain/incomplete"])
                    self.assertTrue(second["_meta"]["second-brain/incomplete"])
                    self.assertIn("second-brain/cacheAgeSeconds", second["_meta"])

        asyncio.run(run_runtime())


class R22StepAndR24aBaselineAndAntiRecursionTests(unittest.TestCase):
    def test_step_range_and_legacy_lint_pin(self) -> None:
        spec = _base_v2_spec({
            "panels": {
                "kind": "metrics",
                "queryMode": "none",
                "description": "Metric panels",
                "scopeFields": ["panel"],
                "values": {"panel": ["latency"]},
                "window": {"start": "from", "end": "to"},
                "stepField": "resolution",
                "stepRange": {"minimum": 5, "maximum": 86400},
            },
            "tmpl_86400": {
                "kind": "metrics",
                "queryMode": "templates",
                "description": "Daily step",
                "values": {"ds": ["prom"]},
                "query": {"field": "expr", "templates": ["up"]},
                "window": {"start": "from", "end": "to"},
                "stepField": "resolution",
                "stepSeconds": 86400,
            },
        })
        cfg = draft(spec)
        p = Profile.model_validate(cfg)
        panels = p.rule("src__panels")
        self.assertNotIn("stepField", panels.input_schema()["properties"])
        panels.check({"panel": "latency", "from": "2026-01-01T00:00:00Z", "to": "2026-01-01T00:10:00Z", "resolution": 5})
        panels.check({"panel": "latency", "from": "2026-01-01T00:00:00Z", "to": "2026-01-01T00:10:00Z", "resolution": 86400})
        for bad_step in (4, 86401, True, "15", 15.0):
            with self.assertRaisesRegex(ValueError, "arguments"):
                panels.check({"panel": "latency", "from": "2026-01-01T00:00:00Z", "to": "2026-01-01T00:10:00Z", "resolution": bad_step})

        # Invalid step configurations in draft & RuleV2
        for bad_tool in (
            {"stepField": "res", "stepSeconds": 15, "stepRange": {"minimum": 15, "maximum": 60}},
            {"stepField": "res"},
            {"stepSeconds": 15},
            {"stepField": "res", "stepRange": {"minimum": 300, "maximum": 60}},
            {"stepField": "res", "stepSeconds": 86401},
        ):
            with self.subTest(bad_tool=bad_tool), self.assertRaises(ValueError):
                draft(_base_v2_spec({
                    "m": {
                        "kind": "metrics", "queryMode": "none", "description": "m",
                        "scopeFields": ["p"], "values": {"p": ["a"]},
                        "window": {"start": "s", "end": "e"}, **bad_tool,
                    },
                }))
        with self.assertRaises(ValueError):
            RuleV2.model_validate(_base_rule_v2(
                kind="metrics", queryMode="templates", stepField="res",
                values={"ds": ["prom"], "res": [True]},
                query={"field": "expr", "templates": ["up"]},
                window={"start": "s", "end": "e", "seconds": 1800},
            ))

        # v1 Metrics stays <= 1800
        with self.assertRaises(ValueError):
            draft({
                "preset": VERSION, "profile": "v1", "groups": {"g": "observability"},
                "sources": {"s": {"group": "g", "server": {"url": "https://a.test/mcp"}, "tools": {
                    "m": {"kind": "metrics", "description": "m", "values": {"ds": ["p"]},
                          "query": {"field": "expr", "templates": ["up"]},
                          "window": {"start": "s", "end": "e"}, "stepField": "step", "stepSeconds": 1801},
                }}},
                "environments": {"dev": ["s__m"]},
            })

        # Legacy metrics/templates without stepField loads, lint sets stepReviewRequired, pin rejects ambiguous
        legacy_rule = {
            "kind": "metrics", "queryMode": "templates", "description": "legacy", "cost": 3,
            "responseFormat": "json", "redactText": _redact_text(),
            "values": {"ds": ["prom"], "step": [15]},
            "query": {"field": "expr", "templates": ["up"]},
            "window": {"start": "s", "end": "e", "seconds": 1800},
        }
        legacy_cfg = {
            "policyVersion": VERSION_V2, "profile": "leg",
            "groups": {"g": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
            "sources": {"s": {"group": "g", "server": {"url": "https://a.test/mcp"}, "tools": {"m": legacy_rule}}},
            "environments": {"dev": ["s__m"]},
        }
        with TemporaryDirectory() as tmp:
            p_path = Path(tmp) / "leg.json"
            write_new(p_path, legacy_cfg)
            lint_res = asyncio.run(execute(parser().parse_args(["lint", "--config", str(p_path)])))
            assert lint_res is not None
            self.assertTrue(lint_res["limits"]["s__m"]["stepReviewRequired"])
            self.assertEqual(lint_res["limits"]["s__m"]["baselineWindowSeconds"], 0)

        ambiguous_cfg = deepcopy(legacy_cfg)
        ambiguous_cfg["sources"]["s"]["tools"]["m"]["values"]["other_step"] = [60]
        with patch("second_brain_gateway.wire.discover", new_callable=AsyncMock) as disc:
            with self.assertRaisesRegex(ValueError, "policy"):
                asyncio.run(pin(ambiguous_cfg))
            disc.assert_not_awaited()

    def test_baseline_window_schemas_checks_shared_targets_and_manifest(self) -> None:
        spec = _base_v2_spec({
            "compare": {
                "kind": "metrics",
                "queryMode": "none",
                "description": "Compare",
                "scopeFields": ["panel"],
                "values": {"panel": ["latency"]},
                "window": {"start": "from", "end": "to"},
                "baselineWindow": {"start": "priorFrom", "end": "priorTo"},
                "optional": ["priorFrom", "priorTo"],
                "stepField": "resolution",
                "stepRange": {"minimum": 15, "maximum": 300},
            },
        })
        cfg = draft(spec)
        p = Profile.model_validate(cfg)
        rule = p.rule("src__compare")
        schema = rule.input_schema()
        self.assertEqual(schema["dependentRequired"], {"priorFrom": ["priorTo"], "priorTo": ["priorFrom"]})
        self.assertFalse(schema["additionalProperties"])
        base = {"panel": "latency", "from": "2026-01-01T10:00:00Z", "to": "2026-01-01T10:10:00Z", "resolution": 30}
        rule.check(base)
        rule.check({**base, "priorFrom": "2026-01-01T09:00:00Z", "priorTo": "2026-01-01T09:30:00Z"})
        with self.assertRaisesRegex(ValueError, "^window$"):
            rule.check({**base, "priorFrom": "2026-01-01T09:00:00Z"})
        with self.assertRaisesRegex(ValueError, "^window$"):
            rule.check({**base, "priorFrom": "2026-01-01T09:00:00Z", "priorTo": "2026-01-01T09:30:00.000000001Z"})

        # Partial optional rejected; forbidden on metadata/code/v1
        with self.assertRaises(ValueError):
            draft(_base_v2_spec({
                "bad": {**spec["sources"]["src"]["tools"]["compare"], "optional": ["priorFrom"]},
            }))
        with self.assertRaises(ValueError):
            draft(_base_v2_spec({
                "meta": {"kind": "metadata", "description": "m", "values": {"id": ["1"]},
                         "baselineWindow": {"start": "a", "end": "b"}},
            }))
        with self.assertRaises(ValueError):
            Rule.model_validate({"description": "v1", "cost": 1, "values": {"a": ["x"]},
                                 "window": {"start": "s", "end": "e", "seconds": 60},
                                 "baselineWindow": {"start": "ps", "end": "pe", "seconds": 60}})

        # Manifest keeps exact keys and maxWindow = max(window, baselineWindow)
        manifest = p.manifest("a" * 64)
        tool_m = manifest["sources"][0]["tools"][0]
        self.assertEqual(set(tool_m), {"name", "cost", "timeout", "maxWindow", "maxRows"})
        self.assertEqual(tool_m["maxWindow"], 1800)

        # Shared-target baselineWindow incompatibilities (none/none & templates/templates)
        bw_cfg = deepcopy(cfg)
        other_rule = deepcopy(bw_cfg["sources"]["src"]["tools"]["compare"])
        other_rule["target"] = "compare_target"
        bw_cfg["sources"]["src"]["tools"]["compare"]["target"] = "compare_target"
        other_rule["baselineWindow"]["seconds"] = 3600
        bw_cfg["sources"]["src"]["tools"]["compare_wide"] = other_rule
        bw_cfg["environments"]["dev"].append("src__compare_wide")
        with self.assertRaisesRegex(ValueError, "policy"):
            Profile.model_validate(bw_cfg)

        req_cfg = deepcopy(cfg)
        req_cfg["sources"]["src"]["tools"]["compare"]["target"] = "compare_target"
        req_other = deepcopy(req_cfg["sources"]["src"]["tools"]["compare"])
        req_other["optional"] = []
        req_cfg["sources"]["src"]["tools"]["compare_req"] = req_other
        req_cfg["environments"]["dev"].append("src__compare_req")
        with self.assertRaisesRegex(ValueError, "policy"):
            Profile.model_validate(req_cfg)

    def test_anti_recursion_gateway_suffixes_and_target_components(self) -> None:
        for bad in ("second-brain-gateway", "second-brain-gateway-qa", "second-brain-gateway-catalog-test"):
            with self.assertRaisesRegex(ValueError, "local_source"):
                check_identity(bad)
            with self.assertRaisesRegex(ValueError, "local_source"):
                check_launch(f"/usr/local/bin/{bad}", [])
            with self.assertRaisesRegex(ValueError, "local_source"):
                check_route(bad, "read", set())
            with self.assertRaisesRegex(ValueError, "local_source"):
                check_route("ext", bad, set())
            with self.assertRaisesRegex(ValueError, "local_source"):
                check_route("ext", f"ns__{bad}", set())
            with self.assertRaisesRegex(ValueError, "local_source"):
                check_route("ext", f"{bad}__read", set())
        check_route("ext", "read_records", set())


if __name__ == "__main__":
    unittest.main()
