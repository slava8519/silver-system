"""Offline checks for the live delivery diagnostic. No container or user vault required."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

from mcp import types
from second_brain_gateway import bundle
from second_brain_gateway.defaults import group_limits, tool_limits
from second_brain_gateway.policy import Profile
from second_brain_gateway.runtime import Runtime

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
        with patch.object(gateway_check, "read", return_value={"mcpServers": exported}), \
                patch.object(field, "environment_id", return_value="lab-note"):
            config = Profile.model_validate(field.field_profile(lab))
        self.assertEqual(config.groups["grafana"].model_dump(), group_limits("observability"))
        for name in ("metrics-lab", "logs-lab", "traces-lab"):
            self.assertEqual(config.sources[name].group, "grafana")
        self.assertEqual(set(config.sources["second-brain"].tools), {"source_context"})
        context = config.rule(field.CONTEXT)
        self.assertEqual(context.target, "record_get")
        context.check(dict(id="lab-note", source_key="metrics-lab"))
        for args in (dict(id="lab-note"), dict(id="other", source_key="metrics-lab"),
                     dict(id="lab-note", source_key="logs-lab")):
            with self.assertRaises(ValueError):
                context.check(args)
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
        panels = dict(queue=[dict(metric={}, values=values)], orders=[], delivered=[], productCalls=[], p95=[])
        report = field.summarize(panels, WINDOW)
        self.assertEqual(report["queue"], 3)
        self.assertIsNone(report["deliveryP95Ms"])
        self.assertIsNone(report["deliveredPerSec"])
        self.assertIsNone(report["rejectedPerSec"])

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
        shops = dict(order, span_id="b", parent_span_id="a", service="shops", operation="POST /shops")
        trace = dict(traceId="private", spans=[dict(id=k, attributes=attrs) for k in ("a", "b")])
        result = field.sample(order, [order, shops], trace, WINDOW, RUN)
        self.assertEqual(result, {"status": 422, "spans": 2, "reason": "shop_missing"})
        with self.assertRaises(ValueError):
            field.sample(order, [order, dict(shops, order_id="another")], trace, WINDOW, RUN)


class ContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_gateway_alias_selects_current_dashboard_before_metrics(self) -> None:
        # Only the local product is contacted. Grafana's panel response comes from the checked-in fixture.
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime, "BASE", Path(folder).resolve()):
            lab = runtime.Lab("sample", create=True, delivery=True)
            await asyncio.to_thread(delivery_build.seed_vault, lab)
            exported = {k: {"args": [str(gateway_check.HERE / "bridge.py"), lab.name, k]} for k in gateway_check.RULES}
            runtime.write(lab.path / "mcp.json", dict(mcpServers=exported))
            config = field.field_profile(lab)
            profile = Profile.model_validate(config)
            costs = {name: profile.rule(name).cost for name in (field.CONTEXT, field.DASHBOARD)}
            brain = config["sources"]["second-brain"]
            brain["server"] = dict(command=sys.executable, cwd=str(ROOT),
                                   args=["-m", "second_brain.mcp_server", "--vault", str(lab.vault_path())])
            config["sources"] = {"second-brain": brain}
            config["environments"] = {"delivery-lab": [field.CONTEXT]}
            snapshot = await bundle.pin(config)
            home = lab.path / "gateway"
            snapshot.install(home, lab.vault_path(), "")
            gateway = Runtime(home, snapshot, "delivery-lab")
            schema = snapshot.exposed("delivery-lab")[0]["inputSchema"]
            note_id, = schema["properties"]["id"]["enum"]
            args = dict(id=note_id, source_key="metrics-lab")
            reply = await gateway.invoke(field.CONTEXT, args)
            self.assertFalse(reply.get("isError"))
            self.assertNotIn("Master API", json.dumps(reply))
            dashboard = runtime.read(gateway_check.HERE / "telemetry" / "delivery.json")
            panels = [dict(title=p["title"], refId=t["refId"], query=t["expr"], datasource=t["datasource"])
                      for p in dashboard["panels"] for t in p["targets"]]
            payload = types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(panels))])
            proxy = Mock()
            proxy.call_tool = AsyncMock(side_effect=[types.CallToolResult.model_validate(reply), payload])
            probe = field.Probe(proxy, costs)
            evidence, templates = await field.confirm_dashboard(probe, note_id, lab.project)
            self.assertEqual(proxy.call_tool.await_args_list, [call(field.CONTEXT, args),
                             call(field.DASHBOARD, {"uid": "delivery-flow"})])
            self.assertEqual(evidence["statuses"], {"current": 1, "candidate": 1, "retired": 1})
            self.assertEqual(evidence["verifiedPanels"], 5)
            self.assertGreater(evidence["line"], 0)
            self.assertEqual(probe.stats["metrics-lab"]["units"], tool_limits("metadata")["cost"])
            self.assertEqual(templates, field.metric_templates(lab.project))

    async def test_do_not_query_with_unverified_or_ambiguous_context(self) -> None:
        row = dict(source="metrics-lab", instance="Grafana Shop", resource="dashboard:delivery-flow",
                   status="current", checked="2026-01-01", line=10)
        good = dict(id="note", sourceKey="metrics-lab", items=[row])
        for context in (dict(good, truncated=True), dict(good, warnings=["unknown"]), dict(good, warningTotal=1),
                        dict(good, items=[dict(row, checked="-")]),
                        dict(good, items=[row, row]), dict(good, items=[dict(row, status="candidate")]),
                        dict(good, items=[dict(row, resource="dashboard:other")]),
                        dict(good, items=[dict(row, resource="stream:delivery-flow")])):
            probe = Mock()
            probe.call = AsyncMock(return_value=context)
            with self.assertRaises(ValueError):
                await field.confirm_dashboard(probe, "note", RUN)
            probe.call.assert_awaited_once_with(field.CONTEXT, id="note", source_key="metrics-lab")
        bad_panel = dict(title="Queue depth", refId="A", query="up", datasource={"uid": "shop-prom"})
        probe.call = AsyncMock(side_effect=[good, {"result": [bad_panel]}])
        with self.assertRaisesRegex(ValueError, "changed dashboard"):
            await field.confirm_dashboard(probe, "note", RUN)
        self.assertEqual(probe.call.await_count, 2)
