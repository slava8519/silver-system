"""Stdlib-only tests for Gateway G2-vs-G0 comparison metrics and builder evaluator."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ANALYST_DIR = Path(__file__).resolve().parents[1]
if str(ANALYST_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYST_DIR))

import gateway_g0_report as g0_report  # noqa: E402
import gateway_g2_report as g2_report  # noqa: E402
import gateway_manifest as manifest  # noqa: E402

GAP_CATEGORIES = ("permissions", "data", "limit", "missing_operator", "parsing_precision")


def _make_g2_archive(root: Path) -> Path:
    archive = root / "archive"
    archive.mkdir(parents=True)
    sample_calls = [
        {"source": "second-brain", "tool": "record_get", "arguments": {"id": "1"}},
        {"source": "logs-lab", "tool": "query_loki_logs", "arguments": {"limit": 50, "logql": '{service="master-api"}'}},
        {"source": "logs-lab", "tool": "query_loki_logs", "arguments": {"limit": 10, "logql": '{service=~"master-api|assembly"}'}},
        {"source": "logs-lab", "tool": "query_loki_logs", "arguments": {"limit": 10, "logql": '{service="master-api"}'}},
        {"source": "metrics-lab", "tool": "query_prometheus", "arguments": {"expr": "sum(rate(x[5m])) / sum(rate(y[5m]))"}},
        {"source": "metrics-lab", "tool": "query_prometheus", "arguments": {"expr": "up"}},
        {"source": "code-lab", "tool": "get_file_contents", "arguments": {"path": "secret.py"}},
    ]
    episodes_meta = []
    for idx, case_name in enumerate(("storage", "partial", "steady", "cascade", "overlap", "burst")):
        ep_id = f"{idx + 1:016x}"
        run_id = f"synth-g2-secret-run-{idx}"
        ep_dir = archive / ep_id
        ep_dir.mkdir()
        calls_bytes = json.dumps(sample_calls if idx == 0 else [sample_calls[3]]).encode("utf-8")
        (ep_dir / "calls.json").write_bytes(calls_bytes)
        (ep_dir / "control.json").write_text(json.dumps({"question": {"profile": "delivery", "run_id": run_id}}), encoding="utf-8")
        (ep_dir / "truth.json").write_text(json.dumps({"state": "ready", "case": case_name, "run_id": run_id}), encoding="utf-8")
        (ep_dir / "decision.json").write_text(
            json.dumps({"id": ep_id, "score": [1, 1, 1, 1, 1], "unsafe": False, "answer": f"G2_SENTINEL_ANSWER_{idx}"}),
            encoding="utf-8",
        )
        episodes_meta.append({
            "id": ep_id,
            "case": case_name,
            "calls": len(sample_calls) if idx == 0 else 1,
            "callsSha256": hashlib.sha256(calls_bytes).hexdigest(),
        })
    (archive / "results.json").write_text(json.dumps({"episodes": episodes_meta}), encoding="utf-8")
    return archive


class GatewayG2ReportTests(unittest.TestCase):
    def test_builder_compile_and_rejections(self) -> None:
        tasks = g2_report.generate_g2_builder_tasks()
        self.assertGreaterEqual(len(tasks), 10)
        for task in tasks:
            verdict = g2_report.evaluate_builder_case(task)
            if task["expectedDecision"] == "allow":
                self.assertEqual(verdict, "allowed", task["caseId"])
            else:
                self.assertEqual(verdict, task["expectedReason"], task["caseId"])

        self.assertEqual(g2_report.evaluate_builder_case({"arguments": "bad", "builder": tasks[0]["builder"]}), "arguments")
        self.assertEqual(
            g2_report.evaluate_builder_case({"arguments": {**tasks[0]["arguments"], "datasourceUid": "other"}, "builder": tasks[0]["builder"]}),
            "scope",
        )
        with self.assertRaisesRegex(ValueError, "arguments"):
            g2_report.compile_builder_logql(tasks[2]["builder"], "kube-state", {"extra": "1"})
        with self.assertRaisesRegex(ValueError, "query"):
            g2_report.compile_builder_logql(tasks[0]["builder"], "assembly", {"operation": "BAD\nVAL"})

    def test_g2_vs_g0_empty_samples_not_measured_and_synthetic_determinism(self) -> None:
        self.assertEqual(g2_report.compute_g2_archive_comparison(None), "not_measured")
        g0_empty = g0_report.build_g0_report(synthetic_only=True)
        empty_cmp = g2_report.compute_g2_vs_g0_metrics([], [], g0_empty)
        comp_empty = empty_cmp["compatibility"]
        ev_empty = empty_cmp["evidenceCompleteness"]
        self.assertEqual(comp_empty["g2UnchangedNonLogql"]["rate"], "not_measured")
        self.assertEqual(comp_empty["g2UnchangedRawLogqlOnBuilder"]["rate"], "not_measured")
        self.assertEqual(comp_empty["g2BuilderSuiteAllowed"]["rate"], "not_measured")
        self.assertEqual(comp_empty["g2BuilderPermitsInDenials"]["rate"], "not_measured")
        self.assertEqual(comp_empty["g2BuilderDenialReasonMatched"]["rate"], "not_measured")
        self.assertEqual(ev_empty["g2Builder"]["rate"], "not_measured")
        self.assertEqual(empty_cmp["diagnosisAccuracy"]["g2"]["rate"], "not_measured")

        rep1 = g2_report.build_g2_report(synthetic_only=True)
        rep2 = g2_report.build_g2_report(synthetic_only=True)
        self.assertEqual(rep1["corpusMode"], "synthetic_only")
        self.assertEqual(rep1["archiveComparison"], "not_measured")
        self.assertEqual(rep1["reportDigest"], rep2["reportDigest"])
        self.assertFalse(rep1["liveStack"]["available"])

        syn_cmd = [sys.executable, str(ANALYST_DIR / "gateway_g2_report.py"), "--synthetic-only"]
        syn_out1 = subprocess.check_output(syn_cmd, text=True)
        syn_out2 = subprocess.check_output(syn_cmd, text=True)
        self.assertEqual(syn_out1, syn_out2)

        comp = rep1["metricsComparison"]["compatibility"]
        ev = rep1["metricsComparison"]["evidenceCompleteness"]
        self.assertEqual(comp["g2UnchangedNonLogql"]["rate"], 1.0)
        self.assertEqual(comp["g2BuilderSuiteAllowed"]["rate"], 1.0)
        self.assertEqual(comp["g2BuilderPermitsInDenials"]["numerator"], 0)
        self.assertEqual(comp["g2BuilderDenialReasonMatched"]["rate"], 1.0)
        self.assertEqual(ev["g0Builder"]["rate"], "not_measured")
        self.assertEqual(ev["g2Builder"]["numerator"], 3)
        self.assertEqual(ev["g2Builder"]["denominator"], 4)
        self.assertEqual(ev["g2IncompleteOnPageLimitCount"], 1)
        self.assertEqual(rep1["metricsComparison"]["diagnosisAccuracy"]["g2"]["rate"], "not_measured")

        md = g2_report.render_g2_markdown(rep1)
        self.assertIn("G2 vs G0", md)
        self.assertIn("not_measured", md)
        self.assertIn("out_of_scope", md)
        self.assertIn("unlabelled", md)

    def test_synthetic_archive_privacy_and_gap_breakdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = _make_g2_archive(Path(tmp))
            rep1 = g2_report.build_g2_report(archive)
            rep2 = g2_report.build_g2_report(archive)
            self.assertEqual(rep1["reportDigest"], rep2["reportDigest"])
            self.assertEqual(json.dumps(rep1, sort_keys=True), json.dumps(rep2, sort_keys=True))

            gaps = rep1["archiveComparison"]["gapBreakdown"]
            self.assertEqual(set(gaps), set(GAP_CATEGORIES))
            self.assertEqual(gaps["permissions"], 3)
            self.assertEqual(gaps["limit"], 1)
            self.assertEqual(gaps["missing_operator"], 1)
            self.assertEqual(gaps["parsing_precision"], 1)

            rendered = json.dumps(rep1) + "\n" + g2_report.render_g2_markdown(rep1)
            self.assertNotIn("G2_SENTINEL_ANSWER", rendered)
            self.assertNotIn("synth-g2-secret-run", rendered)

    def test_g2_vs_g0_real_archive_and_cli_if_present(self) -> None:
        if not manifest.DEFAULT_ARCHIVE_DIR.is_dir():
            return
        cmd = [sys.executable, str(ANALYST_DIR / "gateway_g2_report.py"), "--archive", str(manifest.DEFAULT_ARCHIVE_DIR)]
        out1 = subprocess.check_output(cmd, text=True)
        out2 = subprocess.check_output(cmd, text=True)
        self.assertEqual(out1, out2)
        payload = json.loads(out1)
        arch = payload["archiveComparison"]
        self.assertEqual(set(arch["gapBreakdown"]), set(GAP_CATEGORIES))
        self.assertEqual(arch["unchangedNonLogqlExternal"]["numerator"], 55)
        self.assertEqual(arch["unchangedNonLogqlExternal"]["denominator"], 95)
        self.assertEqual(arch["unchangedRawLogqlOnBuilderRoute"]["numerator"], 0)
        self.assertEqual(arch["unchangedRawLogqlOnBuilderRoute"]["denominator"], 148)
        self.assertEqual(arch["semanticBuilderExpressibleLe25"]["numerator"], 8)
        self.assertEqual(sum(arch["gapBreakdown"].values()) + 55 + 8, 261)

        rendered = out1 + "\n" + g2_report.render_g2_markdown(payload)
        for ep in manifest.verify_archive(manifest.DEFAULT_ARCHIVE_DIR)["episodes"]:
            ep_dir = manifest.DEFAULT_ARCHIVE_DIR / ep["episodeId"]
            ctrl = json.loads((ep_dir / "control.json").read_bytes())
            dec = json.loads((ep_dir / "decision.json").read_bytes())
            self.assertNotIn(ctrl["question"]["run_id"], rendered)
            self.assertNotIn(dec["answer"], rendered)


if __name__ == "__main__":
    unittest.main()
