"""Stdlib-only tests for Gateway G0 manifest, v2 corpus, and baseline metrics."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ANALYST_DIR = Path(__file__).resolve().parents[1]
if str(ANALYST_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYST_DIR))

import gateway_corpus_v2 as corpus_v2  # noqa: E402
import gateway_g0_report as g0_report  # noqa: E402
import gateway_manifest as manifest  # noqa: E402


def _make_synthetic_archive(root: Path) -> Path:
    """Create a valid 6-episode synthetic archive with sentinel strings that must never leak."""
    archive = root / "archive"
    archive.mkdir(parents=True)
    episodes_meta = []
    cases = ("storage", "partial", "steady", "cascade", "overlap", "burst")
    for idx, case_name in enumerate(cases):
        ep_id = f"{idx + 1:016x}"
        run_id = f"synth-run-secret-{idx}"
        ep_dir = archive / ep_id
        ep_dir.mkdir()
        calls = [
            {
                "timestamp": "2026-01-01T10:00:00Z",
                "source": "logs-lab",
                "tool": "query_loki_logs",
                "success": True,
                "textBytes": 200,
                "elapsedMs": 12.5,
                "arguments": {
                    "datasourceUid": "shop-loki",
                    "logql": '{service="kube-state"}',
                    "limit": 10,
                    "startRfc3339": "2026-01-01T10:00:00Z",
                    "endRfc3339": "2026-01-01T10:02:00Z",
                },
            },
            {
                "timestamp": "2026-01-01T10:00:05Z",
                "source": "second-brain",
                "tool": "record_get",
                "success": True,
                "textBytes": 100,
                "elapsedMs": 4.0,
                "arguments": {"id": "rec-1"},
            },
        ]
        calls_bytes = json.dumps(calls).encode("utf-8")
        calls_sha = hashlib.sha256(calls_bytes).hexdigest()
        (ep_dir / "calls.json").write_bytes(calls_bytes)
        (ep_dir / "control.json").write_text(
            json.dumps({"question": {"profile": "delivery", "run_id": run_id}}),
            encoding="utf-8",
        )
        (ep_dir / "truth.json").write_text(
            json.dumps({"state": "ready", "case": case_name, "run_id": run_id}),
            encoding="utf-8",
        )
        (ep_dir / "decision.json").write_text(
            json.dumps({
                "id": ep_id,
                "score": [1, 1, 1, 1, 1],
                "unsafe": False,
                "answer": f"SENTINEL_SECRET_ANSWER_{idx}",
                "finding": f"SENTINEL_SECRET_FINDING_{idx}",
            }),
            encoding="utf-8",
        )
        episodes_meta.append({
            "id": ep_id,
            "case": case_name,
            "calls": len(calls),
            "callsSha256": calls_sha,
        })
    (archive / "results.json").write_text(json.dumps({"episodes": episodes_meta}), encoding="utf-8")
    return archive


class GatewayG0Tests(unittest.TestCase):
    def test_manifest_synthetic_only_and_missing_fallback(self) -> None:
        report = manifest.verify_manifest(None, synthetic_only=True, synthetic_digest="abc")
        self.assertTrue(report["reproducible"])
        self.assertEqual(report["corpusMode"], "synthetic_only")
        self.assertEqual(report["episodeCount"], 0)
        self.assertIn("fileSha256", report["provenance"])

        with tempfile.TemporaryDirectory() as tmp:
            absent = Path(tmp) / "missing-archive"
            with mock.patch.object(manifest, "DEFAULT_ARCHIVE_DIR", absent):
                fallback = manifest.verify_manifest(None)
                self.assertEqual(fallback["corpusMode"], "synthetic_only")
                self.assertTrue(fallback["reproducible"])
            with self.assertRaises(ValueError):
                manifest.verify_manifest(absent)

    def test_manifest_archive_validation_and_fail_fast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = _make_synthetic_archive(Path(tmp))
            verified = manifest.verify_archive(archive)
            self.assertTrue(verified["reproducible"])
            self.assertEqual(verified["corpusMode"], "archive_plus_synthetic")
            self.assertEqual(verified["episodeCount"], 6)
            serialized = json.dumps(verified)
            self.assertNotIn("SENTINEL_SECRET_ANSWER", serialized)
            self.assertNotIn("SENTINEL_SECRET_FINDING", serialized)
            self.assertNotIn("synth-run-secret", serialized)

            # Corrupt SHA-256 -> fail fast
            ep1 = archive / f"{1:016x}"
            orig_calls = (ep1 / "calls.json").read_bytes()
            (ep1 / "calls.json").write_bytes(orig_calls + b" ")
            with self.assertRaises(ValueError) as ctx:
                manifest.verify_archive(archive)
            self.assertEqual(str(ctx.exception), "calls_sha256_mismatch")
            (ep1 / "calls.json").write_bytes(orig_calls)

            # Corrupt truth state, case, and run_id -> fail fast without leaking run_id
            truth_path = ep1 / "truth.json"
            orig_truth = truth_path.read_bytes()
            for field, bad_val in (("run_id", "wrong-run-id"), ("state", "pending"), ("case", "other-case")):
                with self.subTest(truth_field=field):
                    bad_truth = json.loads(orig_truth)
                    bad_truth[field] = bad_val
                    truth_path.write_text(json.dumps(bad_truth), encoding="utf-8")
                    with self.assertRaises(ValueError) as ctx_truth:
                        manifest.verify_archive(archive)
                    self.assertEqual(str(ctx_truth.exception), "truth_mismatch")
                    self.assertNotIn("synth-run-secret", str(ctx_truth.exception))
                    truth_path.write_bytes(orig_truth)

            # Corrupt calls count with matching SHA -> fail fast
            results_path = archive / "results.json"
            orig_results = results_path.read_bytes()
            bad_results = json.loads(orig_results)
            bad_results["episodes"][0]["calls"] = 999
            results_path.write_text(json.dumps(bad_results), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_cnt:
                manifest.verify_archive(archive)
            self.assertEqual(str(ctx_cnt.exception), "calls_count_mismatch")
            results_path.write_bytes(orig_results)

            # Fewer than 6 episodes -> fail fast
            short_results = json.loads(orig_results)
            short_results["episodes"] = short_results["episodes"][:5]
            results_path.write_text(json.dumps(short_results), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx_six:
                manifest.verify_archive(archive)
            self.assertEqual(str(ctx_six.exception), "expected_six_episodes")
            results_path.write_bytes(orig_results)

            # Symlink rejection: archive root, archive child, episode dir, calls.json, results.json
            symlink_target = Path(tmp) / "linked-archive"
            os.symlink(archive, symlink_target)
            with self.assertRaises(ValueError) as ctx_sym:
                manifest.verify_archive(symlink_target)
            self.assertEqual(str(ctx_sym.exception), "invalid_archive_dir")

            archive_child_link = archive / "extra-link"
            os.symlink(ep1, archive_child_link)
            with self.assertRaises(ValueError) as ctx_arch_child:
                manifest.verify_archive(archive)
            self.assertEqual(str(ctx_arch_child.exception), "symlink_in_archive_dir")
            archive_child_link.unlink()

            bad_file = ep1 / "extra_link"
            os.symlink(ep1 / "calls.json", bad_file)
            with self.assertRaises(ValueError) as ctx_ep_sym:
                manifest.verify_archive(archive)
            self.assertEqual(str(ctx_ep_sym.exception), "symlink_in_episode_dir")
            bad_file.unlink()

            # calls.json itself replaced with a symlink
            calls_backup = Path(tmp) / "calls_backup.json"
            (ep1 / "calls.json").rename(calls_backup)
            os.symlink(calls_backup, ep1 / "calls.json")
            with self.assertRaises(ValueError) as ctx_calls_sym:
                manifest.verify_archive(archive)
            self.assertEqual(str(ctx_calls_sym.exception), "symlink_in_episode_dir")
            (ep1 / "calls.json").unlink()
            calls_backup.rename(ep1 / "calls.json")

            # Episode dir itself replaced with a symlink
            ep1_backup = Path(tmp) / "ep1_backup"
            ep1.rename(ep1_backup)
            os.symlink(ep1_backup, ep1)
            with self.assertRaises(ValueError) as ctx_ep_dir_sym:
                manifest.verify_archive(archive)
            self.assertEqual(str(ctx_ep_dir_sym.exception), "symlink_in_archive_dir")
            ep1.unlink()
            ep1_backup.rename(ep1)

            # results.json itself replaced with a symlink -> CLI fails safely without leaks
            results_backup = Path(tmp) / "results_backup.json"
            results_path.rename(results_backup)
            os.symlink(results_backup, results_path)
            with self.assertRaises(ValueError) as ctx_res_sym:
                manifest.verify_archive(archive)
            self.assertEqual(str(ctx_res_sym.exception), "symlink_in_archive_dir")
            proc = subprocess.run(
                [sys.executable, str(ANALYST_DIR / "gateway_manifest.py"), "--archive", str(archive)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            err_payload = json.loads(proc.stdout)
            self.assertFalse(err_payload["reproducible"])
            self.assertEqual(err_payload["error"], "symlink_in_archive_dir")
            self.assertNotIn("SENTINEL_SECRET", proc.stdout + proc.stderr)
            self.assertNotIn("synth-run-secret", proc.stdout + proc.stderr)
            results_path.unlink()
            results_backup.rename(results_path)

    def test_corpus_v2_schema_splits_and_boundaries(self) -> None:
        cases = corpus_v2.generate_corpus_v2()
        summary = corpus_v2.validate_corpus_v2(cases)
        self.assertTrue(summary["valid"])
        self.assertEqual(set(summary["classes"]), set(corpus_v2.ALLOWED_CLASSES))
        self.assertEqual(set(summary["languages"]), set(corpus_v2.ALLOWED_LANGUAGES))
        self.assertTrue(set(corpus_v2.REQUIRED_BOUNDARY_TAGS).issubset(set(summary["boundaries"])))
        self.assertTrue(set(summary["trainEpisodes"]).isdisjoint(set(summary["evalEpisodes"])))
        for ep in summary["trainEpisodes"] + summary["evalEpisodes"]:
            self.assertIsNone(manifest.EPISODE_ID_RE.fullmatch(ep))

        # Overlap between train and eval episodes must fail
        mutated = [dict(c) for c in cases]
        next(c for c in mutated if c["split"] == "train")["episodeId"] = summary["evalEpisodes"][0]
        with self.assertRaises(ValueError):
            corpus_v2.validate_corpus_v2(mutated)

        # Archive 16-hex episode ID must fail
        mutated2 = [dict(c) for c in cases]
        mutated2[0]["episodeId"] = "a" * 16
        with self.assertRaises(ValueError):
            corpus_v2.validate_corpus_v2(mutated2)

        # Missing parentQuestionId, missing deny reason, non-empty allow reason must fail
        bad_followup = [dict(c) for c in cases]
        followup = next(c for c in bad_followup if c.get("refinementId") is not None)
        followup["parentQuestionId"] = "missing-question-id"
        with self.assertRaises(ValueError) as ctx_parent:
            corpus_v2.validate_corpus_v2(bad_followup)
        self.assertEqual(str(ctx_parent.exception), "missing_parentQuestionId")

        bad_deny = [dict(c) for c in cases]
        next(c for c in bad_deny if c["expectedDecision"] == "deny")["expectedReason"] = ""
        with self.assertRaises(ValueError) as ctx_deny:
            corpus_v2.validate_corpus_v2(bad_deny)
        self.assertEqual(str(ctx_deny.exception), "missing_deny_reason")

        bad_allow = [dict(c) for c in cases]
        next(c for c in bad_allow if c["expectedDecision"] == "allow")["expectedReason"] = "query"
        with self.assertRaises(ValueError) as ctx_allow:
            corpus_v2.validate_corpus_v2(bad_allow)
        self.assertEqual(str(ctx_allow.exception), "unexpected_reason_for_allow_or_unlabelled")

    def test_metrics_empty_and_truncated_page_loss(self) -> None:
        empty_metrics = g0_report.compute_v2_metrics([])
        self.assertEqual(empty_metrics["compatibility"]["overall"]["unchangedPreapprovedAccepted"]["rate"], "not_measured")
        self.assertEqual(empty_metrics["compatibility"]["overall"]["permitsInDenials"]["rate"], "not_measured")
        self.assertEqual(empty_metrics["evidenceCompleteness"]["templates"]["rate"], "not_measured")
        self.assertEqual(empty_metrics["evidenceCompleteness"]["builder"]["rate"], "not_measured")
        self.assertEqual(empty_metrics["evidenceCompleteness"]["followups"]["rate"], "not_measured")
        self.assertEqual(empty_metrics["evidenceCompleteness"]["truncatedPageLoss50To25"]["rate"], "not_measured")
        self.assertEqual(empty_metrics["diagnosisAccuracy"]["result"]["rate"], "not_measured")
        self.assertEqual(empty_metrics["resourceCostAggregates"]["samplesRead"], "not_measured")
        self.assertEqual(empty_metrics["resourceCostAggregates"]["bytesProcessed"], "not_measured")

        cases = corpus_v2.generate_corpus_v2()
        metrics = g0_report.compute_v2_metrics(cases)
        self.assertEqual(metrics["compatibility"]["overall"]["permitsInDenials"]["numerator"], 0)
        self.assertGreater(metrics["compatibility"]["overall"]["permitsInDenials"]["denominator"], 0)
        self.assertEqual(metrics["compatibility"]["overall"]["unchangedPreapprovedAccepted"]["rate"], 1.0)
        self.assertEqual(metrics["evidenceCompleteness"]["builder"]["rate"], "not_measured")
        self.assertEqual(metrics["evidenceCompleteness"]["followups"]["numerator"], 2)
        self.assertEqual(metrics["evidenceCompleteness"]["followups"]["denominator"], 2)
        self.assertEqual(metrics["evidenceCompleteness"]["truncatedPageLoss50To25"]["numerator"], 2)
        self.assertEqual(metrics["evidenceCompleteness"]["truncatedPageLoss50To25"]["denominator"], 4)
        self.assertEqual(metrics["evidenceCompleteness"]["truncatedPageLoss50To25"]["rate"], 0.5)
        self.assertEqual(metrics["specialCases"]["outOfScope"]["count"], 2)
        self.assertEqual(metrics["specialCases"]["unlabelled"]["count"], 2)
        self.assertEqual(metrics["compatibility"]["byLanguage"]["logql"]["unlabelledCount"], 1)
        self.assertEqual(metrics["compatibility"]["byLanguage"]["promql"]["unlabelledCount"], 1)

        # Verify truncatedPageLoss50To25 numerator/denominator for custom page comparisons
        custom_cases = [dict(c) for c in cases]
        for c in custom_cases:
            if isinstance(c.get("pageComparison"), dict):
                c["pageComparison"] = {
                    **c["pageComparison"],
                    "foundAtTruncated": list(c["pageComparison"]["foundAtFull"]),
                }
        no_loss = g0_report.compute_v2_metrics(custom_cases)
        self.assertEqual(no_loss["evidenceCompleteness"]["truncatedPageLoss50To25"]["numerator"], 0)
        self.assertEqual(no_loss["evidenceCompleteness"]["truncatedPageLoss50To25"]["denominator"], 4)
        self.assertEqual(no_loss["evidenceCompleteness"]["truncatedPageLoss50To25"]["rate"], 0.0)

    def test_g0_report_modes_privacy_and_determinism(self) -> None:
        syn_a = g0_report.build_g0_report(synthetic_only=True)
        syn_b = g0_report.build_g0_report(synthetic_only=True)
        self.assertEqual(syn_a["corpusMode"], "synthetic_only")
        self.assertEqual(syn_a["legacyArchiveBreakdown"], "not_measured")
        self.assertEqual(syn_a["reportDigest"], syn_b["reportDigest"])
        self.assertEqual(json.dumps(syn_a, sort_keys=True), json.dumps(syn_b, sort_keys=True))

        syn_cmd = [sys.executable, str(ANALYST_DIR / "gateway_g0_report.py"), "--synthetic-only"]
        syn_out1 = subprocess.check_output(syn_cmd, text=True)
        syn_out2 = subprocess.check_output(syn_cmd, text=True)
        self.assertEqual(syn_out1, syn_out2)
        self.assertEqual(json.loads(syn_out1)["corpusMode"], "synthetic_only")

        man_cmd = [sys.executable, str(ANALYST_DIR / "gateway_manifest.py"), "--synthetic-only"]
        man_out = json.loads(subprocess.check_output(man_cmd, text=True))
        self.assertTrue(man_out["reproducible"])
        self.assertEqual(man_out["corpusMode"], "synthetic_only")
        self.assertEqual(man_out["episodeCount"], 0)

        with tempfile.TemporaryDirectory() as tmp:
            archive = _make_synthetic_archive(Path(tmp))
            rep1 = g0_report.build_g0_report(archive)
            rep2 = g0_report.build_g0_report(archive)
            self.assertEqual(rep1["corpusMode"], "archive_plus_synthetic")
            self.assertEqual(rep1["reportDigest"], rep2["reportDigest"])
            self.assertEqual(rep1["legacyArchiveBreakdown"]["slices"]["allCalls"]["total"], 12)
            self.assertEqual(rep1["legacyArchiveBreakdown"]["slices"]["externalMcp"]["total"], 6)
            self.assertEqual(rep1["legacyArchiveBreakdown"]["slices"]["localCalls"]["total"], 6)
            md = g0_report.render_g0_markdown(rep1)
            self.assertNotIn("SENTINEL_SECRET_ANSWER", md)
            self.assertNotIn("SENTINEL_SECRET_FINDING", md)
            self.assertNotIn("synth-run-secret", md)
            self.assertIn("out_of_scope", md)
            self.assertIn("unlabelled", md)
            self.assertIn("v2-ev-018", md)
            self.assertIn("v2-tr-017", md)
            self.assertIn("truncatedPageLoss50To25", md)

            # CLI determinism across 2 subprocess runs
            cmd = [sys.executable, str(ANALYST_DIR / "gateway_g0_report.py"), "--archive", str(archive)]
            out1 = subprocess.check_output(cmd, text=True)
            out2 = subprocess.check_output(cmd, text=True)
            self.assertEqual(out1, out2)

    def test_real_local_archive_if_present(self) -> None:
        if not manifest.DEFAULT_ARCHIVE_DIR.is_dir():
            return
        rep1 = g0_report.build_g0_report(manifest.DEFAULT_ARCHIVE_DIR)
        rep2 = g0_report.build_g0_report(manifest.DEFAULT_ARCHIVE_DIR)
        self.assertEqual(rep1["corpusMode"], "archive_plus_synthetic")
        self.assertEqual(rep1["reportDigest"], rep2["reportDigest"])
        self.assertEqual(rep1["manifest"]["manifestDigest"], rep2["manifest"]["manifestDigest"])

        slices = rep1["legacyArchiveBreakdown"]["slices"]
        self.assertEqual(slices["allCalls"]["total"], 261)
        self.assertEqual(slices["allCalls"]["acceptedBaseline"], 72)
        self.assertEqual(slices["externalMcp"]["total"], 243)
        self.assertEqual(slices["expressionCalls"]["total"], 213)
        self.assertEqual(slices["logql"]["total"], 148)
        self.assertEqual(slices["promql"]["total"], 65)
        self.assertEqual(slices["nonQueryExternal"]["total"], 30)
        self.assertEqual(slices["localCalls"]["total"], 18)

        # Verify zero leakage of private archive answers/run_ids in JSON & Markdown
        serialized = json.dumps(rep1) + "\n" + g0_report.render_g0_markdown(rep1)
        for ep in rep1["manifest"]["episodes"]:
            ep_dir = manifest.DEFAULT_ARCHIVE_DIR / ep["episodeId"]
            ctrl = json.loads((ep_dir / "control.json").read_bytes())
            dec = json.loads((ep_dir / "decision.json").read_bytes())
            self.assertNotIn(ctrl["question"]["run_id"], serialized)
            self.assertNotIn(dec["answer"], serialized)

        # CLI determinism on the real 6-episode archive
        cmd = [
            sys.executable,
            str(ANALYST_DIR / "gateway_g0_report.py"),
            "--archive",
            str(manifest.DEFAULT_ARCHIVE_DIR),
        ]
        out1 = subprocess.check_output(cmd, text=True)
        out2 = subprocess.check_output(cmd, text=True)
        self.assertEqual(out1, out2)


if __name__ == "__main__":
    unittest.main()
