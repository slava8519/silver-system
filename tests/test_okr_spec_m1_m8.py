"""Black-box acceptance tests for P1 OKR KR types, metrics & report spec M1-M8."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from typing import Any

from second_brain.core import state_store, storage
from second_brain.core.types import CYCLE_SEAL, PLAN_SCALARS
from second_brain.inbox.api import Capture, Inbox
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr import api as okr_api
from second_brain.planning import api as planning_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli_json
    from .vault_test_helpers import call_mcp, fixed_planning_date, http_json_request
else:
    from cli_test_helpers import run_cli_json
    from vault_test_helpers import call_mcp, fixed_planning_date, http_json_request


class OkrSpecM1ToM8Tests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Synthetic M1-M8")
        self.httpd = server(self.root, 0, mode="work")
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)
        self.mcp = SecondBrainMCPServer(self.root)
        self.addCleanup(self.mcp.close)

        self.dir_it = self.cli("create", "direction", "ИТ-проекты")["id"]
        self.dir_life = self.cli("create", "direction", "Личное")["id"]
        self.dir_perf = self.cli("create", "direction", "Парфюмерия")["id"]

    def cli(self, *args: str) -> Any:
        return run_cli_json(self.root, *args)

    def http(self, path: str, payload: Any = None, *, status: int = 200) -> Any:
        return http_json_request(self.httpd, path, payload, expected_status=status)

    def note_source(self, title: str, body: str, *, direction: str | None = None) -> dict[str, Any]:
        args = ["create", "note", title, "--body", body]
        if direction:
            args.extend(["--direction", direction])
        note = self.cli(*args)
        line = storage.read_record(self.root / note["path"])["body_start"]
        return {"path": note["path"], "line": line, "quote": body.splitlines()[0]}

    def test_m1_monthly_metric_without_deadline_band_and_tree_order(self) -> None:
        plan = self.cli("plan-create", "OKR Q1 2027", "--period", "2027-Q1", "--status", "active", "--request-id", "m1-p")
        g1 = self.cli("okr-objective-create", "Устойчивость", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "m1-g1")
        # Create deadline KR first on disk, then monthly_metric KR 1.7 without any deadline/dueMonth.
        kr_dl = self.cli("okr-create", "КР 1.1 · План", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "Проектный этап", "--request-id", "m1-dl")
        self.cli(
            "gantt-outcome", plan["id"], "result/" + kr_dl["id"], "--mode", "deadline",
            "--due-month", "2027-02", "--actor", "manual", "--revision", self.cli("gantt-outcomes", plan["id"])["revision"],
        )
        criteria = json.dumps([
            {"title": "Прогоны стенда", "kind": "numeric", "period": "month", "mode": "every", "unit": "прогонов", "operator": ">=", "target": "4", "weight": "0.5"},
            {"title": "Ошибки деплоя", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": "<=", "target": "1", "weight": "0.5"},
        ])
        kr_m = self.cli(
            "okr-create", "КР 1.7 · Надёжные прогоны", "--objective-id", g1["id"],
            "--kr-kind", "monthly_metric", "--reason", "Регулярная метрика", "--criteria-json", criteria, "--request-id", "m1-m",
        )
        report = self.http(f"/api/plan/report?id={plan['id']}&asOf=2027-02-15")
        self.assertEqual((report["period"], report["status"], report["months"]), ("2027-Q1", "active", ["2027-01", "2027-02", "2027-03"]))
        rows = report["objectives"][0]["results"]
        self.assertEqual([r["id"] for r in rows], [kr_m["id"], kr_dl["id"]])
        m_row = rows[0]
        self.assertEqual((m_row["krKind"], m_row["layoutBand"], m_row["deliveryMonth"]), ("monthly_metric", "monthly_metrics", None))
        self.assertEqual([entry["month"] for entry in m_row["monthSeries"]], ["2027-01", "2027-02", "2027-03"])

        md = "\n".join(planning_api.delivery_lines(report, False))
        self.assertIn("### КР 1.7 · Надёжные прогоны · Ежемесячная метрика", md)
        self.assertIn("| 2027-01 | 2027-02 | 2027-03 |", md)
        self.assertNotIn("Требуется определить срок", md)
        self.assertLess(md.index("КР 1.7 · Надёжные прогоны"), md.index("КР 1.1 · План"))

        gantt = self.http(f"/api/plan?id={plan['id']}")
        self.assertEqual([r["id"] for r in gantt["objectives"][0]["results"]], [kr_m["id"], kr_dl["id"]])
        g1_tree_krs = [r for r in gantt["tree"] if r["kind"] == "result"]
        self.assertEqual([r["id"] for r in g1_tree_krs], [kr_m["id"], kr_dl["id"]])
        self.assertEqual(g1_tree_krs[0]["krKind"], "monthly_metric")

    def test_m2_three_kr_types_layout_bands_and_quarterly_trend(self) -> None:
        with fixed_planning_date(2026, 12, 20):
            plan = self.cli("plan-create", "OKR Q4 2026", "--period", "2026-Q4", "--status", "active", "--request-id", "m2-p")
            g1 = self.cli("okr-objective-create", "ИТ", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "m2-g1")
            g2 = self.cli("okr-objective-create", "Личное", "--plan", plan["id"], "--direction", self.dir_life, "--request-id", "m2-g2")
            g3 = self.cli("okr-objective-create", "Парфюмерия", "--plan", plan["id"], "--direction", self.dir_perf, "--request-id", "m2-g3")

            kr_m = self.cli(
                "okr-create", "Регулярная метрика", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "Регулярная метрика",
                "--criteria-json", json.dumps([{"title": "Сборки", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "3"}]),
                "--request-id", "m2-m",
            )
            kr_d1 = self.cli("okr-create", "Срок в таблице", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "Срок", "--request-id", "m2-d1")
            self.cli("gantt-outcome", plan["id"], "result/" + kr_d1["id"], "--mode", "deadline", "--due-month", "2026-11", "--actor", "manual", "--revision", self.cli("gantt-outcomes", plan["id"])["revision"])
            kr_unsched = self.cli("okr-create", "Без срока", "--objective-id", g2["id"], "--kr-kind", "deadline", "--reason", "Без срока", "--request-id", "m2-d2")
            kr_q = self.cli("okr-create", "Квартальная выдержка", "--objective-id", g3["id"], "--kr-kind", "quarterly_metric", "--reason", "Квартальная", "--unit", "%", "--target", "85", "--request-id", "m2-q")
            src = self.note_source("Замеры аромата", "2026-10-20 выход 70%.\n2026-11-25 выход 88%.", direction=self.dir_perf)
            r = self.cli("okr-measure", kr_q["id"], "--value", "70", "--date", "2026-10-20", "--source", src["path"], "--line", str(src["line"]), "--display-note", "Окт проба", "--revision", kr_q["revision"])
            self.cli("okr-measure", kr_q["id"], "--value", "88", "--date", "2026-11-25", "--source", src["path"], "--line", str(src["line"] + 1), "--display-note", "Нояб финал", "--revision", r["revision"])

            report = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-12-20")
            by_id = {r["id"]: r for g in report["objectives"] for r in g["results"]}
            self.assertEqual(by_id[kr_m["id"]]["layoutBand"], "monthly_metrics")
            self.assertEqual(by_id[kr_d1["id"]]["layoutBand"], "month_grid")
            self.assertEqual(by_id[kr_unsched["id"]]["layoutBand"], "unscheduled")
            self.assertEqual(by_id[kr_q["id"]]["layoutBand"], "quarterly_metrics")
            trend = by_id[kr_q["id"]]["quarterMetrics"][0]["trend"]
            self.assertEqual([(pt["month"], pt["value"], pt["displayNote"]) for pt in trend], [("2026-10", "70", "Окт проба"), ("2026-11", "88", "Нояб финал")])
            md_ru = "\n".join(planning_api.delivery_lines(report, False))
            md_en = "\n".join(planning_api.delivery_lines(report, True))
            self.assertIn("Динамика: 2026-10 70 % (Окт проба) → 2026-11 88 % (Нояб финал)", md_ru)
            self.assertIn("Trend: 2026-10 70 % (Окт проба) → 2026-11 88 % (Нояб финал)", md_en)
            # Quarter rollover boundary: next-year Q1 window does not silently replay Q4 2026 points.
            next_q = self.http(f"/api/plan/report?id={plan['id']}&asOf=2027-01-02")
            next_by_id = {r["id"]: r for g in next_q["objectives"] for r in g["results"]}
            self.assertEqual(next_by_id[kr_q["id"]]["quarterMetrics"][0]["trend"], [])

    def test_m3_three_months_display_note_and_interim_as_of(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 M3", "--period", "2026-Q4", "--status", "active", "--request-id", "m3-p")
        g1 = self.cli("okr-objective-create", "Прогоны", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "m3-g1")
        kr = self.cli(
            "okr-create", "КР 1.7", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "Ежемесячная", "--weight", "1",
            "--criteria-json", json.dumps([
                {"title": "Прогоны", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "4", "weight": "0.5"},
                {"title": "Эффективность", "kind": "numeric", "period": "month", "mode": "every", "unit": "%", "operator": ">=", "target": "100", "weight": "0.5"},
            ]),
            "--request-id", "m3-kr",
        )
        c1, c2 = kr["criteria"][0]["id"], kr["criteria"][1]["id"]
        src = self.note_source("Логи прогонов", "2026-10-31 пройдено 5 шт и 128%.\n2026-11-15 пройдено 4 шт и 96%.", direction=self.dir_it)
        r = self.cli("okr-criterion-measure", kr["id"], c1, "--value", "5", "--date", "2026-10-31", "--source", src["path"], "--line", str(src["line"]), "--revision", kr["revision"])
        r = self.cli("okr-criterion-measure", kr["id"], c2, "--value", "128", "--date", "2026-10-31", "--source", src["path"], "--line", str(src["line"]), "--display-note", "117к vs 91к/ч", "--revision", r["revision"])
        r = self.cli("okr-criterion-measure", kr["id"], c1, "--value", "4", "--date", "2026-11-15", "--source", src["path"], "--line", str(src["line"] + 1), "--revision", r["revision"])
        r = self.cli("okr-criterion-measure", kr["id"], c2, "--value", "96", "--date", "2026-11-15", "--source", src["path"], "--line", str(src["line"] + 1), "--display-note", "87к vs 91к/ч", "--revision", r["revision"])

        # displayNote validation rejects >60 chars, newlines, and [[ wikilinks.
        for bad_note in ("x" * 61, "line1\nline2", "[[bad]]"):
            self.http("/api/plan/okr/observe", {
                "id": kr["id"], "criterionId": c1, "value": 4, "date": "2026-11-15",
                "source": {"path": src["path"], "line": src["line"] + 1}, "displayNote": bad_note, "revision": r["revision"],
            }, status=400)

        # Regardless of metricMonth, report shows all 3 months; on 2026-11-15: Oct met, Nov interim, Dec future.
        rep = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-11-15&metricMonth=2026-10")
        kr_rep = rep["objectives"][0]["results"][0]
        self.assertEqual(kr_rep["closedMonths"], {"met": 1, "totalClosed": 1, "totalQuarter": 3})
        self.assertEqual([(m["month"], m["state"]) for m in kr_rep["monthSeries"]], [("2026-10", "met"), ("2026-11", "interim"), ("2026-12", "future")])
        self.assertEqual(kr_rep["monthSeries"][0]["criteria"][1]["measurement"]["displayNote"], "117к vs 91к/ч")
        self.assertEqual(kr_rep["monthSeries"][1]["criteria"][1]["measurement"]["displayNote"], "87к vs 91к/ч")

        prog_mid = self.cli("okr-progress", plan["id"], "--result", kr["id"], "--as-of", "2026-11-15")
        self.assertEqual((prog_mid["progress"]["value"], prog_mid["progress"]["readinessBasis"], prog_mid["progress"]["hasEstimates"]),
                         ("100", "monthlyMetricInterim", True))
        # On 2026-11-30 Nov closes with missed criterion (96 < 100) -> 1 of 3 met, mean (100 + 50)/2 = 75%.
        rep_end = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-11-30")
        self.assertEqual((rep_end["objectives"][0]["results"][0]["closedMonths"]["met"], rep_end["objectives"][0]["results"][0]["readiness"]), (1, "75"))
        mcp_prog = call_mcp(self.mcp, "okr_read", {"action": "progress", "plan_id": plan["id"], "as_of": "2026-11-30"})
        self.assertEqual(mcp_prog["progress"]["value"], "75")

    def test_m4_monthly_targets_and_proportional_scoring(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 M4", "--period", "2026-Q4", "--status", "active", "--request-id", "m4-p")
        g1 = self.cli("okr-objective-create", "Пороги", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "m4-g1")
        kr = self.cli(
            "okr-create", "Месячные пороги", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "Пороги",
            "--criteria-json", json.dumps([{
                "title": "Прогоны", "kind": "numeric", "period": "month", "mode": "every",
                "unit": "шт", "operator": ">=", "target": "4", "monthlyTargets": {"2026-10": "3"}, "proportional": True,
            }]),
            "--request-id", "m4-kr",
        )
        cid = kr["criteria"][0]["id"]
        src = self.note_source("Отчёт по прогонам", "2026-10-31 выполнено 3 шт.\n2026-11-30 выполнено 3 шт.\n2026-11-30 запас -1 шт.", direction=self.dir_it)
        r = self.cli("okr-criterion-measure", kr["id"], cid, "--value", "3", "--date", "2026-10-31", "--source", src["path"], "--line", str(src["line"]), "--revision", kr["revision"])
        r = self.cli("okr-criterion-measure", kr["id"], cid, "--value", "3", "--date", "2026-11-30", "--source", src["path"], "--line", str(src["line"] + 1), "--revision", r["revision"])

        kr_neg = self.cli(
            "okr-create", "Пропорциональный ноль", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "Тест 0",
            "--criteria-json", json.dumps([{"title": "Дельта", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "4", "proportional": True}]),
            "--request-id", "m4-kr-neg",
        )
        self.cli("okr-criterion-measure", kr_neg["id"], kr_neg["criteria"][0]["id"], "--value", "-1", "--date", "2026-11-30", "--source", src["path"], "--line", str(src["line"] + 2), "--revision", kr_neg["revision"])

        # definition_at, effective_target, and replay_event handle monthlyTargets & proportional cleanly.
        card_rec, _ = okr_api.parse_key_result(self.root / kr["path"], (self.root / kr["path"]).read_bytes())
        replayed, events = okr_api.read_events(card_rec, root=self.root)
        self.assertTrue(replayed[cid]["proportional"])
        fresh: dict[str, Any] = {}
        for event in events:
            if "id" in event:
                okr_api.replay_event(fresh, event)
        self.assertTrue(fresh[cid]["proportional"])
        defn = okr_api.definition_at(replayed[cid], "2026-10-31")
        self.assertEqual((defn["target"], defn["monthlyTargets"]), ("4", {"2026-10": "3"}))
        self.assertEqual(okr_api.effective_target(defn, "2026-10"), "3")
        self.assertEqual(okr_api.effective_target(defn, "2026-11"), "4")

        rep = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-12-27")
        by_res = {row["id"]: row for row in rep["objectives"][0]["results"]}
        ms = {m["month"]: m for m in by_res[kr["id"]]["monthSeries"]}
        self.assertEqual((ms["2026-10"]["state"], ms["2026-10"]["criteria"][0]["target"]), ("met", "3"))
        self.assertEqual((ms["2026-11"]["state"], ms["2026-11"]["criteria"][0]["target"]), ("missed", "4"))
        # Nov proportional score = 3/4 = 75%; Oct = 100%; mean = 87.5%.
        self.assertEqual(by_res[kr["id"]]["readiness"], "87.5")
        # For proportional=True when _factual_progress() returns None (negative reading -1 in closed Nov), score is "0" (not None).
        ms_neg = {m["month"]: m for m in by_res[kr_neg["id"]]["monthSeries"]}
        self.assertEqual(ms_neg["2026-11"]["criteria"][0]["score"], "0")
        # proportional=True rejects boolean criteria and invalid <= scale without baseline > target.
        with self.assertRaises(ValueError):
            okr_api.KeyResults(self.root).add_criterion(kr["id"], title="Булев", kind="boolean", proportional=True, revision=r["revision"], request_id="m4-bad-bool")

    def test_m5_weighted_sum_no_work_fallback_and_objective_metric(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 M5", "--period", "2026-Q4", "--status", "active", "--request-id", "m5-p")
        g1 = self.cli("okr-objective-create", "Цель 1", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "m5-g1")
        g3 = self.cli("okr-objective-create", "Цель 3", "--plan", plan["id"], "--direction", self.dir_perf, "--request-id", "m5-g3")

        t_dl = self.cli("task-create", "Задача этапная", "--direction", self.dir_it)
        self.cli("task-readiness", t_dl["id"], "--date", "2026-10-15", "--kind", "fact", "--value", "50", "--actor", "manual", "--reason", "Половина", "--revision", t_dl["revision"])
        t_q = self.cli("task-create", "Задача метрики", "--direction", self.dir_perf)
        self.cli("task-readiness", t_q["id"], "--date", "2026-10-15", "--kind", "estimate", "--value", "24", "--actor", "manual", "--reason", "Оценка", "--revision", t_q["revision"])

        kr_m = self.cli("okr-create", "КР 1.7", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "Метрика", "--weight", "0.4", "--criteria-json", json.dumps([{"title": "Сборки", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "2"}]), "--request-id", "m5-m")
        kr_d = self.cli("okr-create", "КР 1.1", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "Этап", "--weight", "0.6", "--task", t_dl["id"], "--request-id", "m5-d")
        self.cli("okr-weight", kr_d["id"], "--task", t_dl["id"], "--value", "1", "--revision", kr_d["revision"])
        kr_q = self.cli("okr-create", "КР 3.1", "--objective-id", g3["id"], "--kr-kind", "quarterly_metric", "--reason", "Квартал", "--unit", "%", "--target", "80", "--weight", "1", "--task", t_q["id"], "--request-id", "m5-q")
        self.cli("okr-weight", kr_q["id"], "--task", t_q["id"], "--value", "1", "--revision", kr_q["revision"])

        # Before any closed month (asOf 2026-09-30): kr_m is monthlyMetricPlanned (None), kr_q is metricPlanned (None, childValue="24").
        board0 = okr_api.KeyResults(self.root).board(plan["id"], as_of="2026-09-30")
        b_g1, b_g3 = board0["objectives"]
        self.assertIsNone(b_g1["results"][0]["progress"]["value"])
        self.assertEqual(b_g1["results"][0]["progress"]["readinessBasis"], "monthlyMetricPlanned")
        self.assertIsNone(b_g3["results"][0]["progress"]["value"])
        self.assertEqual((b_g3["results"][0]["progress"]["readinessBasis"], b_g3["results"][0]["progress"]["childValue"]), ("metricPlanned", "24"))

        # Record Oct measurement (100%) & bind criterion to objective (weight=0 observable metric).
        src = self.note_source("Факт окт", "2026-10-31 пройдено 3 шт.", direction=self.dir_it)
        self.cli("okr-criterion-measure", kr_m["id"], kr_m["criteria"][0]["id"], "--value", "3", "--date", "2026-10-31", "--source", src["path"], "--line", str(src["line"]), "--revision", kr_m["revision"])
        ms_task = self.cli("task-create", "Веха цели", "--kind", "milestone", "--direction", self.dir_it)
        self.cli("plan-add", plan["id"], ms_task["id"])
        self.cli("gantt-metric", plan["id"], kr_m["id"], kr_m["criteria"][0]["id"], "--owner", "objective", "--point", f"{ms_task['id']}=target", "--revision", self.cli("plan-summary", plan["id"])["revision"])

        board1 = okr_api.KeyResults(self.root).board(plan["id"], as_of="2026-10-31")
        self.assertEqual(board1["objectives"][0]["progress"]["value"], "70")  # 0.4 * 100 + 0.6 * 50
        rep1 = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-10-31")
        self.assertEqual((rep1["objectives"][0]["metrics"][0]["id"], rep1["objectives"][0]["metrics"][0]["weight"]), (kr_m["criteria"][0]["id"], "0"))

    def test_m6_deadline_creation_and_nondestructive_kr_kind_switching(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 M6", "--period", "2026-Q4", "--status", "active", "--request-id", "m6-p")
        g1 = self.cli("okr-objective-create", "Переключения", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "m6-g1")
        task = self.cli("task-create", "Подготовить сборку", "--direction", self.dir_it)
        kr = self.cli("okr-create", "Проектный КР", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "Этапный КР", "--task", task["id"], "--request-id", "m6-kr")
        self.assertEqual(self.cli("okr-show", kr["id"], "--criteria")["items"], [])

        # Set deadline dueMonth, then reject deadline -> monthly_metric without clearDeadline + reason.
        self.cli("gantt-outcome", plan["id"], "result/" + kr["id"], "--mode", "deadline", "--due-month", "2026-11", "--actor", "manual", "--revision", self.cli("gantt-outcomes", plan["id"])["revision"])
        self.http("/api/plan/outcome", {"id": plan["id"], "ownerKey": "result/" + kr["id"], "mode": "monthly_metric", "revision": self.cli("gantt-outcomes", plan["id"])["revision"]}, status=400)
        self.cli("gantt-outcome", plan["id"], "result/" + kr["id"], "--mode", "monthly_metric", "--clear-deadline", "--actor", "manual", "--reason", "Переводим в регулярную метрику", "--revision", self.cli("gantt-outcomes", plan["id"])["revision"])

        added = self.cli("okr-criterion-add", kr["id"], "Частота", "--kind", "numeric", "--period", "month", "--mode", "every", "--unit", "шт", "--operator", ">=", "--target", "2", "--request-id", "m6-c1", "--revision", kr["revision"])
        src = self.note_source("Факт M6", "2026-10-25 выполнено 2 шт.", direction=self.dir_it)
        obs = self.cli("okr-criterion-measure", kr["id"], added["criterion"]["id"], "--value", "2", "--date", "2026-10-25", "--source", src["path"], "--line", str(src["line"]), "--revision", added["revision"])
        # Also verify explicit boolean criterion on a deadline KR hides "Цель — да" in v2.1 delivery_lines.
        kr = self.cli("okr-criterion-add", kr["id"], "Чек", "--kind", "boolean", "--request-id", "m6-bool", "--revision", obs["revision"])
        self.cli("gantt-outcome", plan["id"], "result/" + kr["id"], "--mode", "deadline", "--due", "2026-12-20", "--actor", "manual", "--reason", "Финальный срок", "--revision", self.cli("gantt-outcomes", plan["id"])["revision"])
        hist = self.cli("okr-criterion-show", kr["id"], added["criterion"]["id"], "--history", "measurements")
        self.assertEqual(hist["items"][0]["value"], "2")
        self.assertEqual(self.cli("okr-show", kr["id"])["tasks"][0]["id"], task["id"])
        rep = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-12-20")
        self.assertNotIn("Цель — да", "\n".join(planning_api.delivery_lines(rep, False)))

    def test_m7_pre_quarter_active_and_draft_period_metadata(self) -> None:
        active_future = self.cli("plan-create", "OKR Q1 2027", "--period", "2027-Q1", "--status", "active", "--request-id", "m7-act")
        bounded = self.cli("plan-create", "Q1 Bounds", "--period", "2027-Q1", "--start", "2027-01-10", "--end", "2027-03-20", "--status", "active", "--request-id", "m7-bnd")
        draft_future = self.cli("plan-create", "Драфт Q2 2027", "--period", "2027-Q2", "--status", "draft", "--request-id", "m7-dr")
        g_dr = self.cli("okr-objective-create", "Черновая цель", "--plan", draft_future["id"], "--direction", self.dir_it, "--request-id", "m7-gdr")
        self.cli("okr-create", "Черновой КР", "--objective-id", g_dr["id"], "--request-id", "m7-krdr")
        view = self.http(f"/api/plan?id={active_future['id']}")
        self.assertEqual((view["period"], view["status"]), ("2027-Q1", "active"))
        self.assertEqual(planning_api.plan_day(view, "2026-12-27"), "2027-01-01")
        bview = self.http(f"/api/plan?id={bounded['id']}")
        self.assertEqual((bview["period"], bview["status"], bview["start"], bview["end"]), ("2027-Q1", "active", "2027-01-10", "2027-03-20"))
        self.assertEqual(planning_api.plan_day(bview, "2026-12-27"), "2027-01-10")
        empty_draft = self.cli("plan-create", "Пустой драфт Q2", "--period", "2027-Q2", "--status", "draft", "--request-id", "m7-empty")
        rep_empty = self.http(f"/api/plan/report?id={empty_draft['id']}")
        self.assertEqual((rep_empty["period"], rep_empty["status"]), ("2027-Q2", "draft"))
        rep_draft = self.http(f"/api/plan/report?id={draft_future['id']}")
        self.assertEqual((rep_draft["period"], rep_draft["status"]), ("2027-Q2", "draft"))

    def test_m8_historical_cycle_seal_and_redact_gantt_report(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 2026", "--period", "2026-Q4", "--status", "active", "--request-id", "m8-p")
        g1 = self.cli("okr-objective-create", "Надёжность", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "m8-g1")
        t1 = self.cli("task-create", "Прогон", "--direction", self.dir_it, "--due", "2026-11-20")
        self.cli("task-readiness", t1["id"], "--date", "2026-11-20", "--kind", "fact", "--value", "73.2300000000000000006", "--actor", "manual", "--reason", "Точность", "--revision", t1["revision"])
        kr_dl = self.cli("okr-create", "КР Легаси", "--objective-id", g1["id"], "--task", t1["id"], "--request-id", "m8-dl")
        self.cli("okr-weight", kr_dl["id"], "--task", t1["id"], "--value", "1", "--revision", kr_dl["revision"])
        self.cli("okr-weight", kr_dl["id"], "--value", "1", "--revision", self.cli("okr-show", kr_dl["id"])["revision"])
        self.cli("gantt-outcome", plan["id"], "result/" + kr_dl["id"], "--mode", "deadline", "--due-month", "2026-11", "--actor", "manual", "--revision", self.cli("gantt-outcomes", plan["id"])["revision"])

        # Save a clean v2.1 report snapshot AND a snapshot containing a Sources/Originals source that becomes unavailable -> verify redact_gantt_report.
        kr_m = self.cli("okr-create", "КР Метрика", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "Метрика", "--weight", "0", "--criteria-json", json.dumps([{"title": "Сборки", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "2"}]), "--request-id", "m8-m")
        cap = Capture(self.root).save_file("Замер.md", "2026-10-30 секретный замер 2 шт.\n".encode("utf-8"))
        inbox = Inbox(self.root)
        processed = inbox.process({
            "path": cap["path"], "revision": cap["revision"],
            "person": {"name": "Куратор", "new": True},
            "facts": [{"kind": "observation", "direction": self.dir_it, "visibility": "shared", "line": 1, "text": "2026-10-30 секретный замер 2 шт."}],
        })
        src_orig = {**processed["source"], "line": 1}
        self.cli("okr-criterion-measure", kr_m["id"], kr_m["criteria"][0]["id"], "--value", "2", "--date", "2026-10-30", "--source", src_orig["path"], "--line", "1", "--display-note", "Секретная заметка", "--revision", kr_m["revision"])

        rep_clean = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-11-30")
        saved = self.http("/api/plan/report/save", {"id": plan["id"], "asOf": "2026-11-30", "revision": rep_clean["revision"]})
        snap_path = self.root / saved["snapshots"][0]["path"]
        raw = snap_path.read_text(encoding="utf-8")
        self.assertEqual(planning_api.redact_gantt_report(self.root, snap_path, raw), raw)

        # Close plan with CYCLE_SEAL while all sources are intact -> check_vault == ok.
        close_prev = self.cli("plan-close", plan["id"])
        closed = self.cli("plan-close", plan["id"], "--apply", close_prev["revision"])
        plan_path = self.root / closed["path"]
        plan_rec, _ = storage.parse_record(plan_path, plan_path.read_bytes(), kinds=("plan",), optional_scalars=PLAN_SCALARS)
        self.assertIn(CYCLE_SEAL, plan_rec["field_lines"])
        self.assertEqual(vault_api.check_vault(self.root)["status"], "ok")

        # Remove original -> redaction keeps line count identical while hiding restricted displayNote.
        (self.root / src_orig["path"]).unlink()
        safe = planning_api.redact_gantt_report(self.root, snap_path, raw)
        self.assertEqual(len(safe.splitlines()), len(raw.splitlines()))
        self.assertNotIn("Секретная заметка", safe)

    def test_monthly_metric_with_mid_quarter_start_marks_prior_months_inactive(self) -> None:
        from second_brain.okr.monthly_metrics import evaluate_monthly_metric
        from second_brain.planning.delivery_markdown import delivery_lines

        kr = {"id": "kr-feb-mar", "outcome": {"mode": "monthly_metric", "start": "2027-02-01"}}
        criteria = [{
            "id": "c1", "title": "Доля стресс-тестов", "shortLabel": "Стресс-тесты через UI",
            "kind": "numeric", "unit": "%", "operator": ">=", "target": "60",
            "period": "month", "mode": "every", "ratio": False, "primary": True,
            "history": [{
                "date": "2027-02-26", "value": "70", "unit": "%", "period": "month",
                "window": "2027-02", "ratio": False,
                "source": {"path": "Notes/R.md", "line": 1},
            }],
        }]
        res = evaluate_monthly_metric(kr, criteria, quarter_months=["2027-01", "2027-02", "2027-03"], cutoff="2027-02-28")
        self.assertEqual([m["state"] for m in res["monthSeries"]], ["inactive", "met", "future"])
        self.assertEqual(res["monthSeries"][0]["criteria"], [])
        self.assertEqual(res["closedMonths"], {"met": 1, "totalClosed": 1, "totalQuarter": 2})
        self.assertEqual(res["value"], "100")
        self.assertEqual(res["readinessBasis"], "monthlyMetricInterim")

        # Markdown export marks inactive month cleanly in RU and EN
        report = {
            "id": "p1", "title": "OKR Q1 2027", "status": "draft", "period": "2027-Q1",
            "asOf": "2027-02-28", "months": ["2027-01", "2027-02", "2027-03"], "decisions": [],
            "objectives": [{
                "id": "o1", "title": "Цель 3", "results": [{
                    "id": "kr-feb-mar", "title": "КР 3.5", "krKind": "monthly_metric",
                    "layoutBand": "monthly_metrics", "weight": "0.3", "readiness": "100",
                    "hasEstimates": True, "closedMonths": res["closedMonths"],
                    "monthSeries": res["monthSeries"],
                }],
            }],
        }
        ru_md = "\n".join(delivery_lines(report, en=False))
        en_md = "\n".join(delivery_lines(report, en=True))
        self.assertIn("Не в периоде", ru_md)
        self.assertIn("1 из 2 мес.", ru_md)
        self.assertIn("Not active", en_md)
        self.assertIn("1 of 2 mo.", en_md)

        # Future-quarter draft plan clamps default Gantt metricMonth into the plan quarter
        future_plan = self.cli("plan-create", "Будущий Q1", "--period", "2099-Q1", "--status", "draft")
        view = planning_api.Gantt(self.root).view(future_plan["id"])
        self.assertEqual(view["metricMonth"], "2099-01")


if __name__ == "__main__":
    unittest.main()
