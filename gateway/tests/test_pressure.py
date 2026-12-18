"""Verify admission on the wire, including the cost of catalog checks."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase

from second_brain_gateway.defaults import group_limits, tool_limits

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "lab" / "analyst" / "gateway_pressure.py"


class PressureTests(TestCase):
    def test_shared_admission_and_aggregate_report(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                [sys.executable, "-s", str(SCRIPT)], cwd=folder, text=True, capture_output=True, timeout=75,
                env={**os.environ, "PYTHONSAFEPATH": "1",
                     "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "gateway")])},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(list(Path(folder).iterdir()), [])
        report = json.loads(result.stdout)
        log_cost = tool_limits("logs")["cost"]
        metric_cost = tool_limits("metrics")["cost"]
        # This allowlist also catches accidental output of payloads, endpoints or local paths.
        self.assertEqual(report, {
            "gatewayProcesses": 3,
            "sessionUnits": 4 * log_cost + 2 * metric_cost,
            "peak": group_limits("observability")["concurrency"],
            "pin": {"initializations": 3, "catalogs": 3, "posts": 9},
            "upstream": {
                "calls": 16, "events": 9, "series": 6, "health": 1, "failures": 3,
                "initializations": 16, "catalogs": 16, "posts": 64,
            },
            "groups": {
                "grafana": {"calls": 15, "units": 9 * log_cost + 6 * metric_cost},
                "control": {"calls": 1, "units": 1},
            },
            "denied": {
                "arguments": 1, "query": 2, "rows": 1, "window": 1,
                "duplicate": 1, "concurrency": 10, "session_budget": 1,
                "paused": 2, "retry_limit": 1, "cooldown": 2,
            },
            "deniedPosts": 0,
        })
