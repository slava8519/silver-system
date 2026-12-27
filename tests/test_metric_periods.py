"""One sourced criterion in its current and historical measurement windows."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

from second_brain.__main__ import command_line, run
from second_brain.core import storage
from second_brain.inbox.api import Batch, Inbox
from second_brain.interfaces.web.planning_web import planning_request
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.okr.api import KeyResults, metric_window
from second_brain.okr.metric_progress import metric_progress
from second_brain.planning.api import Planning, Gantt
from second_brain.vault.api import check_vault


if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


class PeriodTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Synthetic")
        self.planning = Planning(self.root)
        self.plan = self.planning.create_plan("План")["id"]
        self.service = KeyResults(self.root)
        self.chart = Gantt(self.root)
        self.index = 0

    def result(self, area: str = "ИТ", **fields: Any) -> dict:
        item = storage.read_record(storage.create(self.root, "direction", area))
        goal = self.service.create_objective("Цель", plan_id=self.plan, direction=item["id"])
        return self.service.create("Проверить", objective_id=goal["id"], **fields)

    def proof(self, text: str) -> dict:
        self.index += 1
        path = storage.create(self.root, "note", f"Протокол {self.index}", text)
        return {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"]}

    def cli(self, *args: str) -> dict:
        return run(command_line().parse_args(["--vault", str(self.root), *args]))

    def percent(self, row: dict, mode: str = "once", primary: bool = False) -> dict:
        return self.service.add_criterion(row["id"], title=mode, kind="numeric", unit="%", operator=">=",
            target=60, period="month", mode=mode, ratio=True, primary=primary, request_id=mode, revision=row["revision"])

    def observation(self, row: dict, cid: str, day: str, n: int, d: int) -> dict:
        proof = self.proof(f"{day}. Через интерфейс без ручных шагов выполнено {n} из {d} прогонов.")
        data = dict(numerator=n, denominator=d, date=day, revision=row["revision"], source=proof)
        saved = self.service.observe_criterion(row["id"], cid, **data)
        self.assertEqual(self.service.observe_criterion(row["id"], cid, **data), saved)
        return saved

    def test_once_and_every_share_periods_but_not_final_verdict(self) -> None:
        row = self.percent(self.result(unit="%", target=60), primary=True)
        row = self.percent(row, mode="every")
        ids = [c["id"] for c in row["criteria"]]
        for day, n, d in (("01-31", 1, 10), ("02-28", 60, 100), ("03-05", 0, 4), ("03-14", 0, 10), ("03-20", 18, 20)):
            for cid in ids:
                row = self.observation(row, cid, f"2026-{day}", n, d)
        metrics = self.chart.view(self.plan, as_of="2026-03-15")["metrics"]
        self.assertEqual([item["confirmedMet"] for item in metrics], [True, False])
        self.assertEqual([item["confirmedWindow"] for item in metrics], ["2026-02", "2026-01"])
        for item in metrics:
            self.assertEqual(item["status"], "interim")
            self.assertIsNone(item["met"])
            self.assertEqual(item["measurement"]["date"], "2026-03-14")
            self.assertEqual(item["measurement"]["value"], "0")
            self.assertEqual(item["measurement"]["denominator"], 10)
            self.assertEqual(item["previous"]["measurement"]["value"], "60")
            self.assertTrue(item["previous"]["met"])
            self.assertEqual(len(item["history"]), 4)
            self.assertTrue(all(entry["date"] <= "2026-03-15" for entry in item["history"]))
        self.assertEqual([len(c["history"]) for c in self.service.show(row["id"])["criteria"]], [5, 5])
        historical = self.cli("gantt-metrics", self.plan, "--as-of", "2026-03-15", "--month", "2026-02")
        self.assertTrue(historical["items"][0]["met"])
        self.assertNotIn("history", historical["items"][0])
        future = metric_window(metrics, "2026-03-15", "2026-04")[0]
        self.assertEqual(future["status"], "missing")
        self.assertIsNone(future["measurement"])
        self.assertIsNone(future["previous"])
        self.assertEqual(check_vault(self.root)["status"], "ok")

    def test_quarter_rule_uses_deciding_sample_not_latest_month(self) -> None:
        row = self.percent(self.result())
        row = self.percent(row, mode="every")
        ids = [c["id"] for c in row["criteria"]]
        for day, n in (("2026-01-31", 7), ("2026-02-28", 8), ("2026-03-05", 0), ("2026-03-30", 10)):
            for cid in ids:
                row = self.observation(row, cid, day, n, 10)
        for day, expected in (("2026-01-31", None), ("2026-02-28", None), ("2026-03-15", None), ("2026-03-31", "100")):
            with patch("second_brain.okr.okr_criteria_summary.date", wraps=date) as clock:
                clock.today.return_value = date.fromisoformat(day)
                once, every = self.service.board(self.plan)["objectives"][0]["results"][0]["criteria"]
                self.assertEqual(metric_progress([once]), "100")
                self.assertEqual(metric_progress([every]), expected)
                if day == "2026-03-15":
                    self.assertEqual(once["measurement"]["value"], "0")
                    self.assertEqual(once["confirmation"][0]["date"], "2026-01-31")
                if expected:
                    every["confirmation"][0]["source"]["unavailable"] = True
                    self.assertIsNone(metric_progress([every]))

    def test_owner_threshold_and_units_are_protected_and_auditable(self) -> None:
        row = self.result()
        row = planning_request(self.root, "/api/plan/okr/criterion", {
            "id":row["id"], "revision":row["revision"], "title":"Отклик p95", "kind":"numeric",
            "period":"test", "unit":"мс", "target":200, "operator":"<=", "requestId":"response",
        }, post=True)
        criterion = row["criteria"][0]
        self.assertEqual(criterion["definition"]["actor"], "manual")
        row = self.service.observe_criterion(row["id"], criterion["id"], value=180, date="2026-01-01",
            revision=row["revision"], source=self.proof("2026-01-01. p95 по итогам теста — 180 мс."))
        self.assertTrue(row["criteria"][0]["met"])
        self.assertIn("recordedAt", row["criteria"][0]["measurement"])
        before = row["revision"]
        args = ("okr-criterion-target", row["id"], criterion["id"], "--revision", before,
                "--operator", "<=", "--target", "0.15", "--unit", "с")
        source = self.proof("Согласован порог 0.15 с по тому же тесту.")
        evidence = ("--source", source["path"], "--line", str(source["line"]))
        with self.assertRaises(storage.ConflictError):
            self.cli(*args, *evidence)
        self.assertEqual(self.service.show(row["id"])["revision"], before)
        changed = self.cli(*args, *evidence, "--owner-confirmed")
        self.assertEqual(self.cli(*args, *evidence, "--owner-confirmed"), changed)
        self.assertEqual(changed["criterion"]["status"], "incompatible")
        history = self.cli("okr-criterion-show", row["id"], criterion["id"], "--history", "targets")
        event, = history["items"]
        self.assertEqual(event["actor"], "ai")
        self.assertTrue(event["ownerConfirmed"])
        self.assertEqual(event["source"]["path"], source["path"])
        self.assertEqual(event["fromUnit"], "мс")
        self.assertEqual(event["unit"], "с")
        self.assertEqual(check_vault(self.root)["status"], "ok")

    def test_withdrawn_basis_is_hidden_in_definitions_measurements_and_thresholds(self) -> None:
        marker = "Непубличный тест"
        text = f"2026-02-20. {marker}. По итогам теста 90 операций/ч."

        extracted = self.root / "Sources/Extracted/import/metric.md"
        extracted.parent.mkdir(parents=True, exist_ok=True)
        extracted.write_text(text, encoding="utf-8")
        source = {"path":extracted.relative_to(self.root).as_posix(), "line":1}
        row = self.result()
        row = self.service.add_criterion(row["id"], title="Производительность", kind="numeric",
            unit="операций/ч", operator=">=", target=100, request_id="rate", period="test", revision=row["revision"],
            source=source, reason=marker, actor="manual")
        cid = row["criteria"][0]["id"]
        row = self.service.observe_criterion(row["id"], cid, value=90, date="2026-02-20", revision=row["revision"],
            source=source)
        row = self.service.set_criterion_target(row["id"], cid, operator=">=", target=95,
            revision=row["revision"], source=source, reason=marker, actor="manual")
        self.assertIn(marker, str(row["criteria"][0]["targetHistory"]))
        path = "Inbox/result.txt"
        (self.root / path).write_text(text, encoding="utf-8")
        restricted = Batch(self.root).apply({
            "path":path, "revision":Inbox(self.root).preview(path)["revision"],
            "actions":[{"kind":"context", "line":1, "quote":text, "personal":True}],
        })["source"]
        self.assertEqual(row["criteria"][0]["definition"]["source"]["id"], restricted["id"])
        current = self.service.show(row["id"])
        self.assertEqual(current["revision"], row["revision"])
        criterion = current["criteria"][0]
        self.assertEqual(criterion["status"], "unavailable")
        for entry in [criterion["definition"], criterion["targetBasis"], *criterion["targetHistory"], *criterion["history"]]:
            self.assertTrue(entry["source"]["unavailable"])
            self.assertNotIn("quote", entry["source"])
            self.assertNotIn("href", entry["source"])
        for response in [current, self.chart.view(self.plan),
                         self.cli("okr-criterion-show", row["id"], cid, "--history", "targets"),
                         self.cli("okr-criterion-show", row["id"], cid, "--history", "measurements")]:
            self.assertNotIn(marker, str(response))

    def test_test_period_uses_cutoff_and_preserves_manual_acceptance_date(self) -> None:
        row = self.result()
        row = self.service.add_criterion(row["id"], title="Производительность", kind="numeric",
            unit="операций/ч", operator=">=", target=100, request_id="rate", period="test", revision=row["revision"])
        cid = row["criteria"][0]["id"]
        for day, value in (("2026-02-20", 90), ("2026-03-10", 120)):
            row = self.service.observe_criterion(row["id"], cid, value=value, date=day, revision=row["revision"],
                source=self.proof(f"{day}. Нагрузочный тест — {value} операций/ч."))
        row = self.service.resolve_criterion(row["id"], cid, resolution="accepted_by_stakeholder",
            date="2026-03-12", reason="Согласовано", revision=row["revision"],
            source=self.proof("2026-03-12. Заказчик принял результат."))
        current = self.chart.view(self.plan, as_of="2026-03-15")["metrics"][0]
        early = self.chart.view(self.plan, as_of="2026-03-15", metric_month="2026-02")["metrics"][0]
        self.assertEqual(current["measurement"]["value"], "120")
        self.assertTrue(current["met"])
        self.assertEqual(current["resolution"]["date"], "2026-03-12")
        self.assertEqual(early["measurement"]["value"], "90")
        self.assertFalse(early["met"])
        self.assertIsNone(early["resolution"])
        self.assertEqual(len(row["criteria"][0]["history"]), 2)

    def test_missing_no_base_and_verified_ratio_counts(self) -> None:
        row = self.percent(self.result())
        cid = row["criteria"][0]["id"]
        row = self.observation(row, cid, "2026-02-28", 60, 100)
        control = self.chart.view(self.plan, as_of="2026-03-15")["metrics"][0]
        self.assertEqual(control["status"], "missing")
        self.assertIsNone(control["measurement"])
        self.assertEqual(control["previous"]["measurement"]["numerator"], 60)
        row = self.observation(row, cid, "2026-03-03", 0, 0)
        empty = self.chart.view(self.plan, as_of="2026-03-15")["metrics"][0]
        self.assertEqual(empty["status"], "noBase")
        self.assertIsNone(empty["measurement"]["value"])
        self.assertIsNone(empty["met"])
        for text, n, d, extra in (
            ("2026-03-03. Факт 1 из 10", 2, 10, {}),
            ("2026-03-03. Факт 2 из 100", 2, 10, {}),
            ("2026-03-03. Факт 2 из 10 и 5 из 10", 5, 10, {"literal_span": [17, 24]}),
            ("2026-02-28. Факт 2 из 10", 2, 10, {}),
            ("Факт 2 из 10", 10, 2, {}),
            ("Факт 2 из 10", 2, 0, {}),
            ("Факт 2 из 10", 2, None, {}),
        ):
            with self.subTest(text=text, n=n, d=d, extra=extra), self.assertRaises(ValueError):
                self.service.observe_criterion(row["id"], cid, date="2026-03-03", numerator=n, denominator=d,
                                               revision=row["revision"], source=self.proof(text), **extra)
        self.assertEqual(self.service.show(row["id"])["revision"], row["revision"])
        goal_wording = self.service.observe_criterion(row["id"], cid, date="2026-03-03", numerator=2, denominator=10,
                                                      revision=row["revision"], source=self.proof("Цель 2 из 10"))
        self.assertEqual(goal_wording["criteria"][0]["history"][-1]["value"], "20")
        self.assertEqual(self.chart.view(self.plan, as_of="2026-03-15")["metrics"][0]["measurement"]["value"], "20")

    def test_unit_revision_retains_old_values_and_source_through_primary_and_secondary_paths(self) -> None:
        row = self.result("Парфюмерия", unit="г", target=2)
        for primary in (True, False):
            row = self.service.add_criterion(row["id"], title="Масса", kind="numeric", unit="г", operator="<=",
                target=2, period="test", primary=primary, request_id=str(primary), revision=row["revision"])
            cid = row["criteria"][-1]["id"]
            sample = self.proof("2025-11-24. Факт 1 г.")
            row = self.service.observe_criterion(row["id"], cid, date="2025-11-24", value=1,
                                                 revision=row["revision"], source=sample)
            self.assertTrue(row["criteria"][-1]["met"])
            row = self.service.set_criterion_target(row["id"], cid, operator="<=", target=2000,
                                                    revision=row["revision"], unit="мг")
            self.assertEqual(row["criteria"][-1]["status"], "incompatible")
            self.assertIsNone(row["criteria"][-1]["measurement"])
            row = self.service.observe_criterion(row["id"], cid, date="2026-05-04", value=1200,
                                                 revision=row["revision"], source=self.proof("2026-05-04. Факт 1200 мг."))
            current = self.service.show(row["id"])["criteria"][-1]
            self.assertEqual([v["unit"] for v in current["history"]], ["г", "мг"])
            self.assertEqual(current["targetHistory"][-1]["fromUnit"], "г")
            self.assertEqual(current["targetHistory"][-1]["unit"], "мг")
            past = self.chart.view(self.plan, as_of="2025-11-30")["metrics"][-1]
            self.assertEqual((past["measurement"]["value"], past["unit"], past["target"]), ("1", "г", "2"))
        self.assertEqual(check_vault(self.root)["status"], "ok")

    def test_quarter_count_and_boolean_test_and_cli_web(self) -> None:
        row = self.result("Личное")
        def web(action: str, r: dict, **fields: Any) -> dict:
            return planning_request(self.root, "/api/plan/okr/" + action, {
                "id": r["id"], "revision": r["revision"], **fields}, post=True)
        row = web("criterion", row, requestId="quarter", title="Тренировки",
                  kind="numeric", unit="занятий", operator=">=", target=8, period="quarter")
        row = web("observe", row, criterionId=row["criteria"][0]["id"], value=0, date="2026-03-14",
                  source=self.proof("2026-03-14. Факт 0 занятий."))
        row = web("criterion", row, requestId="check", title="Проверено", kind="boolean", period="check")
        row = web("observe", row, criterionId=row["criteria"][1]["id"], value=False, date="2026-03-14",
                  source=self.proof("2026-03-14. Проверено — нет."))
        count, answer = self.chart.view(self.plan, as_of="2026-03-15")["metrics"]
        self.assertEqual((count["status"], count["window"], count["measurement"]["value"]), ("interim", "2026-Q1", "0"))
        self.assertIs(answer["measurement"]["value"], False)
        self.assertIs(answer["met"], False)
        self.assertEqual(self.chart.view(self.plan, as_of="2026-04-04")["metrics"][0]["status"], "missing")
        saved = self.cli("okr-criterion-add", row["id"], "Доля", "--kind", "numeric", "--operator", ">=",
                         "--target", "35", "--unit", "%", "--period", "month", "--mode", "once",
                         "--ratio", "--request-id", "percent", "--revision", row["revision"])
        proof = self.proof("2026-03-01. Факт 8/10.")
        cid = saved["criterion"]["id"]
        self.cli("okr-criterion-measure", row["id"], cid, "--date", "2026-03-01", "--source", proof["path"],
                 "--line", str(proof["line"]), "--numerator", "8", "--denominator", "10",
                 "--revision", saved["revision"])
        observed = self.cli("gantt-metrics", self.plan, "--as-of", "2026-03-31")["items"][-1]
        self.assertEqual(observed["measurement"]["value"], "80")
        self.assertTrue(observed["met"])

    def test_browser_observation_and_policy(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Для проверки редактора нужен Node.js.")
        row = self.result()
        self.proof("2026-02-28. Факт 60 из 100 прогонов.")
        server, thread = start_background(self.root)
        self.addCleanup(stop_background, server, thread)
        url = f'http://127.0.0.1:{server.server_port}/?lang=ru#okr/{row["id"]}?plan={self.plan}&section=criteria'
        driver = Path(__file__).parent / "browser" / "okr-periods.mjs"
        with chromium() as profile, profile.cdp() as port:
            run_browser = subprocess.run([node, str(driver), str(port), url], capture_output=True, text=True, timeout=40)
        if run_browser.returncode == 77:
            self.skipTest("Нужен Node.js со встроенным WebSocket.")
        self.assertEqual(run_browser.returncode, 0, run_browser.stderr)
        metric, = self.chart.view(self.plan, as_of="2026-03-15")["metrics"]
        self.assertEqual(metric["previous"]["measurement"]["value"], "60")
        self.assertEqual(metric["mode"], "once")
        self.assertEqual(metric["unit"], "%")
        self.assertEqual(metric["status"], "missing")
        self.assertTrue(metric["confirmedMet"])
        self.assertEqual(len(metric["history"]), 1)
        self.assertEqual(check_vault(self.root)["status"], "ok")
