"""Offline checks for fixed challenge windows, the text budget and call receipts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from lab.analyst import bridge, connections, exam, exam_read, runtime


class ExamReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        replacement = patch.object(runtime, "BASE", self.root)
        replacement.start()
        self.addCleanup(replacement.stop)
        self.lab = runtime.Lab("sample", create=True, delivery=True)
        self.episode = "a0123456789bcdef"
        self.path = self.lab.path / "exam" / self.episode
        self.path.mkdir(parents=True)
        self.task = dict(profile="delivery", run_id=self.lab.project, start="2026-01-02T00:00:00Z",
                         end="2026-01-02T00:02:00Z", question="Проверь часовой пояс")
        runtime.write(self.path / "question.json", self.task)
        runtime.write(self.path / "ready.json", self.task)
        runtime.write(self.path / "truth.json", {"private": "should stay private"})
        with patch("shutil.which", return_value="/tools/docker"):
            connections.export_profile(self.lab)

    def test_unverified_or_superseded_reads_are_refused(self) -> None:
        marker = self.path / "ready.json"
        marker.unlink()
        with self.assertRaisesRegex(ValueError, "not verified"):
            exam_read.query(self.lab, self.episode, "second-brain", "record_get", {})
        runtime.write(marker, dict(self.task, question="different"))
        with self.assertRaisesRegex(ValueError, "not verified"):
            exam_read.published(self.lab, self.episode)

    def test_only_the_selected_episode_is_exposed(self) -> None:
        runtime.write(self.lab.path / "question.json", {"private": "wrong challenge"})
        out = StringIO()
        with patch("sys.argv", ["exam_read", "--id", self.episode, "--run", "sample"]), redirect_stdout(out):
            self.assertEqual(exam_read.main(), 0)
        self.assertEqual(json.loads(out.getvalue()), self.task)
        entries = exam_read.profile(self.lab, self.episode)
        self.assertEqual(set(entries), set(bridge.DELIVERY_TOOLS))
        for source, entry in entries.items():
            self.assertEqual(entry["args"], [str(runtime.HERE / "bridge.py"), "sample", source, self.episode])
        self.assertNotIn(self.episode, (self.lab.path / "mcp.json").read_text())

    def test_rejects_traversal_wrong_identity_and_swapped_directories(self) -> None:
        for bad in ("A" * 16, "0" * 15, "0" * 17, "../" + self.episode, "a" * 15 + "/"):
            with self.assertRaises(ValueError):
                exam_read.profile(self.lab, bad)
        for change in (dict(profile="other"), dict(run_id="other"), dict(end=self.task["start"])):
            runtime.write(self.path / "question.json", dict(self.task, **change))
            with self.assertRaises(ValueError):
                exam_read.profile(self.lab, self.episode)
        runtime.write(self.path / "question.json", self.task)
        elsewhere = self.root / "other"
        self.path.rename(elsewhere)
        self.path.symlink_to(elsewhere)
        with self.assertRaises(ValueError):
            exam_read.profile(self.lab, self.episode)

    def test_promql_windows_cannot_start_in_the_previous_exercise(self) -> None:
        for expr in ("up @ 1000", "up offset 1m", "rate(x[5m])", "x[16s]", "x[1s:1s]"):
            with self.assertRaises(ValueError):
                bridge.exam_lookback(expr)
        client = Mock()
        client.send.return_value = None
        server = bridge.Reader(self.lab, "metrics-lab", client, self.episode)
        args = dict(datasourceUid="shop-prom", expr="rate(x[15s])", queryType="range", stepSeconds=5,
                    startTime=self.task["start"], endTime=self.task["end"])
        msg = dict(method="tools/call", id=1, params=dict(name="query_prometheus", arguments=args))
        server.handle(msg)
        self.assertEqual(args["startTime"], "2026-01-02T00:00:15Z")

    def test_rolling_question_never_changes_a_reader_window(self) -> None:
        client = Mock()
        client.send.return_value = {"id": 1, "result": {"content": []}}
        server = bridge.Reader(self.lab, "metrics-lab", client, self.episode)
        args = dict(datasourceUid="shop-prom", expr="up", queryType="range", stepSeconds=5,
                    startTime=self.task["start"], endTime=self.task["end"])
        msg = dict(method="tools/call", id=1, params=dict(name="query_prometheus", arguments=args))
        runtime.write(self.lab.path / "question.json", dict(self.task, end="2026-01-02T00:03:00Z"))
        server.handle(msg)
        args["endTime"] = "2026-01-02T00:02:01Z"
        with self.assertRaisesRegex(ValueError, "supplied episode"):
            server.handle(msg)
        runtime.write(self.path / "question.json", dict(self.task, question="different"))
        with self.assertRaisesRegex(ValueError, "Reconnect"):
            server.handle(msg)
        self.assertEqual(client.send.call_count, 1)

    def test_audit_captures_success_and_failure_without_leaking_to_metrics(self) -> None:
        with patch.object(exam_read, "Stdio") as stdio:
            client = stdio.return_value.__enter__.return_value
            client.discover.return_value = [dict(name="record_get", inputSchema={"type": "object"})]
            client.call.side_effect = ["запись", RuntimeError("private error")]
            call = (self.lab, self.episode, "second-brain")
            self.assertIn("record_get", exam_read.query(*call, None, {}))
            self.assertEqual(exam_read.query(*call, "record_get", {"id": "abc"}), "запись")
            with self.assertRaises(RuntimeError):
                exam_read.query(*call, "record_get", {"id": "def"})
        log = self.path / "reads.jsonl"
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        for private in ("abc", "def", "private error", "запись"):
            self.assertNotIn(private, log.read_text())
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual([r["success"] for r in rows], [True, True, False])
        self.assertEqual(rows[1]["textBytes"], len("запись".encode()))
        audit = self.path / "audit"
        self.assertEqual(runtime.read(audit / "0001.json")["arguments"], {"id": "abc"})
        self.assertEqual(runtime.read(audit / "0001.json")["response"], "запись")
        self.assertEqual(runtime.read(audit / "0002.json")["error"], "private error")
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in audit.iterdir()))

    def test_parallel_reads_past_45_are_audited_across_sources(self) -> None:
        def submit(index: int) -> str:
            source, tool = ("logs-lab", "query_loki_logs") if index % 2 else ("code-lab", "commit_read")
            return exam_read.query(self.lab, self.episode, source, tool, {"index": index})

        with patch.object(exam_read, "invoke", return_value="ok"):
            exam_read.query(self.lab, self.episode, "logs-lab", None, {})
            with ThreadPoolExecutor(max_workers=8) as pool:
                self.assertEqual(list(pool.map(submit, range(64))), ["ok"] * 64)
        receipts, size = exam.audit(self.path)
        self.assertEqual((len(receipts), size), (64, 128))
        self.assertEqual(sorted(r["arguments"]["index"] for r in receipts), list(range(64)))

    def test_text_budget_still_applies_across_sources(self) -> None:
        def request(source: str, tool: str) -> str:
            return exam_read.query(self.lab, self.episode, source, tool, {})

        with patch.object(exam_read, "invoke", side_effect=["я", "123", "ok"]) as invoke, \
                patch.object(exam_read, "MAX_BYTES", 4):
            request("code-lab", "commit_read")
            with self.assertRaisesRegex(ValueError, "exceeds remaining"):
                request("logs-lab", "query_loki_logs")
            self.assertEqual(request("logs-lab", "query_loki_logs"), "ok")
            with self.assertRaisesRegex(ValueError, "exhausted"):
                request("code-lab", "commit_read")
            self.assertEqual(invoke.call_count, 3)
        receipts, size = exam.audit(self.path)
        self.assertEqual([r["success"] for r in receipts], [True, False, True])
        self.assertEqual(size, 4)
        with patch.object(exam, "MAX_BYTES", 3), self.assertRaisesRegex(ValueError, "text budget"):
            exam.audit(self.path)

    def test_log_and_audit_links_are_rejected(self) -> None:
        log = self.path / "reads.jsonl"
        target = self.root / "outside"
        target.write_text("unchanged")
        log.symlink_to(target)
        with patch.object(exam_read, "invoke") as invoke:
            with self.assertRaises(OSError):
                exam_read.query(self.lab, self.episode, "code-lab", "commit_read", {})
            log.unlink()
            (self.path / "audit").rmdir()
            (self.path / "audit").symlink_to(self.root)
            with self.assertRaises(ValueError):
                exam_read.query(self.lab, self.episode, "code-lab", "commit_read", {})
            invoke.assert_not_called()
        self.assertEqual(target.read_text(), "unchanged")
