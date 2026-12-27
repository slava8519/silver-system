"""Cross-interface acceptance for the delivery report, using only throwaway vaults."""

from __future__ import annotations

from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.__main__ import command_line, run
from second_brain.core import storage
from second_brain.inbox.api import Batch
from second_brain.interfaces.web.planning_web import plan_data
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Cycles, Deadlines, Gantt, GanttFeedback, GanttReport, Planning, set_outcome
from second_brain.planning.delivery_projection import plan_day
from second_brain.search.source_visibility import redact_report
from second_brain.vault.api import check_vault

if __package__:
    from .test_delivery_browser import delivery_fixture
else:
    from test_delivery_browser import delivery_fixture


class DeliveryReportTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Synthetic")
        self.report = GanttReport(self.root)
        self.plan = Planning(self.root)
        self.keys = KeyResults(self.root)
        self.samples = 0

    def fixture(self):
        self.data = delivery_fixture(self.root)
        self.pid = self.data["plan"]
        self.day = self.data["day"]
        self.goal = self.data["goals"][0]
        self.issue = dict(objectiveId=self.goal["id"], field="escalation", sources=[self.data["proof"]],
                          action="Службе доступа выдать пропуск", blocked="Доступ закрыт",
                          resultId=self.goal["first"], confirmed=True, external=True, unresolved=True)
        return self.report.view(self.pid)

    def cli(self, *args):
        return run(command_line().parse_args(["--vault", str(self.root), "gantt-report", self.pid, *args]))

    def note(self, text):
        self.samples += 1
        path = storage.create(self.root, "note", f"Сверка {self.samples}", text)
        return {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"]}

    def write(self, draft, *changes, actor="ai"):
        return self.report.brief(self.pid, self.day, draft["revision"], list(changes), actor=actor)

    def test_explicit_quarter_titles_pin_the_correct_year(self):
        self.assertEqual(plan_day("2027-Q1", "2026-12-29"), "2027-01-01")
        self.assertEqual(plan_day({"period": "2024-Q3", "title": "Любой заголовок"}, "2026-12-29"), "2024-09-30")
        self.assertEqual(plan_day("2032-Q2", "2032-05-04"), "2032-05-04")
        for title_or_plan in ("I квартал 2027", "OKR III квартал 2024", "Разобрать Q2 2024", {"title": "I квартал 2027"}):
            self.assertEqual(plan_day(title_or_plan, "2026-12-29"), "2026-12-29")

    def test_calendar_filter_cannot_move_a_delivery_or_reuse_a_future_reading(self):
        self.pid = self.plan.create_plan("Q1 2026")["id"]
        area = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        goal = self.keys.create_objective("Проверка", plan_id=self.pid, direction=area)["id"]
        kr = self.keys.create("Автоматизация", objective_id=goal)
        with patch("second_brain.planning.gantt_outcomes.date", wraps=date) as clock:
            clock.today.return_value = date(2026, 1, 1)
            set_outcome(self.root, self.pid, "result/" + kr["id"], mode="metric", start="2026-02-01",
                        due_month="2026-03", revision=self.plan.view(self.pid)["revision"])
        for mode in ("once", "every"):
            kr = self.keys.add_criterion(kr["id"], title=mode, kind="numeric", unit="%", operator=">=",
                target=60, period="month", mode=mode, ratio=True, request_id=mode, revision=kr["revision"])

        def measurements(month=None):
            data = GanttReport(self.root, metric_month=month).view(self.pid, "2026-03-15")
            row, = data["objectives"][0]["results"]
            self.assertEqual((row["deliveryMonth"], row["deliveryStatus"]), ("2026-03", "agreed"))
            self.assertEqual(row["outcome"]["start"], "2026-02-01")
            self.assertIsNone(row["workReadiness"])
            return row["metrics"]

        for stamp, n, d in (("01-31", 1, 10), ("02-28", 60, 100), ("03-02", 0, 0), ("03-05", 0, 4),
                            ("03-14", 0, 10), ("03-20", 18, 20)):
            day = "2026-" + stamp
            source = self.note(f"{day}. Через интерфейс без ручных шагов выполнено {n} из {d} прогонов.")
            for c in kr["criteria"]:
                kr = self.keys.observe_criterion(kr["id"], c["id"], date=day, numerator=n, denominator=d,
                                                  revision=kr["revision"], source=source)
            if stamp in ("02-28", "03-02"):
                expected = "missing" if stamp == "02-28" else "noBase"
                self.assertEqual([m["status"] for m in measurements()], [expected]*2)
        once, every = measurements()
        for m in (once, every):
            self.assertEqual(m["status"], "interim")
            self.assertIsNone(m["met"])
            self.assertEqual((m["measurement"]["date"], m["measurement"]["value"]), ("2026-03-14", "0"))
            self.assertEqual(m["previous"]["measurement"]["value"], "60")
            self.assertTrue(m["previous"]["met"])
            self.assertNotIn("2026-03-20", str(m))
        self.assertEqual((once["confirmedMet"], once["confirmedWindow"]), (True, "2026-02"))
        self.assertEqual((every["confirmedMet"], every["confirmedWindow"]), (False, "2026-01"))
        self.assertEqual([m["met"] for m in measurements("2026-02")], [True, True])
        self.assertEqual([m["status"] for m in measurements("2026-04")], ["missing"]*2)

    def test_auto_read_manual_feedback_and_two_formats(self):
        draft = self.fixture()
        self.assertEqual(draft, self.report.view(self.pid))
        self.assertEqual(len(draft["objectives"]), 3)
        self.assertEqual(draft["snapshots"], [])
        self.assertTrue(all(g["escalation"]["status"] == "unchecked" for g in draft["objectives"]))
        self.assertEqual(self.cli("--full")["revision"], draft["revision"])
        pending = GanttFeedback(self.root)
        for row in list(pending.pending(self.pid)):
            pending.acknowledge(row["id"], row["token"])
        self.assertFalse(list(pending.pending(self.pid)))
        for goal in self.data["goals"]:
            report = self.report.view(self.pid)
            card = self.cli("--result", goal["second"])["objectives"][0]["results"][0]
            self.assertEqual(card["deliveryStatus"], "proposed")
            plan_data(self.root, "/api/plan/outcome", dict(id=self.pid, ownerKey="result/" + goal["second"],
                      mode="deadline", dueMonth=self.data["proposed"], revision=report["planRevision"]), post=True)
            after = self.cli("--result", goal["second"])["objectives"][0]["results"][0]
            self.assertIsNone(after["outcome"]["due"])
            self.assertEqual(after["deliveryStatus"], "agreed")
            self.assertEqual(Gantt(self.root).view(self.pid)["revision"], self.report.view(self.pid)["planRevision"])
        rows = list(pending.pending(self.pid))
        self.assertEqual({row["id"] for row in rows}, {g["second"] for g in self.data["goals"]})
        for row in rows:
            pending.acknowledge(row["id"], row["token"])
        report = self.report.view(self.pid)
        change = dict(objectiveId=self.goal["id"], field="summary", text="Проверены три стенда")
        manual = plan_data(self.root, "/api/plan/report/edit", dict(id=self.pid, asOf=self.day,
                           revision=report["revision"], fragments=[change]), post=True)
        self.assertTrue(self.cli("--objective", self.goal["id"])["objectives"][0]["summary"]["manual"])
        with self.assertRaises(storage.ConflictError):
            self.write(manual, {**change, "sources": [self.data["proof"]]})
        receipt, = list(pending.pending(self.pid))
        self.assertEqual(receipt["id"], self.goal["id"])
        pending.acknowledge(receipt["id"], receipt["token"])
        self.assertFalse(list(pending.pending(self.pid)))
        legacy = GanttReport(self.root, legacy=True)
        old = legacy.save(self.pid, self.day, legacy.view(self.pid)["revision"])
        current = self.report.view(self.pid)
        saved = self.report.save(self.pid, self.day, current["revision"])
        self.assertEqual(self.report.save(self.pid, self.day, current["revision"]), saved)
        self.assertEqual(self.cli("--snapshot", old["snapshotId"], "--full")["objectives"], old["objectives"])
        self.assertEqual(len(saved["snapshots"]), 2)
        cycles = Cycles(self.root)
        cycles.close(self.pid, cycles.preview(self.pid)["revision"])
        closed = self.report.view(self.pid)
        self.assertTrue(closed["readOnly"])
        self.assertEqual(closed["objectives"], saved["objectives"])
        with self.assertRaises(storage.ConflictError):
            self.write(closed, self.issue)
        self.assertEqual(check_vault(self.root)["status"], "ok")

    def test_issue_needs_all_evidence_and_reassessment_after_a_customer_decision(self):
        draft = self.fixture()
        for key, value in (("external", False), ("unresolved", False), ("confirmed", False),
                           ("resultId", self.goal["second"]), ("action", ""), ("blocked", ""),
                           ("sources", [])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.write(draft, {**self.issue, key: value})
        self.assertEqual(self.report.view(self.pid), draft)
        change = dict(objectiveId=self.goal["id"], field="summary", text="Ожидаем пропуск", sources=self.issue["sources"])
        first = self.cli("--as-of", self.day, "--revision", draft["revision"], "--fragments",
                         json.dumps([change, self.issue]), "--full")
        self.assertEqual(first["objectives"][0]["escalation"]["action"], self.issue["action"])
        self.assertEqual(self.write(first, change, self.issue)["revision"], first["revision"])
        filtered = GanttReport(self.root, metric_month=self.data["agreed"]).view(self.pid)
        self.assertEqual(filtered["objectives"][0]["summary"]["status"], "current")
        saved = self.report.save(self.pid, self.day, first["revision"])
        new = self.data["proposed"]
        ref = self.note(f"Заказчик согласовал перенос срока на {new}.")
        set_outcome(self.root, self.pid, "result/" + self.goal["first"], mode="metric", due_month=new,
                    revision=saved["planRevision"], reason="Перенос", customer_decision=True, sources=[ref])
        stale = self.report.view(self.pid)
        self.assertEqual(stale["objectives"][0]["escalation"]["status"], "stale")
        self.assertIsNone(stale["objectives"][0]["escalation"]["text"])
        self.assertEqual(stale["decisions"][0]["to"], new)
        with self.assertRaises(storage.ConflictError):
            self.write(first, self.issue)
        proof = self.note(f"Доступ всё ещё закрыт, срок {new} под угрозой. Нужен пропуск от службы доступа.")
        renewed = self.write(stale, {**self.issue, "sources": [proof]})
        self.assertIn(new, renewed["objectives"][0]["escalation"]["text"])
        empty = dict(objectiveId=self.goal["id"], field="escalation", text="", sources=[self.note("Доступ открыт.")])
        final = self.write(renewed, empty)
        part = final["objectives"][0]["escalation"]
        self.assertEqual((part["status"], part["text"], part["historyTotal"]), ("empty", None, 3))
        self.assertEqual(self.report.view(self.pid, snapshot_id=saved["snapshotId"])["objectives"], saved["objectives"])

    def test_task_shift_cannot_move_result_or_infer_customer(self):
        self.fixture()
        task = self.goal["task"]
        dates = Deadlines(self.root)
        for n in ("22", "23"):
            new = self.data["agreed"] + "-" + n
            proof = self.note(f"Заказчик согласовал перенос срока на {new}.")
            opts = {} if n == "22" else dict(customer_decision=True, reason="По решению заказчика", sources=[proof])
            preview = dates.preview(task, new, **opts)
            dates.apply(task, new, preview["revision"], **opts)
            report = self.report.view(self.pid)
            self.assertEqual(len(report["decisions"]), int(n == "23"))
            card, = [r for g in report["objectives"] for r in g["results"] if r["id"] == self.goal["first"]]
            self.assertEqual(card["deliveryMonth"], self.data["agreed"])
        self.assertEqual(self.cli("--result", self.goal["first"])["decisions"][0]["taskId"], task)

    def test_withdrawn_evidence_in_live_and_saved_briefing(self):
        draft = self.fixture()
        marker = "ПропускСинтетика"
        data = (marker + "\n").encode()
        digest = sha256(data).hexdigest()
        path = f"Sources/Originals/{digest}.txt"
        (self.root / path).write_bytes(data)
        proof = dict(path=path, line=1, quote=marker)
        summary = dict(objectiveId=self.goal["id"], field="summary", text=marker, sources=[proof])
        updated = self.write(draft, summary, {**self.issue, "blocked": marker, "sources": [proof]})
        saved = self.report.save(self.pid, self.day, updated["revision"])
        file = self.root / saved["snapshots"][0]["path"]
        raw = file.read_text()
        self.assertIn(marker, raw)
        incoming = "Inbox/Evidence.txt"
        (self.root / incoming).write_bytes(data)
        Batch(self.root).apply(dict(path=incoming, revision=digest, actions=[
            dict(kind="context", line=1, quote=marker, personal=True)]))
        for report in (self.report.view(self.pid), self.report.view(self.pid, snapshot_id=saved["snapshotId"])):
            self.assertNotIn(marker, str(report))
            self.assertEqual(report["objectives"][0]["summary"]["status"], "stale")
        safe = redact_report(self.root, file, raw)
        self.assertNotIn(marker, safe)
        self.assertIn("Парфюмерия", safe)
        self.assertEqual(len(safe.splitlines()), len(raw.splitlines()))
        self.assertEqual(file.read_text(), raw)
