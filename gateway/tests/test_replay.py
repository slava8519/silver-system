"""Offline checks for the optional delivery archive policy experiment."""

from __future__ import annotations

import io
import json
import runpy
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "lab" / "analyst" / "gateway_replay.py"


class ReplayTests(TestCase):
    def run_script(self, directory: Path) -> str:
        output = io.StringIO()
        with patch.object(sys, "argv", [str(SCRIPT), str(directory)]), redirect_stdout(output), redirect_stderr(output):
            runpy.run_path(str(SCRIPT), run_name="__main__")
        return output.getvalue()

    def test_only_aggregate_results_and_fixed_service_templates(self) -> None:
        secret = "private-fixture"
        queries = [
            '{service="assembly",run_id="run_01"}',
            '{run_id="run_01",service="assembly"}',
            '{environment="shop-lab",service="assembly",run_id="run_01"}',
            '{service="other",run_id="run_01"}',
            '{service="assembly",run_id=".*"}',
            '{service="assembly",run_id="run_01"} | json',
        ]
        rows = [
            {
                "source": "logs-lab",
                "tool": "query_loki_logs",
                "arguments": {
                    "logql": query, "datasourceUid": "shop-loki", "limit": 50,
                    "startRfc3339": "2026-01-01T10:00:00Z", "endRfc3339": "2026-01-01T10:10:00Z",
                },
                "response": secret,
            }
            for query in queries
        ]
        rows.append({"source": secret, "tool": secret, "arguments": {}})
        with tempfile.TemporaryDirectory() as directory:
            episode = Path(directory) / "0123456789abcdef"
            episode.mkdir()
            (episode / "calls.json").write_text(json.dumps(rows), encoding="utf-8")
            result = self.run_script(Path(directory))
        self.assertNotIn(secret, result)
        self.assertNotIn("run_01", result)
        report = json.loads(result)
        self.assertEqual((report["episodes"], report["calls"], report["allowed"], report["denied"]), (1, 7, 3, 4))
        self.assertEqual(report["reasons"], {"query": 3, "unknown": 1})
        self.assertEqual(report["controls"], {"accepted_baselines": 5, "rejected_mutations": 5})

    def test_empty_archive_is_not_success(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(SystemExit) as failure:
            self.run_script(Path(directory))
        self.assertNotIn(directory, str(failure.exception))
