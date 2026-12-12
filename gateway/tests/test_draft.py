"""Preset expansion is offline and produces ordinary policies with finite, mandatory fields."""
from __future__ import annotations

import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from second_brain_gateway.bundle import read
from second_brain_gateway.cli import execute, parser
from second_brain_gateway.defaults import VERSION, defaults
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
        context = p.rule("brain__source_context")
        self.assertEqual(context.target, "record_get")
        context.check(dict(id="env-demo", source_key="metrics"))
        for args in (dict(id="env-demo"), dict(id="env-demo", source_key="logs"), dict(id="other", source_key="metrics")):
            with self.assertRaises(ValueError):
                context.check(args)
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


if __name__ == "__main__":
    unittest.main()
