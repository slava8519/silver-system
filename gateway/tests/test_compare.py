"""Offline, paired checks of the delivery-lab argument policies."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "lab" / "analyst" / "gateway_compare.py"

with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from lab.analyst import gateway_compare as evaluation

START = "2026-01-01T10:00:00Z"


def log_request(selector: str, limit: int, end: str = "10:02:00") -> dict[str, Any]:
    return dict(logql=selector, datasourceUid="shop-loki", limit=limit,
                startRfc3339=START, endRfc3339=f"2026-01-01T{end}Z")


def packet(path: Path, rows: list[dict[str, Any]]) -> None:
    path.mkdir()
    control = {"question": {"profile": "delivery", "run_id": "sample-run"}, "answer": "secret-label"}
    (path / "control.json").write_text(json.dumps(control), encoding="utf-8")
    (path / "calls.json").write_text(json.dumps(rows), encoding="utf-8")


class ComparisonTests(TestCase):
    def test_scoped_extension_requires_both_short_window_and_exact_run(self) -> None:
        rules = evaluation.calibrated("sample-run")
        selector = '{service="assembly",environment="shop-lab",run_id="sample-run"}'
        ordinary = '{service="assembly",environment="shop-lab"}'
        checks = [
            (selector, 50, "10:02:00", "allowed"),
            (selector, 50, "10:02:00.000000001", "window"),
            (selector, 25, "10:05:00", "allowed"),
            (selector, 25, "10:05:01", "window"),
            (ordinary, 25, "10:05:00", "allowed"),
            (ordinary, 26, "10:02:00", "rows"),
            (selector.replace("sample-run", "other-run"), 25, "10:02:00", "query"),
            (selector.replace("assembly", "courier|assembly"), 25, "10:02:00", "query"),
            (selector.replace('environment="shop-lab",', ""), 25, "10:02:00", "query"),
            (selector + " | json", 10, "10:02:00", "query"),
        ]
        for query, limit, end, reason in checks:
            with self.subTest(query=query, limit=limit, end=end):
                args = log_request(query, limit, end)
                self.assertEqual(evaluation.evaluate(rules, evaluation.LOG, args), reason)

    def test_rules_from_fixture_do_not_inherit_query_language_or_wildcards(self) -> None:
        for bad in ('sample"} or vector(1)', "", "*", "x" * 64):
            with self.assertRaises(ValueError):
                evaluation.calibrated(bad)
        rules = evaluation.calibrated("sample-run")
        panels = rules[evaluation.METRIC][0].query
        self.assertIsNotNone(panels)
        if panels:
            for panel in panels.templates:
                self.assertIn('environment="shop-lab"', panel)
                self.assertIn('service="', panel)
                self.assertNotIn("<<", panel)
        self.assertEqual(evaluation.evaluate(rules, evaluation.CARD, {"id": "sample-note"}), "allowed")
        self.assertEqual(evaluation.evaluate(rules, evaluation.CARD, {"id": "sample-note", "limit": 1}), "arguments")
        file = dict(owner="shop", repo="orders", sha="a" * 40, with_lines=True, path="assembly.py",
                    start_line=2, end_line=61)
        route = ("code-lab", "get_file_contents")
        self.assertEqual(evaluation.evaluate(rules, route, file), "allowed")
        self.assertEqual(evaluation.evaluate(rules, route, {**file, "end_line": 62}), "rows")
        self.assertEqual(evaluation.evaluate(rules, route, {**file, "sha": "main"}), "scope")
        self.assertEqual(evaluation.controls(), {"accepted_baselines": 18, "rejected_mutations": 18})

    def test_followup_is_distinct_limited_and_rechecked(self) -> None:
        run = "sample-run"
        rules = evaluation.calibrated(run)
        selector = '{environment="shop-lab",service=~"assembly"}'
        query = selector + ' |= "sample-run" |= "orders consume" | json | line_format "extra"'
        args = log_request(query, 50)
        self.assertEqual(evaluation.evaluate(rules, evaluation.LOG, args), "rows")
        self.assertEqual(evaluation.followup(rules, evaluation.LOG, args, run), "one_service_trace_sample")
        self.assertEqual(args, log_request(query, 50))
        for changes in ({"datasourceUid": "other"}, {"extra": "arbitrary"}, {"limit": 0},
                        {"logql": query.replace(run, "other")}, {"endRfc3339": "2026-01-01T10:05:01Z"}):
            self.assertIsNone(evaluation.followup(rules, evaluation.LOG, {**args, **changes}, run))

    def test_paired_aggregate_preserves_refusals_and_training_boundary(self) -> None:
        lookup = {"type": "note", "match": "delivery-lab"}
        selector = '{environment="shop-lab",service="assembly"}'
        rows = [
            {"source": "second-brain", "tool": "record_get", "arguments": lookup},
            {"source": "second-brain", "tool": "record_get", "arguments": {**lookup, "limit": 5}},
            {"source": "logs-lab", "tool": "query_loki_logs", "arguments": log_request(selector, 50)},
            {"source": "logs-lab", "tool": "query_loki_logs", "arguments": log_request(selector + " | json", 50)},
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for i in reversed(range(6)):
                episode = root / f"{i:016x}"
                if i < 3:
                    packet(episode, rows)
                else:
                    episode.mkdir()
                    (episode / "calls.json").write_text("unreadable", encoding="utf-8")
            partial = evaluation.compare(root, training_only=True)
            self.assertNotIn("evaluation", partial)
            self.assertEqual(partial["total"], partial["calibration"])
            with self.assertRaises(ValueError):
                evaluation.compare(root)
            for i in range(3, 6):
                episode = root / f"{i:016x}"
                (episode / "calls.json").unlink()
                episode.rmdir()
                packet(episode, [{"source": "secret-source", "tool": "secret-tool", "arguments": {"secret": "value"},
                                  "response": "secret-response"}])
            result = subprocess.run([sys.executable, "-s", str(SCRIPT), directory], cwd=directory,
                                    env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONSAFEPATH": "1"},
                                    text=True, capture_output=True, timeout=15, check=True)
        for hidden in ("secret", "sample-run", "assembly", "delivery-lab", "0000000000000000", directory):
            self.assertNotIn(hidden, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["calibration"], partial["calibration"])
        self.assertEqual(report["evaluation"]["candidate_refusals"], {"unknown": 3})
        total = report["total"]
        self.assertEqual((total["calls"], total["baseline_allowed"], total["candidate_allowed"]), (15, 3, 3))
        self.assertEqual((total["newly_allowed"], total["newly_denied"]), (3, 3))
        self.assertEqual(total["baseline_refusals"], {"arguments": 6, "query": 3, "unknown": 3})
        self.assertEqual(total["candidate_refusals"], {"arguments": 3, "rows": 6, "unknown": 3})
        self.assertEqual(total["unexecuted_narrower_probes"], {"limited_lookup": 3, "smaller_page": 3})
        self.assertEqual(total["recheck_oversized_log_pages_at_default_limit"], {"allowed": 3, "query": 3})

    def test_incomplete_or_linked_packets_are_rejected_without_path_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                evaluation.compare(root)
            for i in range(6):
                packet(root / f"{i:016x}", [{"source": "unknown", "tool": "x", "arguments": {}}])
            control = root / f"{0:016x}" / "control.json"
            control.unlink()
            control.symlink_to(root / f"{1:016x}" / "control.json")
            result = subprocess.run([sys.executable, "-s", str(SCRIPT), directory], cwd=directory,
                                    env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONSAFEPATH": "1"},
                                    text=True, capture_output=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertNotIn(directory, result.stderr)
