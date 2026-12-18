"""Operator orchestration tests. Never start Docker, Kubernetes or a real proxy."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from lab.analyst import delivery, runtime

WINDOWS = [dict(start=f"2026-01-01T10:0{i}:00Z", end=f"2026-01-01T10:0{i}:28Z") for i in range(3)]


class CalibrationOperatorTests(unittest.TestCase):
    def setUp(self) -> None:
        from lab.analyst import gateway_suite

        self.suite = gateway_suite
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.out = self.root / "report"
        self.base = self.root / "labs"
        self.other = self.base / "other"
        self.other.mkdir(parents=True)
        self.other.joinpath("keep").write_text("interactive")
        stack.enter_context(patch.object(runtime, "BASE", self.base))
        stack.enter_context(patch.object(runtime, "free_ports", return_value={}))
        self.start = stack.enter_context(patch.object(delivery, "start"))
        self.run_case = stack.enter_context(patch.object(delivery, "run", side_effect=self.produce))
        self.stop = stack.enter_context(patch.object(delivery, "stop", side_effect=self.remove))
        stack.enter_context(patch.object(subprocess, "run", side_effect=self.simulate))
        self.seen: list[str] = []
        self.local: list[str] = []
        self.failure = self.wrong = self.current = ""
        self.windows = WINDOWS
        self.stdout, self.stderr = io.StringIO(), io.StringIO()

    def produce(self, cluster: delivery.Cluster, case: str, quick: bool) -> dict:
        self.current = case
        self.assertIs(cluster, self.start.call_args.args[0])
        return dict(profile="delivery", run_id=cluster.lab.project, windows=WINDOWS, dashboard="internal-only")

    def remove(self, cluster: delivery.Cluster, purge: bool) -> None:
        self.assertIs(cluster, self.start.call_args.args[0])
        self.assertTrue(purge)
        self.assertNotEqual(cluster.lab.path, self.other)
        shutil.rmtree(cluster.lab.path)

    def simulate(self, argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        name, = [Path(arg).stem for arg in argv if str(arg).endswith(".py")]
        self.seen.append(name)
        if "--local-context" in argv:
            self.local.append(name)
        if name == self.failure:
            raise subprocess.CalledProcessError(17, argv, stderr="internal-only")
        if name == "gateway_pressure":
            self.assertIn("-s", argv)
            self.assertNotIn("-I", argv)
            self.assertNotIn("-E", argv)
            self.assertIn("PYTHONPATH", kwargs.get("env", {}))
            data = dict(gatewayProcesses=3, deniedPosts=0)
        else:
            self.assertIn("--run", argv)
            self.assertEqual(argv[argv.index("--run") + 1], self.start.call_args.args[0].lab.name)
            self.assertNotIn("--case", argv)
            self.assertNotIn(self.current, argv)
            if name == "gateway_cost":
                data = dict(metrics={"all": {"samplesRead": 40}}, logs={"all": {"bytes": 120}})
            else:
                self.assertEqual(name, "gateway_field")
                phases = [dict(w, alignedPoints=3, order_id="internal-only") for w in self.windows]
                data = dict(cause=self.wrong or self.current, windows=phases, points=120, series=6,
                            usage={}, denied={"query": 1, "rows": 1}, preset="bounded-read-v1",
                            totals=dict(calls=20, units=69, textBytes=50250, ms=4500))
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(data), stderr="")

    def execute(self, *args: str) -> int:
        with redirect_stdout(self.stdout), redirect_stderr(self.stderr):
            status = self.suite.main(list(args))
        self.assertEqual(self.other.joinpath("keep").read_text(), "interactive")
        self.assertNotIn("internal-only", self.stdout.getvalue() + self.stderr.getvalue())
        return status

    def test_quick_series_preserves_aggregates_and_purges_just_the_created_lab(self) -> None:
        self.assertEqual(self.execute("--quick", "--output", str(self.out)), 0)
        self.assertEqual(self.seen, ["gateway_pressure"] + ["gateway_cost", "gateway_field"] * 3)
        self.assertEqual({call.args[1] for call in self.run_case.call_args_list}, set(delivery.CASES))
        self.assertTrue(all(call.args[2] for call in self.run_case.call_args_list))
        self.stop.assert_called_once()
        raw = (self.out / "report.json").read_text()
        self.assertNotIn("internal-only", raw)
        report = json.loads(raw)
        self.assertEqual(report["verified"], 3)
        self.assertTrue(report["cleaned"])
        self.assertFalse((self.base / report["id"]).exists())
        self.assertEqual(report["pressure"]["deniedPosts"], 0)
        self.assertEqual([r["totals"]["units"] for r in report["results"]], [69] * 3)
        self.assertEqual(report["results"][0]["alignedPoints"], [3] * 3)
        self.assertEqual(report["results"][0]["cost"]["logs"]["all"]["bytes"], 120)

    def test_local_context_is_selected_only_for_field_diagnostics(self) -> None:
        self.assertEqual(self.execute("--quick", "--local-context"), 0)
        self.assertEqual(self.local, ["gateway_field"] * 3)
        self.assertTrue(json.loads(self.stdout.getvalue())["localContext"])

    def test_long_case_must_match_expected_cause(self) -> None:
        self.wrong = "catalog"
        self.assertNotEqual(self.execute("--long", "--case", "backlog", "--output", str(self.out)), 0)
        self.assertEqual(self.run_case.call_args.args[1:], ("backlog", False))
        self.stop.assert_called_once()
        report = runtime.read(self.out / "report.json")
        self.assertTrue(report["cleaned"])
        self.assertEqual(report["verified"], 0)

    def test_probe_exit_codes_survive_cleanup(self) -> None:
        for self.failure in ("gateway_pressure", "gateway_cost", "gateway_field"):
            with self.subTest(step=self.failure):
                self.start.reset_mock()
                self.stop.reset_mock()
                self.assertEqual(self.execute("--quick"), 17)
                self.assertEqual(self.seen[-1], self.failure)
                self.assertEqual(self.start.call_count, self.stop.call_count)

    def test_correct_diagnosis_from_a_different_episode_is_rejected(self) -> None:
        self.windows = [*WINDOWS[:2], dict(WINDOWS[2], end="2026-01-01T10:02:35Z")]
        self.assertNotEqual(self.execute("--case", "catalog"), 0)
        self.stop.assert_called_once()
        self.assertEqual(json.loads(self.stdout.getvalue())["step"], "verify")

    def test_cleanup_error_must_not_hide_the_original_problem(self) -> None:
        self.stop.side_effect = RuntimeError("cleanup failed")
        self.failure = "gateway_field"
        self.assertEqual(self.execute("--quick", "--case", "catalog"), 17)
        self.stop.assert_called_once()
        self.assertIn(self.start.call_args.args[0].lab.name, self.stderr.getvalue())

    def test_failure_after_partial_start_still_attempts_cleanup(self) -> None:
        self.start.side_effect = RuntimeError("cluster not ready")
        self.assertNotEqual(self.execute("--quick"), 0)
        self.stop.assert_called_once()
        self.run_case.assert_not_called()

    def test_interruption_triggers_cleanup(self) -> None:
        self.run_case.side_effect = KeyboardInterrupt
        self.assertEqual(self.execute("--quick"), 130)
        self.stop.assert_called_once()
        self.assertTrue(json.loads(self.stdout.getvalue())["cleaned"])

    def test_incomplete_cleanup_fails_even_after_successful_diagnosis(self) -> None:
        self.stop.side_effect = None
        self.assertNotEqual(self.execute("--case", "catalog"), 0)
        self.stop.assert_called_once()
        report = json.loads(self.stdout.getvalue())
        self.assertEqual(report["step"], "down")
        self.assertEqual(report["verified"], 1)
        self.assertFalse(report["cleaned"])

    def test_id_collision_never_adopts_an_existing_lab(self) -> None:
        existing = self.base / "cal-abcd"
        existing.mkdir()
        existing.joinpath("keep").write_text("running")
        with patch.object(self.suite.secrets, "token_hex", return_value="abcd"):
            self.assertNotEqual(self.execute("--quick"), 0)
        self.start.assert_not_called()
        self.stop.assert_not_called()
        self.assertEqual(existing.joinpath("keep").read_text(), "running")

    def test_existing_output_cannot_be_overwritten(self) -> None:
        self.out.mkdir()
        (self.out / "report.json").write_text("untouched")
        self.assertNotEqual(self.execute("--quick", "--output", str(self.out)), 0)
        self.start.assert_not_called()
        self.stop.assert_not_called()
        self.assertEqual((self.out / "report.json").read_text(), "untouched")
