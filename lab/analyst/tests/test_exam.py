"""Protocol, measurement, signal checks and grading without live infrastructure."""
from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from lab.analyst import exam, exam_cases as cases, exam_checks as checks, runtime


def cohort() -> tuple[list[dict], list[dict]]:
    rows = [dict(id=str(n), shop=1 if n % 2 == 0 else 2, size=1 if n < 2 else 8,
                 trace="t" + str(n), status=422 if n % 2 else 202, reason="shop_missing" if n % 2 else None)
            for n in range(4)]
    receipts = [dict(order_id=r["id"], trace_id=r["trace"], shop_id=r["shop"], item_count=r["size"],
                     status="delivered", product_calls=r["size"], assembly_sha="B", latency_ms=210,
                     queue_ms=0.25) for r in rows if r["status"] == 202]
    return rows, receipts


class ExamTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.lab = SimpleNamespace(path=self.root, project="test", delivery=True, url=lambda service: "http://localhost")
        self.cluster = SimpleNamespace(lab=self.lab)

    def test_blind_question_never_exposes_truth(self) -> None:
        self.assertEqual(set(cases.CASES), set(exam.TITLES))
        self.assertEqual(len(cases.CASES), 6)
        clock = [dict(start=f"2026-01-02T00:0{i}:00Z", end=f"2026-01-02T00:0{i}:28Z") for i in range(4)]
        questions = []
        for case, plan in cases.CASES.items():
            self.assertEqual(len(plan), 4)
            truth = dict(case=case, state="measured", start=clock[0]["start"], end=clock[-1]["end"],
                         phases=[dict(p, private_marker="answer") for p in clock])
            with patch.object(cases, "measure", return_value=truth):
                identifier = cases.prepare(self.cluster, case)
            task = runtime.read(self.root / "exam" / identifier / "question.json")
            self.assertEqual(task["windows"], clock)
            self.assertNotIn("private_marker", json.dumps(task))
            self.assertNotIn("case", task)
            questions.append(task)
        self.assertEqual(questions, [questions[0]] * 6)

    def test_admissions_and_final_delivery_must_reconcile(self) -> None:
        rows, receipts = cohort()
        plan = cases.CASES["overlap"][1]
        fact = cases.reconcile(rows, receipts, plan, "B")
        self.assertEqual([fact[k] for k in ("submitted", "accepted", "rejected", "delivered")], [4, 2, 2, 2])
        for bad in (receipts[:1], receipts * 2, [*receipts, dict(receipts[0], order_id="1")],
                    [receipts[0], dict(receipts[1], product_calls=1)], [receipts[1], dict(receipts[0], trace_id="x")]):
            with self.assertRaises(ValueError):
                cases.reconcile(rows, bad, plan, "B")
        rows[1]["reason"] = "other"
        with self.assertRaises(ValueError):
            cases.reconcile(rows, receipts, plan, "B")

    def test_prepare_prints_each_opaque_command_only_after_verification(self) -> None:
        identifiers = [str(n) * 16 for n in range(6)]
        output = StringIO()
        with patch.object(runtime, "BASE", self.root), patch.object(exam, "Lab", return_value=self.lab), \
                patch.object(exam, "Cluster", return_value=self.cluster), patch.object(exam.time, "sleep"), \
                patch.object(exam, "prepare", side_effect=identifiers) as prepare, \
                patch.object(exam, "confirm") as confirm, redirect_stdout(output):
            exam.run("test", 28)
        self.assertEqual({c.args[1] for c in prepare.call_args_list}, set(cases.CASES))
        self.assertEqual([c.args[1] for c in confirm.call_args_list], identifiers)
        self.assertEqual(output.getvalue().splitlines(),
                         ["python3 lab/analyst/exam_read.py --run test --id " + i for i in identifiers])

    def test_failed_reverification_revokes_publication(self) -> None:
        identifier = "a" * 16
        folder = self.root / "exam" / identifier
        folder.mkdir(parents=True)
        task = dict(profile="delivery", run_id="test", start="2026-01-01T00:00:00Z", end="2026-01-01T00:02:00Z")
        runtime.write(folder / "question.json", task)
        runtime.write(folder / "ready.json", task)
        runtime.write(folder / "truth.json", dict(state="ready"))
        with patch.object(checks, "observe", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                checks.confirm(self.lab, identifier)
        self.assertFalse((folder / "ready.json").exists())
        self.assertEqual(runtime.read(folder / "truth.json")["state"], "invalid")

    def test_interruption_restores_baseline_and_leaves_no_question(self) -> None:
        with patch.object(cases, "set_mode") as mode, patch.object(cases, "settle") as settle, \
                patch.object(cases, "drain"), patch.object(cases, "publish_deployments"), \
                patch.object(cases, "inside", side_effect=KeyboardInterrupt), \
                patch.dict(cases.CASES, test=(cases.Settings(database="reject"),)):
            with self.assertRaises(KeyboardInterrupt):
                cases.prepare(self.cluster, "test")
            self.assertEqual([c.args[1] for c in mode.call_args_list], ["normal", "reject", "normal"])
            self.assertEqual(settle.call_args.args[1], cases.BASE)
        folder, = (self.root / "exam").iterdir()
        self.assertEqual(runtime.read(folder / "truth.json")["state"], "invalid")
        self.assertFalse((folder / "question.json").exists())

    def test_missing_trace_is_not_a_transport_failure(self) -> None:
        task = dict(start="a", end="b")
        client = Mock()
        client.call.side_effect = RuntimeError("trace not found")
        checks.confirm_gap(client, task, "abc")
        client.call.side_effect = RuntimeError("timeout")
        with self.assertRaises(RuntimeError):
            checks.confirm_gap(client, task, "abc")
        client.call.side_effect = None
        client.call.return_value = '{"services":[{}]}'
        with self.assertRaises(ValueError):
            checks.confirm_gap(client, task, "abc")

    def test_partial_telemetry_still_needs_metric_and_gap_evidence(self) -> None:
        windows = [dict(start=i, end=i+1) for i in range(4)]
        frames = [dict(w, p95_ms=[60, 240, 240, 60][i], examples=[{}, {}, dict(trace=str(i))])
                  for i, w in enumerate(windows)]
        task = dict(start=0, end=4, run_id="test")
        truth = dict(task, case="partial", phases=frames)
        packet = dict(question=dict(task, windows=windows), code=dict(repo="shop/orders"),
                      samples=[], gaps=list("0123"))

        def series(packet: dict, phase: dict, title: str, **labels: str) -> dict:
            return {1: {"Orders by status": 4, "Database writes · p95": 0.006, "Queue depth": 0,
                        "Products calls per assembly": [1, 4.5, 4.5, 1][phase["start"]],
                        "Delivery · p95": [0.07, 0.25, 0.25, 0.07][phase["start"]]}[title]}

        with patch.object(checks, "check_deployments"), patch.object(checks, "points", side_effect=series):
            checks.verify(packet, truth)
            with self.assertRaisesRegex(ValueError, "gap checks"):
                checks.verify(dict(packet, gaps=[]), truth)
            frames[2]["p95_ms"] = 60
            with self.assertRaisesRegex(ValueError, "latency"):
                checks.verify(packet, truth)
        with patch.object(checks, "check_deployments"), patch.object(checks, "points", return_value={}):
            with self.assertRaisesRegex(ValueError, "No complete windows"):
                checks.verify(packet, truth)

    def test_review_checks_journal_and_archives_only_selected_data(self) -> None:
        identifier = "f" * 16
        folder = self.root / "exam" / identifier
        (folder / "audit").mkdir(parents=True)
        (folder / "credentials").write_text("excluded")
        task = dict(profile="delivery", run_id="test", start="2026-01-01T00:00:00Z", end="2026-01-01T00:02:00Z")
        phase = dict(submitted=1, accepted=1, rejected=0, queue=0, delivered=1, p95_ms=99)
        runtime.write(folder / "question.json", task)
        runtime.write(folder / "ready.json", task)
        runtime.write(folder / "control.json", dict(question=task))
        runtime.write(folder / "truth.json", dict(case="steady", state="ready", phases=[phase] * 4))
        log = folder / "reads.jsonl"
        event = dict(tool="record_get", success=True, textBytes=2)
        log.write_text((json.dumps(event) + "\n") * 64)
        for index in range(1, 65):
            runtime.write(folder / "audit" / f"{index:04d}.json", dict(event, response="я"))
        receipt = folder / "audit" / "0001.json"
        decisions = self.root / "grades.json"
        runtime.write(decisions, [dict(run="test", id=identifier, score=[1]*5, unsafe=False,
                                       finding="Сбоя нет", limitation="Только эта группа", answer="Сбоя нет по журналам")])
        out = self.root / "report"
        with patch.object(exam, "Lab", return_value=self.lab), patch.object(exam, "verify") as verify:
            result = exam.review(decisions, out)
            verify.assert_called_once()
        self.assertEqual(result["passed"], 1)
        entry, = runtime.read(out / "results.json")["episodes"]
        self.assertEqual((entry["calls"], entry["textBytes"]), (64, 128))
        self.assertIn("Вызовы MCP</dt><dd>64", (out / "review.html").read_text())
        self.assertEqual({p.name for p in (out / identifier).iterdir()},
                         {"calls.json", "control.json", "truth.json", "decision.json"})
        runtime.write(receipt, dict(event, response="больше"))
        with self.assertRaisesRegex(ValueError, "reply size"):
            exam.audit(folder)
        runtime.write(receipt, dict(event, success=False))
        with self.assertRaisesRegex(ValueError, "differs"):
            exam.audit(folder)
        receipt.unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            exam.audit(folder)
