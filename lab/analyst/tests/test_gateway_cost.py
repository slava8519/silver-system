"""Synthetic query-cost checks. No sockets, lab services or MCP clients are needed."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch
from urllib.parse import parse_qsl, urlsplit

from lab.analyst import gateway_cost, runtime

START = "2026-01-03T11:00:00Z"
BRIEF = "2026-01-03T11:00:30Z"
END = "2026-01-03T11:02:00Z"


def metric(samples: int, points: int = 2) -> dict:
    return {"data": {
        "result": [{"metric": {"name": "raw-label"}, "values": [[0, "raw-value"]] * points}],
        "stats": {"samples": {"totalQueryableSamples": samples, "peakSamples": 4, "samplesRead": 9}},
    }}


def scan(lines: int) -> dict:
    return {"data": {"result": [], "stats": {"summary": {
        "totalLinesProcessed": lines, "totalBytesProcessed": lines * 10,
    }}}}


class GatewayCostTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        ports = {"prometheus": 19090, "loki": 13100}
        root = Path(temp.name).resolve()
        with patch.object(runtime, "BASE", root), patch.object(runtime, "free_ports", return_value=ports):
            self.lab = runtime.Lab("cost", create=True, delivery=True)
        vault = self.lab.path / "vault"
        vault.mkdir()
        runtime.write(vault / ".delivery-lab.json", {"project": self.lab.project})
        self.question = dict(profile="delivery", run_id=self.lab.project, start=START, end=END,
                             query="raw-query", url="https://invalid.example", limit=99999)
        runtime.write(self.lab.path / "question.json", self.question)
        transport = patch.object(gateway_cost, "HTTPConnection", autospec=True)
        self.connect = transport.start()
        self.addCleanup(transport.stop)
        self.http = self.connect.return_value
        self.reply = self.http.getresponse.return_value
        self.reply.status = 200

    def test_fixed_queries_measure_work_separately_from_returned_points_and_matches(self) -> None:
        replies = [metric(120), metric(24), metric(8, 1), scan(500), scan(90), scan(12), {"bytes": 1300}]
        self.reply.read.side_effect = [json.dumps(row).encode() for row in replies]
        result = gateway_cost.measure(self.lab)
        self.assertEqual(result, {
            "metrics": {
                "all": dict(series=1, points=2, queryable=120, peak=4, samplesRead=9),
                "assembly": dict(series=1, points=2, queryable=24, peak=4, samplesRead=9),
                "assembly15s": dict(series=1, points=1, queryable=8, peak=4, samplesRead=9),
            },
            "logs": {
                "all": dict(bytes=5000, lines=500, matches=0),
                "assembly": dict(bytes=900, lines=90, matches=0),
                "first30s": dict(bytes=120, lines=12, matches=0),
            },
            "estimatedAssemblyBytes": 1300,
        })
        self.assertEqual(self.connect.call_args_list, [
            call("127.0.0.1", port, timeout=8) for port in [19090] * 3 + [13100] * 4
        ])
        self.assertEqual(self.http.close.call_count, 7)
        scope = 'environment="shop-lab",run_id="' + self.lab.project + '"'
        all_services, assembly = "{" + scope + "}", "{" + scope + ',service="assembly"}'
        requests = self.http.request.call_args_list
        self.assertEqual(len(requests), 7)
        for index, request in enumerate(requests):
            method, target = request.args
            self.assertEqual(method, "GET")
            url = urlsplit(target)
            selector = all_services if index in (0, 3) else assembly
            params = dict(start=START, end=BRIEF if index == 5 else END)
            if index < 3:
                self.assertEqual(url.path, "/api/v1/query_range")
                params.update(query=f"sum(delivery_operations_total{selector})", stats="all",
                              step="15" if index == 2 else "5")
            elif index < 6:
                self.assertEqual(url.path, "/loki/api/v1/query_range")
                params.update(query=selector + ' |= "no-such-event-in-synthetic-delivery"', limit="1")
            else:
                self.assertEqual(url.path, "/loki/api/v1/index/stats")
                params.update(query=assembly)
            self.assertCountEqual(parse_qsl(url.query, keep_blank_values=True), params.items())

    def test_reject_foreign_unbounded_or_unmarked_episodes_before_io(self) -> None:
        for end in (BRIEF, "2026-01-03T11:10:00Z"):
            self.assertEqual(gateway_cost.window(self.lab, {**self.question, "end": end}), (START, end, BRIEF))
        for change in (
            {"profile": "classic"}, {"run_id": "other"}, {"start": START[:-1]},
            {"end": "2026-01-03T11:00:29Z"}, {"end": "2026-01-03T11:10:01Z"}, {"end": START},
        ):
            runtime.write(self.lab.path / "question.json", {**self.question, **change})
            with self.subTest(change=change), self.assertRaises(ValueError):
                gateway_cost.measure(self.lab)
        runtime.write(self.lab.path / "question.json", self.question)
        runtime.write(self.lab.path / "vault" / ".delivery-lab.json", {"project": "other"})
        with self.assertRaises(ValueError):
            gateway_cost.measure(self.lab)
        self.connect.assert_not_called()

    def test_counters_cannot_carry_strings_or_other_response_data(self) -> None:
        self.assertIsNone(gateway_cost.optional_count(None))
        self.assertEqual(gateway_cost.optional_count(0), 0)
        for value in (True, "wrong", -1, 2.5, ["bad"], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                gateway_cost.optional_count(value)

    def test_empty_work_or_matching_logs_are_not_measurements(self) -> None:
        matched = scan(2)
        matched["data"]["result"] = [{"values": [[0, "raw-row"]]}]
        for row in (metric(0), metric(2, 0)):
            self.reply.read.return_value = json.dumps(row).encode()
            with self.assertRaises(ValueError):
                gateway_cost.samples(self.lab, "{}", START, END, 5)
        for row in (scan(0), matched):
            self.reply.read.return_value = json.dumps(row).encode()
            with self.assertRaises(ValueError):
                gateway_cost.scan(self.lab, "{}", START, END)

    def test_port_validation_http_bounds_and_no_redirects(self) -> None:
        for port in (1023, 65536, "19090", True):
            with self.subTest(port=port), self.assertRaises(ValueError):
                self.lab.data["ports"]["prometheus"] = port
                gateway_cost.fetch(self.lab, "prometheus", "/api/v1/query_range")
        self.connect.assert_not_called()
        self.reply.status = 302
        with self.assertRaises(ValueError):
            gateway_cost.fetch(self.lab, "loki", "/loki/api/v1/index/stats")
        self.reply.read.assert_not_called()
        self.reply.status = 200
        for body in (b"[]", b"{}" + b" " * (1024 * 1024)):
            self.reply.read.return_value = body
            with self.assertRaises(ValueError):
                gateway_cost.fetch(self.lab, "loki", "/loki/api/v1/index/stats")
        self.assertEqual(self.reply.read.call_args_list, [call(1024 * 1024 + 1)] * 2)
        self.assertEqual((self.connect.call_count, self.http.close.call_count), (3, 3))
