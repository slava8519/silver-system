"""Offline checks for the live delivery diagnostic. No container or user vault required."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from mcp import types
from second_brain_gateway.bundle import Bundle
from second_brain_gateway.defaults import VERSION_V2, group_limits, tool_limits
from second_brain_gateway.policy import Profile

ROOT = Path(__file__).resolve().parents[2]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from lab.analyst import delivery_build, gateway_check, runtime
    from lab.analyst import gateway_field as field

WINDOW = {"start": "2026-01-01T10:00:00Z", "end": "2026-01-01T10:00:28Z"}
RUN = "sba-delivery-12345678"
NORMAL = dict(assemblyReady=1, queue=0, acceptedPerSec=4, deliveredPerSec=4, callsPerAssembly=1,
              productCalls=1, assemblySha="a"*40, delayed=False, deliveryP95Ms=55, status=202)


class FieldTests(unittest.TestCase):
    def test_scoped_templates_and_shared_grafana_group(self) -> None:
        lab = Mock(project=RUN, path=Path("."))
        lab.name = "delivery"
        exported = {k: {"args": [str(gateway_check.HERE / "bridge.py"), lab.name, k]} for k in gateway_check.RULES}
        with patch.object(gateway_check, "read", return_value={"mcpServers": exported}):
            config = Profile.model_validate(field.field_profile(lab))
        self.assertEqual(config.groups["grafana"].model_dump(), group_limits("observability"))
        for name in ("metrics-lab", "logs-lab", "traces-lab"):
            self.assertEqual(config.sources[name].group, "grafana")
        self.assertEqual(set(config.sources), {"metrics-lab", "logs-lab", "traces-lab", "code-lab"})
        self.assertNotIn("record_get", str(config))
        with self.assertRaises(ValueError):
            config.rule(field.DASHBOARD).check(dict(uid="orders-latency"))
        self.assertEqual(config.rule(field.DASHBOARD).cost, tool_limits("metadata")["cost"])
        self.assertEqual(gateway_check.RULES["logs-lab"]["query_loki_logs"]["rows"]["maximum"], 3)
        logs = config.rule(field.LOGS)
        template = field.log_templates(RUN)["trace"]
        logql = template.replace("<<trace>>", "a" * 32)
        valid = dict(datasourceUid="shop-loki", limit=16, logql=logql,
                     startRfc3339=WINDOW["start"], endRfc3339=WINDOW["end"])
        logs.check(valid)
        for query in (template, logql.replace(RUN, "other"), logql + " | json"):
            with self.assertRaisesRegex(ValueError, "query"):
                logs.check(dict(valid, logql=query))
        with self.assertRaisesRegex(ValueError, "rows"):
            logs.check(dict(valid, limit=tool_limits("logs")["rows"] + 1))
        with self.assertRaises(ValueError):
            field.metric_templates('test",extra=~".*')
        dashboard = json.loads((gateway_check.HERE / "telemetry" / "delivery.json").read_bytes())
        approved = {target["expr"] for panel in dashboard["panels"] for target in panel["targets"]}
        for expr in field.metric_templates(RUN).values():
            self.assertIn(f'run_id="{RUN}"', expr)
            self.assertIn(expr.replace(f',run_id="{RUN}"', ""), approved)

    def test_no_rate_overlap_or_invented_zeroes(self) -> None:
        t = field.instant(WINDOW["start"]).timestamp()
        values = [[t + i, value] for i, value in [(14, "80"), (15, "2"), (20, "4"), (25, "NaN"), (28, "90")]]
        panels = dict(queue=[dict(metric={}, values=values)],
                      orders=[dict(metric={"status": "202"}, values=[[t+15, "4"], [t+20, "4"]])],
                      delivered=[dict(metric={}, values=[[t+15, "0"], [t+20, "0"]])],
                      productCalls=[], p95=[])
        report = field.summarize(panels, WINDOW, assembly_ready=0)
        self.assertEqual(report["queue"], 3)
        self.assertEqual(report["alignedPoints"], 2)
        self.assertIsNone(report["deliveryP95Ms"])
        self.assertEqual(report["deliveredPerSec"], 0)
        self.assertIsNone(report["rejectedPerSec"])

    def test_coverage_requires_shared_timestamps_for_each_observed_phase(self) -> None:
        t = field.instant(WINDOW["start"]).timestamp()
        values = [[t + i, "1"] for i in (15, 20, 25)]
        panels = {name: [dict(metric={}, values=values)] for name in ("queue", "delivered", "productCalls", "p95")}
        panels["orders"] = [dict(metric={"status": "202"}, values=values)]
        self.assertEqual(field.summarize(panels, WINDOW)["alignedPoints"], 3)
        with self.assertRaises(ValueError):
            field.summarize(panels, WINDOW, status=422)
        with self.assertRaises(ValueError):
            field.summarize(panels, dict(WINDOW, end="2026-01-01T10:01:30Z"))
        for bad in ([], values[:1], [[t+16, "4"], [t+21, "4"]], [values[0], values[0]]):
            with self.subTest(values=bad), self.assertRaises(ValueError):
                field.summarize(dict(panels, delivered=[dict(metric={}, values=bad)]), WINDOW)
        incomplete = dict(panels, queue=[dict(metric={}, values=values[:2])],
                          delivered=[dict(metric={}, values=[values[0], values[2]])])
        with self.assertRaises(ValueError):
            field.summarize(incomplete, WINDOW)
        panels["orders"].append(dict(metric={"status": "422"}, values=values))
        self.assertEqual(field.summarize(panels, WINDOW, status=422)["alignedPoints"], 3)

    def test_independent_observations_and_recovery_required(self) -> None:
        cases = {
            "catalog": dict(NORMAL, assemblySha="b"*40, callsPerAssembly=4.5, productCalls=8, deliveryP95Ms=260),
            "backlog": dict(NORMAL, assemblyReady=0, queue=39, deliveredPerSec=0, delayed=True),
            "mismatch": dict(NORMAL, status=422, acceptedPerSec=2, rejectedPerSec=2, deliveredPerSec=2,
                             reason="shop_missing"),
        }
        for cause, event in cases.items():
            with self.subTest(cause=cause):
                self.assertEqual(field.diagnose([NORMAL, event, NORMAL]), cause)
                with self.assertRaises(ValueError):
                    field.diagnose([NORMAL, event, event])
        for bad in (NORMAL, dict(cases["catalog"], callsPerAssembly=1), dict(cases["backlog"], delayed=False),
                    dict(cases["mismatch"], rejectedPerSec=None)):
            with self.assertRaises(ValueError):
                field.diagnose([NORMAL, bad, NORMAL])

    def test_loki_and_tempo_must_agree_on_the_order(self) -> None:
        attrs = dict(run_id=RUN, order_id="order", commit_sha="a"*40, status=422)
        order = dict(attrs, service="master-api", operation="POST /orders", item_count=8, shop_id=2,
                     span_id="a", parent_span_id="", trace_id="private", environment="shop-lab",
                     timestamp=WINDOW["start"], reason="shop_missing")
        shops = dict(order, span_id="b", parent_span_id="a", service="shops", operation="POST /shops", status=200)
        trace = dict(traceId="private", spans=[dict(id="a", attributes=attrs),
                                              dict(id="b", attributes=dict(attrs, status=200))])
        result = field.sample(order, [order, shops], trace, WINDOW, RUN)
        self.assertEqual(result, {"status": 422, "spans": 2, "reason": "shop_missing"})
        with self.assertRaises(ValueError):
            field.sample(order, [order, dict(shops, order_id="another")], trace, WINDOW, RUN)


class ContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_cli_selects_current_dashboard_before_external_metrics(self) -> None:
        # Only the local product is contacted. Grafana's panel response comes from the checked-in fixture.
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime, "BASE", Path(folder).resolve()):
            lab = runtime.Lab("sample", create=True, delivery=True)
            await asyncio.to_thread(delivery_build.seed_vault, lab)
            exported = {k: {"args": [str(gateway_check.HERE / "bridge.py"), lab.name, k]} for k in gateway_check.RULES}
            runtime.write(lab.path / "mcp.json", dict(mcpServers=exported))
            config = field.field_profile(lab)
            profile = Profile.model_validate(config)
            costs = {field.DASHBOARD: profile.rule(field.DASHBOARD).cost}
            selection = await asyncio.to_thread(gateway_check.local_dashboard, lab)
            self.assertEqual(set(selection), {"uid", "checked", "line", "statuses"})
            dashboard = runtime.read(gateway_check.HERE / "telemetry" / "delivery.json")
            panels = [dict(title=p["title"], refId=t["refId"], query=t["expr"], datasource=t["datasource"])
                      for p in dashboard["panels"] for t in p["targets"]]
            payload = types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(panels))])
            proxy = Mock()
            proxy.call_tool = AsyncMock(return_value=payload)
            probe = field.Probe(proxy, costs)
            evidence, templates = await field.confirm_dashboard(probe, selection, lab.project)
            proxy.call_tool.assert_awaited_once_with(field.DASHBOARD, {"uid": "delivery-flow"})
            self.assertEqual(evidence["statuses"], {"current": 1, "candidate": 1, "retired": 1})
            self.assertEqual(evidence["verifiedPanels"], 5)
            self.assertGreater(evidence["line"], 0)
            self.assertEqual(probe.stats["metrics-lab"]["units"], tool_limits("metadata")["cost"])
            self.assertEqual(templates, field.metric_templates(lab.project))

    async def test_do_not_query_with_unverified_or_ambiguous_context(self) -> None:
        row = dict(source="metrics-lab", instance="Grafana Shop", resource="dashboard:delivery-flow",
                   status="current", checked="2026-01-01", line=10)
        good = dict(id="note", sourceKey="metrics-lab", items=[row])
        extra = [dict(row, instance="Grafana Archive"), dict(row, resource="datasource:shop-prom")]
        mixed = dict(good, items=[*extra, row])
        self.assertEqual(gateway_check.select_dashboard(mixed, "note")["line"], row["line"])
        for context in (dict(good, id="other"), dict(good, sourceKey="logs-lab"), dict(good, truncated=True), dict(good, warnings=["unknown"]), dict(good, warningTotal=1),
                        dict(good, items=[dict(row, checked="-")]),
                        dict(good, items=[row, row]), dict(good, items=[dict(row, status="candidate")]),
                        dict(good, items=[dict(row, resource="dashboard:other")]),
                        dict(good, items=[dict(row, resource="stream:delivery-flow")])):
            with self.assertRaises(ValueError):
                gateway_check.select_dashboard(context, "note")
        bad_panel = dict(title="Queue depth", refId="A", query="up", datasource={"uid": "shop-prom"})
        probe = Mock()
        probe.call = AsyncMock(return_value={"result": [bad_panel]})
        with self.assertRaisesRegex(ValueError, "changed dashboard"):
            await field.confirm_dashboard(probe, gateway_check.select_dashboard(good, "note"), RUN)
        probe.call.assert_awaited_once_with(field.DASHBOARD, uid="delivery-flow")

    async def test_bad_local_context_stops_before_pin_and_tool_discovery(self) -> None:
        for module, start in ((field, field.calibrate), (gateway_check, gateway_check.smoke)):
            lab = Mock(delivery=True, project=RUN, path=Path("."))
            question = dict(profile="delivery", run_id=RUN)
            with self.subTest(module=module.__name__), patch.object(module, "Lab", return_value=lab), \
                    patch.object(module, "read", return_value=question), \
                    patch.object(module, "local_dashboard", side_effect=ValueError("ambiguous")), \
                    patch.object(module.bundle, "pin") as pin:
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    await start("sample")
                pin.assert_not_awaited()


class V2FieldTests(unittest.TestCase):
    def test_field_profile_v2_builder_and_tools_list_isolation(self) -> None:
        lab = Mock(project=RUN, path=Path("."))
        lab.name = "delivery"
        exported = {k: {"args": [str(gateway_check.HERE / "bridge.py"), lab.name, k]} for k in gateway_check.RULES}
        with patch.object(gateway_check, "read", return_value={"mcpServers": exported}):
            raw_cfg = field.field_profile_v2(lab)
        profile = Profile.model_validate(raw_cfg)
        self.assertEqual(profile.policyVersion, VERSION_V2)

        orders_rule = profile.rule("logs-lab__orders")
        self.assertEqual(orders_rule.queryMode, "builder")
        self.assertEqual(orders_rule.textFields, ["data[].line"])
        self.assertEqual(orders_rule.queryBuilder.format, "json")

        kube_rule = profile.rule("logs-lab__kube_state")
        self.assertEqual(kube_rule.queryMode, "builder")
        self.assertEqual(kube_rule.queryBuilder.format, "raw")
        self.assertEqual(kube_rule.queryBuilder.allowedFilters, {})
        self.assertEqual(kube_rule.queryBuilder.requiredFilters, [])

        v2_cat = gateway_check.v2_catalog()
        field_cat = {
            "metrics-lab__get_dashboard_panel_queries": v2_cat["metrics__dashboard"],
            "metrics-lab__query_prometheus": v2_cat["metrics__panels"],
            "logs-lab__orders": v2_cat["logs__orders"],
            "logs-lab__kube_state": v2_cat["logs__kube_state"],
            "logs-lab__service_logs": v2_cat["logs__orders"],
            "traces-lab__get_tempo_trace": v2_cat["traces__by_id"],
            "code-lab__get_file_contents": v2_cat["code__excerpt"],
        }
        gw_bundle = Bundle({"config": raw_cfg, "catalog": field_cat})
        exposed = {item["name"]: item["inputSchema"] for item in gw_bundle.exposed("delivery-lab")}
        for log_name in ("logs-lab__orders", "logs-lab__kube_state", "logs-lab__service_logs"):
            self.assertNotIn("logql", exposed[log_name]["properties"])
            self.assertIn("service", exposed[log_name]["properties"])
        self.assertIn("filters", exposed["logs-lab__orders"]["properties"])
        self.assertNotIn("filters", exposed["logs-lab__kube_state"]["properties"])

    def test_summarize_log_completeness_and_offline_v2_check(self) -> None:
        at_limit = field.summarize_log_completeness([{"line": "x"}] * 25, 25)
        self.assertTrue(at_limit["incomplete"])
        self.assertEqual(at_limit["reason"], "page_limit_reached")

        proven_more = field.summarize_log_completeness([{"line": "x"}] * 5, 25, total_available=12)
        self.assertTrue(proven_more["incomplete"])

        complete = field.summarize_log_completeness([{"line": "x"}] * 5, 25, total_available=5)
        self.assertFalse(complete["incomplete"])
        self.assertEqual(complete["reason"], "")

        with patch("socket.socket.connect", side_effect=AssertionError("offline check must not touch network")):
            summary = gateway_check.offline_v2_check(RUN)
        self.assertEqual(summary["mode"], "offline_controlled")
        self.assertFalse(summary["liveStack"])
        self.assertEqual(summary["preset"], VERSION_V2)
        self.assertEqual(summary["preparedOk"], 5)
        self.assertEqual(summary["rejectedOk"], 6)
        self.assertEqual(summary["redactions"], {"FIELD_REMOVED": 1, "SECRET_BEARER": 1})
        self.assertTrue(summary["incompleteOnLimit"])
