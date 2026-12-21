"""Preset expansion is offline and produces ordinary policies with finite, mandatory fields."""
from __future__ import annotations

import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_gateway.bundle import read, write_new
from second_brain_gateway.cli import execute, parser
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION, VERSION_V2, defaults
from second_brain_gateway.draft import draft
from second_brain_gateway.policy import Profile

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "bindings.json"


class DraftTests(unittest.TestCase):
    def setUp(self) -> None:
        self.spec = read(EXAMPLE)

    def test_cli_writes_new_private_policy_without_discovery(self) -> None:
        def cli(*args: str) -> dict:
            return asyncio.run(execute(parser().parse_args(args))) or {}

        with tempfile.TemporaryDirectory() as tmp, patch("socket.socket.connect", side_effect=AssertionError):
            out = Path(tmp) / "policy.json"
            info = cli("defaults")
            self.assertEqual(info["preset"], VERSION)
            self.assertNotIn("sources", info)
            info["groups"]["code"]["concurrency"] = 20
            self.assertEqual(defaults()["groups"]["code"]["concurrency"], 1)
            args = ("draft", "--spec", str(EXAMPLE), "--out", str(out))
            result = cli(*args)
            self.assertEqual(result["preset"], VERSION)
            self.assertEqual(result["config"], cli("lint", "--config", str(out))["config"])
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            self.assertEqual(read(out), draft(self.spec))
            with self.assertRaises(FileExistsError):
                cli(*args)
            self.assertEqual(list(Path(tmp).iterdir()), [out])

    def test_concrete_scope_cannot_be_omitted_or_changed(self) -> None:
        original = copy.deepcopy(self.spec)
        p = Profile.model_validate(draft(self.spec))
        self.assertEqual(self.spec, original)
        self.assertEqual(p.sessionUnits, 180)
        self.assertEqual(p.sources["metrics"].group, p.sources["logs"].group)
        self.assertEqual(p.groups["telemetry"].model_dump(), dict(concurrency=2, perMinute=30, unitsPerMinute=90))
        dashboard = p.rule("metrics__dashboard")
        self.assertEqual(dashboard.target, "get_dashboard_panel_queries")
        dashboard.check(dict(uid="delivery-flow"))
        for args in ({}, dict(uid="other"), dict(uid="delivery-flow", extra=True)):
            with self.assertRaises(ValueError):
                dashboard.check(args)
        metric = p.rule("metrics__queue")
        self.assertEqual(metric.cost, 3)
        args = dict(datasourceUid="shop-prom", queryType="range", expr=metric.query.templates[0], stepSeconds=15,
                    startTime="2026-01-01T10:00:00Z", endTime="2026-01-01T10:30:00Z")
        metric.check(args)
        for edit in (dict(endTime="2026-01-01T10:30:00.001Z"), dict(stepSeconds=5), dict(expr="up")):
            with self.assertRaises(ValueError):
                metric.check(dict(args, **edit))
        logs = p.rule("logs__events")
        self.assertEqual(logs.cost, 5)
        args = dict(datasourceUid="shop-loki", limit=25, logql=logs.query.templates[0].replace("<<trace>>", "a" * 32),
                    startRfc3339="2026-01-01T10:00:00Z", endRfc3339="2026-01-01T10:05:00Z")
        logs.check(args)
        for edit in (dict(limit=26), dict(endRfc3339="2026-01-01T10:05:01Z"), dict(logql="{}")):
            with self.assertRaises(ValueError):
                logs.check(dict(args, **edit))

    def test_no_implicit_grants_or_mixed_manual_overrides(self) -> None:
        for changes in (dict(values={}), dict(values={"datasourceUid": ["*"]}), dict(stepSeconds=4),
                        dict(stepSeconds=True), dict(stepField="queryType"), dict(query=None),
                        dict(cost=1), dict(window={"start": "a", "end": "b", "seconds": 1}),
                        dict(optional=["queryType"]), dict(stepField="endTime"), dict(kind="metadata")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                spec = copy.deepcopy(self.spec)
                spec["sources"]["metrics"]["tools"]["queue"].update(changes)
                draft(spec)
        for changes in (dict(preset="latest"), dict(sessionUnits=None), dict(environments={}),
                        dict(groups={"telemetry": "local", "notes": "local"})):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                draft(dict(self.spec, **changes))

    def test_v2_defaults_and_cli_preset_reporting(self) -> None:
        def cli(*args: str) -> dict:
            return asyncio.run(execute(parser().parse_args(args))) or {}

        v2_defaults = defaults(VERSION_V2)
        self.assertEqual(v2_defaults["preset"], VERSION_V2)
        self.assertEqual(v2_defaults["supportedQueryModes"], ["none", "templates", "builder"])
        self.assertNotIn("ast", v2_defaults["supportedQueryModes"])
        self.assertEqual(v2_defaults["redactText"]["ruleset"], "text-v1")
        self.assertEqual(tuple(v2_defaults["redactText"]["categories"]), TEXT_V1_DEFAULT_CATEGORIES)
        self.assertNotIn("PII_IP", v2_defaults["redactText"]["categories"])
        self.assertEqual(v2_defaults["redactText"]["nationalIdProfiles"], ["ru_snils", "ru_inn"])
        self.assertEqual(v2_defaults["redactText"]["maxDecodedBytesFactor"], 4)
        self.assertEqual(cli("defaults", "--preset", VERSION), defaults())
        self.assertEqual(cli("defaults", "--preset", VERSION_V2), v2_defaults)
        with self.assertRaises(ValueError):
            defaults("bounded-read-v3")

        spec_v2 = copy.deepcopy(self.spec)
        spec_v2["preset"] = VERSION_V2
        spec_v2["sources"]["logs"]["tools"]["events"]["textFields"] = ["data[].line"]
        spec_v2["sources"]["logs"]["tools"]["events"]["redact"] = ["authorization", "session_token"]
        spec_v2["sources"]["logs"]["tools"]["events"]["redactText"] = {
            "customKeyNames": ["client_secret"],
        }
        spec_v2["sources"]["metrics"]["tools"]["dashboard"]["responseFormat"] = "text"

        with tempfile.TemporaryDirectory() as tmp, patch("socket.socket.connect", side_effect=AssertionError):
            spec_path = Path(tmp) / "spec-v2.json"
            out_path = Path(tmp) / "policy-v2.json"
            write_new(spec_path, spec_v2)
            res = cli("draft", "--spec", str(spec_path), "--out", str(out_path))
            self.assertEqual(res["preset"], VERSION_V2)
            lint_res = cli("lint", "--config", str(out_path))
            self.assertEqual(res["config"], lint_res["config"])

            config = read(out_path)
            self.assertEqual(config["policyVersion"], VERSION_V2)
            events_rule = config["sources"]["logs"]["tools"]["events"]
            self.assertEqual(events_rule["kind"], "logs")
            self.assertEqual(events_rule["queryMode"], "templates")
            self.assertEqual(events_rule["responseFormat"], "json")
            self.assertEqual(events_rule["textFields"], ["data[].line"])
            self.assertEqual(events_rule["redactText"]["maxDecodedBytes"], 4 * events_rule["maxBytes"])
            self.assertEqual(events_rule["redactText"]["nationalIdProfiles"], ["ru_snils", "ru_inn"])
            self.assertEqual(events_rule["redactText"]["customKeyNames"], ["client_secret"])

            dash_rule = config["sources"]["metrics"]["tools"]["dashboard"]
            self.assertEqual(dash_rule["kind"], "metadata")
            self.assertEqual(dash_rule["queryMode"], "none")
            self.assertEqual(dash_rule["responseFormat"], "text")

    def test_v2_draft_builder_json_raw_and_shared_target_templates(self) -> None:
        base_v2 = copy.deepcopy(self.spec)
        base_v2["preset"] = VERSION_V2
        qb_json = {
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "json",
            "fixedLabels": {"environment": "shop-lab", "run_id": "demo-one"},
            "allowedServices": ["master-api"],
            "allowedFilters": {"operation": ["POST /orders"], "shop_id": ["1", "2"]},
            "requiredFilters": [],
        }
        logs_tool = base_v2["sources"]["logs"]["tools"]["events"]
        del logs_tool["query"]
        logs_tool["values"] = {"datasourceUid": ["shop-loki"]}
        logs_tool["queryMode"] = "builder"
        logs_tool["queryField"] = "logql"
        logs_tool["queryBuilder"] = copy.deepcopy(qb_json)

        cfg_json = draft(base_v2)
        Profile.model_validate(cfg_json)
        built_rule = cfg_json["sources"]["logs"]["tools"]["events"]
        self.assertEqual(built_rule["queryMode"], "builder")
        self.assertEqual(built_rule["queryField"], "logql")
        self.assertEqual(built_rule["queryBuilder"]["requiredFilters"], [])

        # format="raw" with empty allowedFilters/requiredFilters succeeds; non-empty rejects
        raw_spec = copy.deepcopy(base_v2)
        raw_spec["sources"]["logs"]["tools"]["events"]["queryBuilder"] = {
            "engine": "logql",
            "version": "logql-builder-v1",
            "format": "raw",
            "fixedLabels": {"environment": "shop-lab", "run_id": "demo-one"},
            "allowedServices": ["kube-state"],
        }
        cfg_raw = draft(raw_spec)
        self.assertEqual(cfg_raw["sources"]["logs"]["tools"]["events"]["queryBuilder"]["format"], "raw")

        bad_raw = copy.deepcopy(raw_spec)
        bad_raw["sources"]["logs"]["tools"]["events"]["queryBuilder"]["allowedFilters"] = {"op": ["a"]}
        with self.assertRaises(ValueError):
            draft(bad_raw)

        # queryMode="ast" stays rejected
        ast_spec = copy.deepcopy(base_v2)
        ast_spec["sources"]["logs"]["tools"]["events"]["queryMode"] = "ast"
        with self.assertRaises(ValueError):
            draft(ast_spec)

        # Shared target mixing builder and canonical template succeeds; non-canonical fails
        canon_tmpl = (
            '{environment="shop-lab",run_id="demo-one",service="master-api"} '
            '| json | operation="POST /orders" | shop_id="<<id>>"'
        )
        shared_spec = copy.deepcopy(base_v2)
        shared_spec["sources"]["logs"]["tools"]["events"]["target"] = "query_loki_logs"
        shared_spec["sources"]["logs"]["tools"]["orders_tmpl"] = {
            "kind": "logs",
            "description": "Shared canonical template",
            "target": "query_loki_logs",
            "queryMode": "templates",
            "values": {"datasourceUid": ["shop-loki"]},
            "window": {"start": "startRfc3339", "end": "endRfc3339"},
            "rowsField": "limit",
            "query": {"field": "logql", "templates": [canon_tmpl]},
        }
        shared_spec["environments"]["env-demo"].append("logs__orders_tmpl")
        Profile.model_validate(draft(shared_spec))

        for bad_tmpl in (
            '{service="master-api",environment="shop-lab",run_id="demo-one"} | json | operation="POST /orders"',
            '{environment="shop-lab",run_id="demo-one",service="master-api"} |= "<<id>>"',
            '{environment="shop-lab",run_id="demo-one",service="master-api"}  | json | operation="POST /orders"',
        ):
            with self.subTest(bad_tmpl=bad_tmpl), self.assertRaises(ValueError):
                bad_shared = copy.deepcopy(shared_spec)
                bad_shared["sources"]["logs"]["tools"]["orders_tmpl"]["query"]["templates"] = [bad_tmpl]
                draft(bad_shared)

    def test_v2_draft_and_profile_reject_invalid_combinations(self) -> None:
        base_v2 = copy.deepcopy(self.spec)
        base_v2["preset"] = VERSION_V2

        invalid_tool_edits = (
            ("metrics", "dashboard", {"responseFormat": "text", "redact": ["token"]}),
            ("metrics", "dashboard", {"responseFormat": "text", "textFields": ["line"]}),
            ("logs", "events", {"textFields": ["data..line"]}),
            ("logs", "events", {"textFields": ["[]"]}),
            ("logs", "events", {"textFields": ["data[].line", "data[].line"]}),
            ("logs", "events", {"queryMode": "none"}),
            ("logs", "events", {"queryMode": "builder"}),
            ("logs", "events", {"queryMode": "ast"}),
            ("metrics", "dashboard", {"queryMode": "templates"}),
            ("logs", "events", {"redactText": {"categories": ["SECRET_BEARER"], "customKeyNames": ["x"]}}),
            ("logs", "events", {"redactText": {"categories": ["SECRET_BEARER"], "nationalIdProfiles": ["ru_inn"]}}),
            ("logs", "events", {"redactText": {"categories": ["PII_NATIONAL_ID"], "nationalIdProfiles": []}}),
            ("logs", "events", {"redactText": {"maxDecodedBytes": 100}}),
            ("logs", "events", {"redactText": {"maxDepth": 33}}),
        )
        for src, tool, patch_dict in invalid_tool_edits:
            with self.subTest(src=src, tool=tool, patch_dict=patch_dict), self.assertRaises(ValueError):
                spec = copy.deepcopy(base_v2)
                spec["sources"][src]["tools"][tool].update(patch_dict)
                draft(spec)

        # V1 spec rejects v2-only fields
        for v2_field in (
            {"responseFormat": "json"},
            {"textFields": ["line"]},
            {"queryMode": "templates"},
            {"redactText": {"ruleset": "text-v1", "categories": ["SECRET_BEARER"]}},
        ):
            with self.subTest(v2_field=v2_field), self.assertRaises(ValueError):
                spec = copy.deepcopy(self.spec)
                spec["sources"]["logs"]["tools"]["events"].update(v2_field)
                draft(spec)

        # Profile rejects unknown policyVersion and mixed v1/v2 rules
        v2_cfg = draft(base_v2)
        with self.assertRaises(ValueError):
            bad_ver = copy.deepcopy(v2_cfg)
            bad_ver["policyVersion"] = "bounded-read-v3"
            Profile.model_validate(bad_ver)
        with self.assertRaises(ValueError):
            mixed = copy.deepcopy(v2_cfg)
            v1_cfg = draft(self.spec)
            mixed["sources"]["metrics"]["tools"]["dashboard"] = v1_cfg["sources"]["metrics"]["tools"]["dashboard"]
            Profile.model_validate(mixed)
        with self.assertRaises(ValueError):
            missing_ver = copy.deepcopy(v2_cfg)
            del missing_ver["policyVersion"]
            Profile.model_validate(missing_ver)


if __name__ == "__main__":
    unittest.main()
