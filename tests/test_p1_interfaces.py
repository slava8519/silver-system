from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest

from second_brain import mcp_server
from second_brain.__main__ import command_line, run
from second_brain.core import storage
from second_brain.interfaces.web.webserver import server
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Planning

if __package__:
    from .mcp_server_fixture import MCPServerFixture
    from .vault_test_helpers import http_json_request
else:
    from mcp_server_fixture import MCPServerFixture
    from vault_test_helpers import http_json_request


def _source_ref(root: Path, note_path: str, needle: str) -> dict[str, object]:
    lines = (root / note_path).read_text(encoding="utf-8").splitlines()
    line_no = next(i + 1 for i, line in enumerate(lines) if needle in line)
    return {"path": note_path, "line": line_no, "quote": lines[line_no - 1]}


class TestP1CliInterfaces(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "Vault"
        self.parser = command_line()
        self.cli("init")
        self.direction = self.cli("create", "direction", "Инженерия")["id"]
        self.project = self.cli("create", "project", "Платформа", "--direction", self.direction)["id"]
        self.plan = self.cli("plan-create", "OKR Q4 2026", "--period", "2026-Q4")["id"]
        self.obj1 = self.cli("okr-objective-create", "Надёжность", "--plan", self.plan, "--direction", self.direction, "--request-id", "obj1")["id"]
        self.obj2 = self.cli("okr-objective-create", "Скорость", "--plan", self.plan, "--direction", self.direction, "--request-id", "obj2")["id"]
        self.note = self.cli(
            "create", "note", "Метрики Q4", "--direction", self.direction,
            "--body", (
                "2026-10-31 Проведено 5 прогонов. 9 из 10 тестов успешны.\n"
                "2026-11-28 Проведено 4 прогонов. 8 из 10 тестов успешны.\n"
                "2026-11-28 Покрытие составило 65%.\n"
            ),
        )

    def cli(self, *args: str) -> dict:
        return run(self.parser.parse_args(["--vault", str(self.root), *args]))

    def test_cli_create_kr_criteria_measure_order_weights_progress_outcome_and_report(self) -> None:
        t1 = self.cli("task-create", "Автопрогон", "--direction", self.direction)["id"]
        t2 = self.cli("task-create", "Отчётность", "--direction", self.direction)["id"]
        legacy_kr = self.cli(
            "okr-create", "Легаси КР", "--objective-id", self.obj1,
            "--unit", "шт", "--target", "5", "--task", t1, "--request-id", "leg-1",
        )
        self.assertEqual(legacy_kr["unit"], "шт")

        criteria_payload = json.dumps([
            {
                "title": "Прогоны", "kind": "numeric", "period": "month", "mode": "every",
                "unit": "прогонов", "operator": ">=", "target": "4", "weight": "0.6",
                "monthlyTargets": {"2026-10": "5"}, "proportional": True, "shortLabel": "Прогоны/мес",
            },
            {
                "title": "Доля успешных", "kind": "numeric", "period": "month", "mode": "every",
                "unit": "%", "operator": ">=", "target": "80", "weight": "0.4", "ratio": True,
            },
        ])
        kr_m = self.cli(
            "okr-create", "Стабильные прогоны", "--objective-id", self.obj1,
            "--kr-kind", "monthly_metric", "--weight", "0.4", "--context-project", self.project,
            "--task-ids", t2, "--criteria-json", criteria_payload,
            "--owner-confirmed", "--reason", "Утверждено на защите", "--request-id", "kr-m-1",
        )
        self.assertEqual((kr_m["krKind"], kr_m["weight"], kr_m["projectsTotal"]), ("monthly_metric", "0.4", 1))
        self.assertFalse(kr_m["replayed"])
        replay = self.cli(
            "okr-create", "Стабильные прогоны", "--objective-id", self.obj1,
            "--kr-kind", "monthly_metric", "--weight", "0.4", "--context-project", self.project,
            "--task-ids", t2, "--criteria-json", criteria_payload,
            "--owner-confirmed", "--reason", "Утверждено на защите", "--request-id", "kr-m-1",
        )
        self.assertEqual(replay["id"], kr_m["id"])
        self.assertTrue(replay["replayed"])

        c1_id = kr_m["criteria"][0]["id"]
        c2_id = kr_m["criteria"][1]["id"]
        src1 = _source_ref(self.root, self.note["path"], "2026-10-31")
        src2 = _source_ref(self.root, self.note["path"], "2026-11-28 Проведено")
        r = self.cli(
            "okr-criterion-measure", kr_m["id"], c1_id, "--value", "5", "--date", "2026-10-31",
            "--source", src1["path"], "--line", str(src1["line"]), "--quote", src1["quote"],
            "--display-note", "Октябрьский пик", "--revision", kr_m["revision"],
        )
        r = self.cli(
            "okr-criterion-measure", kr_m["id"], c2_id, "--numerator", "9", "--denominator", "10",
            "--date", "2026-10-31", "--source", src1["path"], "--line", str(src1["line"]),
            "--quote", src1["quote"], "--display-note", "9/10 тестов", "--revision", r["revision"],
        )
        r = self.cli(
            "okr-criterion-measure", kr_m["id"], c1_id, "--value", "4", "--date", "2026-11-28",
            "--source", src2["path"], "--line", str(src2["line"]), "--quote", src2["quote"],
            "--revision", r["revision"],
        )

        # Measure primary metric on quarterly_metric KR with displayNote & check short_measurement
        kr_q = self.cli(
            "okr-create", "Покрытие тестами", "--objective-id", self.obj1,
            "--kr-kind", "quarterly_metric", "--unit", "%", "--target", "60",
            "--weight", "0.3", "--reason", "Метрика квартала", "--request-id", "kr-q-1",
        )
        added_c = self.cli(
            "okr-criterion-add", kr_q["id"], "Доп порог", "--kind", "numeric",
            "--unit", "%", "--operator", ">=", "--target", "60", "--period", "month",
            "--mode", "every", "--weight", "0.5", "--month-target", "2026-10=55",
            "--proportional", "--short-label", "Покрытие", "--request-id", "c-extra",
            "--revision", kr_q["revision"],
        )
        self.assertEqual(added_c["criterion"]["monthlyTargets"], {"2026-10": "55"})
        self.assertTrue(added_c["criterion"]["proportional"])
        targeted = self.cli(
            "okr-criterion-target", kr_q["id"], added_c["criterion"]["id"],
            "--operator", ">=", "--target", "60", "--clear-month-targets", "--no-proportional",
            "--revision", added_c["revision"],
        )
        self.assertIsNone(targeted["criterion"].get("monthlyTargets"))
        self.assertFalse(bool(targeted["criterion"].get("proportional")))

        src3 = _source_ref(self.root, self.note["path"], "65%")
        measured = self.cli(
            "okr-measure", kr_q["id"], "--value", "65", "--date", "2026-11-28",
            "--source", src3["path"], "--line", str(src3["line"]), "--quote", src3["quote"],
            "--display-note", "Ноябрьский срез", "--revision", targeted["revision"],
        )
        self.assertEqual(measured["measurement"]["displayNote"], "Ноябрьский срез")
        listed = self.cli("okr-list", "--direction", self.direction)
        q_row = next(x for x in listed["items"] if x["id"] == kr_q["id"])
        self.assertEqual(q_row["measurement"]["displayNote"], "Ноябрьский срез")

        # okr-weights preview + apply
        weights_json = json.dumps([
            {"id": legacy_kr["id"], "weight": "0.3"},
            {"id": kr_m["id"], "weight": "0.4"},
            {"id": kr_q["id"], "weight": "0.3"},
        ])
        w_prev = self.cli("okr-weights", "--scope", "objective", "--owner", self.obj1, "--weights-json", weights_json, "--preview")
        w_app = self.cli("okr-weights", "--scope", "objective", "--owner", self.obj1, "--weights-json", weights_json, "--token", w_prev["token"])
        self.assertTrue(w_app["applied"])

        # okr-order (both comma-separated and space-separated)
        ord1 = self.cli("okr-order", self.plan, "--objectives", f"{self.obj2},{self.obj1}")
        self.assertEqual(ord1["planOrder"]["objectiveOrder"], [self.obj2, self.obj1])
        ord2 = self.cli("okr-order", self.plan, "--objective", self.obj1, "--results", kr_q["id"], kr_m["id"], legacy_kr["id"])
        self.assertEqual(ord2["planOrder"]["resultOrder"][self.obj1], [kr_q["id"], kr_m["id"], legacy_kr["id"]])
        board = self.cli("okr-plan", self.plan, "--view", "objectives")
        self.assertEqual([g["id"] for g in board["items"]], [self.obj2, self.obj1])

        # okr-progress --as-of
        prog_oct = self.cli("okr-progress", self.plan, "--objective", self.obj1, "--as-of", "2026-10-31")
        m_item = next(x for x in prog_oct["items"] if x["id"] == kr_m["id"])
        self.assertEqual(m_item["closedMonths"], {"met": 1, "totalClosed": 1, "totalQuarter": 3})

        # gantt-outcome --mode monthly_metric --clear-deadline --owner-confirmed --reason
        plan_rev = self.cli("gantt-outcomes", self.plan)["revision"]
        out = self.cli(
            "gantt-outcome", self.plan, f"result/{legacy_kr['id']}", "--mode", "monthly_metric",
            "--clear-deadline", "--owner-confirmed", "--reason", "Переход на метрику", "--revision", plan_rev,
        )
        self.assertTrue(out["changed"])

        # gantt-metric owner=objective + gantt-report compact fields
        metrics = self.cli("gantt-metrics", self.plan, "--result", kr_m["id"])["items"]
        self.cli(
            "gantt-metric", self.plan, kr_m["id"], metrics[0]["id"], "--owner", "objective",
            "--short-label", "Цель-индикатор", "--clear", "--revision", out["revision"],
        )
        rep = self.cli("gantt-report", self.plan, "--as-of", "2026-11-30", "--objective", self.obj1)
        g_row = rep["objectives"][0]
        self.assertEqual(g_row["metrics"][0]["shortLabel"], "Цель-индикатор")
        r_m_rep = next(x for x in g_row["results"] if x["id"] == kr_m["id"])
        self.assertEqual(r_m_rep["krKind"], "monthly_metric")
        self.assertEqual(r_m_rep["layoutBand"], "monthly_metrics")
        self.assertEqual(r_m_rep["weight"], "0.4")
        self.assertEqual(len(r_m_rep["monthSeries"]), 3)
        oct_c1, oct_c2 = r_m_rep["monthSeries"][0]["criteria"][0], r_m_rep["monthSeries"][0]["criteria"][1]
        self.assertEqual(oct_c1["measurement"]["displayNote"], "Октябрьский пик")
        self.assertTrue(oct_c1["proportional"])
        self.assertEqual((oct_c2["measurement"]["numerator"], oct_c2["measurement"]["denominator"]), (9, 10))


class TestP1WebInterfaces(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.service = KeyResults(self.root)
        self.area = storage.read_record(storage.create(self.root, "direction", "Продукт"))["id"]
        self.project = storage.read_record(storage.create(self.root, "project", "Ядро", direction=self.area))["id"]
        self.planning = Planning(self.root)
        self.plan = self.planning.create_plan("OKR Q4 2026", period="2026-Q4", status="draft")
        self.obj = self.service.create_objective("Стабильность", plan_id=self.plan["id"], direction=self.area)
        self.obj2 = self.service.create_objective("Рост", plan_id=self.plan["id"], direction=self.area)
        self.note = storage.create(
            self.root, "note", "Замеры", "2026-10-31 Доступность 99.9%.\n2026-12-15 Доступность 99.8%.\n",
            direction=self.area,
        )
        self.httpd = server(self.root, port=0, mode="work")
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)

    def req(self, path: str, status: int = 200, *, data: dict | None = None) -> dict:
        return http_json_request(self.httpd, path, data, expected_status=status)

    def test_web_unified_create_order_weights_criteria_outcome_metric_and_as_of(self) -> None:
        task = self.planning.create_task("Алертинг")
        before_krs = list(self.service.entries())
        self.req("/api/plan/okr/create", 400, data={
            "objectiveId": self.obj["id"], "title": "SLA", "requestId": "bad-1",
            "krKind": "monthly_metric", "outcome": {"due": "2026-11-15"},
        })
        self.assertEqual(list(self.service.entries()), before_krs)

        payload = {
            "objectiveId": self.obj["id"],
            "title": "SLA 99.9%",
            "requestId": "kr-sla-1",
            "krKind": "monthly_metric",
            "weight": "0.6",
            "contextProjectId": self.project,
            "taskIds": [task["id"]],
            "criteria": [{
                "title": "Uptime", "kind": "numeric", "period": "month", "mode": "every",
                "unit": "%", "operator": ">=", "target": "99.9", "monthlyTargets": {"2026-11": "99.5"},
                "proportional": True, "shortLabel": "SLA",
            }],
            "ownerConfirmed": True,
            "reason": "Согласовано",
        }
        created = self.req("/api/plan/okr/create", data=payload)
        self.assertEqual((created["krKind"], created["weight"]), ("monthly_metric", "0.6"))
        self.assertFalse(created["replayed"])
        replayed = self.req("/api/plan/okr/create", data=payload)
        self.assertTrue(replayed["replayed"])
        self.req("/api/plan/okr/create", 409, data={**payload, "title": "Другой"})

        # Criterion add/target with monthlyTargets, clearMonthTargets, proportional, shortLabel, weight
        kr2 = self.req("/api/plan/okr/create", data={
            "objectiveId": self.obj["id"], "title": "Latency", "requestId": "kr-lat-1",
            "krKind": "deadline", "weight": "0.4", "outcome": {"mode": "deadline", "dueMonth": "2026-11"},
        })
        c_added = self.req("/api/plan/okr/criterion", data={
            "id": kr2["id"], "revision": kr2["revision"], "title": "P99", "kind": "numeric",
            "unit": "мс", "operator": "<=", "target": "200", "period": "month", "mode": "every",
            "monthlyTargets": {"2026-10": "250"}, "shortLabel": "P99 ms", "weight": "0.5", "requestId": "c-p99",
        })
        cid = c_added["criteria"][0]["id"]
        self.assertEqual(c_added["criteria"][0]["shortLabel"], "P99 ms")
        c_upd = self.req("/api/plan/okr/criterion-target", data={
            "id": kr2["id"], "criterionId": cid, "revision": c_added["revision"],
            "operator": "<=", "target": "180", "clearMonthTargets": True, "shortLabel": "P99", "weight": "1",
        })
        self.assertIsNone(c_upd["criteria"][0].get("monthlyTargets"))
        self.assertEqual((c_upd["criteria"][0]["shortLabel"], c_upd["criteria"][0]["weight"]), ("P99", "1"))

        # Observe with displayNote (verify stored history and explicit asOf month window + rollover)
        src = _source_ref(self.root, self.note.relative_to(self.root).as_posix(), "99.8%")
        obs = self.req("/api/plan/okr/observe", data={
            "id": created["id"], "criterionId": created["criteria"][0]["id"],
            "value": "99.8", "date": "2026-12-15", "source": src,
            "displayNote": "Без инцидентов", "revision": created["revision"],
        })
        self.assertEqual(obs["criteria"][0]["history"][-1]["displayNote"], "Без инцидентов")
        dec_view = self.service.show(created["id"], as_of="2026-12-20")
        self.assertEqual(dec_view["criteria"][0]["measurement"]["displayNote"], "Без инцидентов")
        jan_view = self.service.show(created["id"], as_of="2027-01-02")
        self.assertIsNone(jan_view["criteria"][0]["measurement"])

        # POST /api/plan/okr/order & /api/plan/okr/weights
        plan_view = self.req(f"/api/plan?id={self.plan['id']}&asOf=2026-10-31")
        ordered = self.req("/api/plan/okr/order", data={
            "planId": self.plan["id"], "objectiveOrder": [self.obj2["id"], self.obj["id"]],
            "revision": plan_view["revision"],
        })
        self.assertEqual(ordered["planOrder"]["objectiveOrder"], [self.obj2["id"], self.obj["id"]])

        weights = self.req("/api/plan/okr/weights", data={
            "scope": "objective", "ownerId": self.obj["id"],
            "items": [{"id": created["id"], "weight": "0.5"}, {"id": kr2["id"], "weight": "0.5"}],
        })
        self.assertTrue(weights["applied"])
        self.req("/api/plan/okr/weights", 400, data={
            "scope": "objective", "ownerId": self.obj["id"],
            "items": [{"id": created["id"], "weight": "0.3"}],
        })

        # POST /api/plan/metric with owner="objective" and shortLabel on a deadline objective
        metric_saved = self.req("/api/plan/metric", data={
            "id": self.plan["id"], "resultId": created["id"],
            "criterionId": created["criteria"][0]["id"], "owner": "objective",
            "points": [], "shortLabel": "SLA Цель", "revision": ordered["revision"],
        })
        self.assertEqual((metric_saved["owner"], metric_saved["shortLabel"]), ("objective", "SLA Цель"))

        # POST /api/plan/outcome deadline -> monthly_metric with clearDeadline + ownerConfirmed
        out_saved = self.req("/api/plan/outcome", data={
            "id": self.plan["id"], "ownerKey": f"result/{kr2['id']}",
            "mode": "monthly_metric", "clearDeadline": True, "ownerConfirmed": True,
            "reason": "Переведено в метрику", "revision": metric_saved["revision"],
        })
        self.assertTrue(out_saved["changed"])

        # GET /api/plan/okr-board with asOf
        board_oct = self.req(f"/api/plan/okr-board?id={self.plan['id']}&asOf=2026-10-31")
        self.assertEqual([g["id"] for g in board_oct["objectives"]], [self.obj2["id"], self.obj["id"]])


class TestP1McpInterfaces(MCPServerFixture):
    def test_mcp_p1_actions_schemas_and_compact_projections(self) -> None:
        srv = mcp_server.SecondBrainMCPServer(self.root, lang="en")
        self.addCleanup(srv.close)
        call = self._call_helper(srv)

        d = call("record_write", {"action": "create", "type": "direction", "title": "Platform", "request_id": "d-1"})
        p = call("record_write", {"action": "create", "type": "project", "title": "Core", "direction": d["id"], "request_id": "p-1"})
        note = call("record_write", {
            "action": "create", "type": "note", "title": "Metrics", "direction": d["id"],
            "body": "2026-10-31 Throughput was 120 rps.\n2026-11-30 Quality reached 70%.\n",
            "request_id": "n-1",
        })
        line1 = call("vault_search", {"query": "Throughput was 120 rps", "scopes": ["note"]})["items"][0]["start"]
        line2 = call("vault_search", {"query": "Quality reached 70%", "scopes": ["note"]})["items"][0]["start"]
        plan = call("plan_gantt", {"action": "create", "title": "OKR Q4 2026", "period": "2026-Q4", "request_id": "pl-1"})
        obj1 = call("okr_manage", {"action": "create_objective", "title": "Scale", "plan_id": plan["id"], "direction": d["id"], "request_id": "o-1"})
        obj2 = call("okr_manage", {"action": "create_objective", "title": "Quality", "plan_id": plan["id"], "direction": d["id"], "request_id": "o-2"})

        kr_m = call("okr_manage", {
            "action": "create_kr", "title": "Monthly RPS", "objective_id": obj1["id"],
            "kr_kind": "monthly_metric", "weight": "0.5", "context_project_id": p["id"],
            "criteria": [{
                "title": "RPS", "kind": "numeric", "period": "month", "mode": "every",
                "unit": "rps", "operator": ">=", "target": "100", "proportional": True,
                "monthlyTargets": {"2026-10": "110"}, "shortLabel": "RPS",
            }],
            "owner_confirmed": True, "reason": "Approved", "request_id": "kr-m",
        })
        self.assertEqual((kr_m["krKind"], kr_m["weight"]), ("monthly_metric", "0.5"))
        kr_q = call("okr_manage", {
            "action": "create_kr", "title": "Quality Gate", "objective_id": obj1["id"],
            "kr_kind": "quarterly_metric", "unit": "%", "target": "60", "weight": "0.5",
            "reason": "Quarter metric", "request_id": "kr-q",
        })
        src1 = {"path": note["path"], "line": line1, "quote": "2026-10-31 Throughput was 120 rps."}
        obs1 = call("okr_manage", {
            "action": "criterion_measure", "id": kr_m["id"], "criterion_id": kr_m["criteria"][0]["id"],
            "value": "120", "date": "2026-10-31", "source": src1, "display_note": "Peak load",
            "revision": kr_m["revision"],
        })
        self.assertEqual(obs1["criteria"][0]["history"][0]["displayNote"], "Peak load")

        src2 = {"path": note["path"], "line": line2, "quote": "2026-11-30 Quality reached 70%."}
        meas_q = call("okr_manage", {
            "action": "measure", "id": kr_q["id"], "value": "70", "date": "2026-11-30",
            "source": src2, "display_note": "Q4 mid", "revision": kr_q["revision"],
        })
        self.assertEqual(meas_q["measurement"]["displayNote"], "Q4 mid")

        # reorder + set_weights
        reordered = call("okr_manage", {
            "action": "reorder", "plan_id": plan["id"],
            "objective_order": [obj2["id"], obj1["id"]],
        })
        self.assertEqual(reordered["planOrder"]["objectiveOrder"], [obj2["id"], obj1["id"]])
        weighted = call("okr_manage", {
            "action": "set_weights", "scope": "objective", "owner_id": obj1["id"],
            "items": [{"id": kr_m["id"], "weight": "0.6"}, {"id": kr_q["id"], "weight": "0.4"}],
        })
        self.assertTrue(weighted["applied"])

        # okr_read with as_of + compact
        board = call("okr_read", {"action": "board", "plan_id": plan["id"], "as_of": "2026-10-31", "compact": True})
        self.assertEqual([g["id"] for g in board["objectives"]], [obj2["id"], obj1["id"]])
        m_compact = next(r for r in board["objectives"][1]["results"] if r["id"] == kr_m["id"])
        self.assertEqual((m_compact["krKind"], m_compact["weight"]), ("monthly_metric", "0.6"))
        self.assertEqual(m_compact["criteria"][0]["current"]["displayNote"], "Peak load")

        prog = call("okr_read", {"action": "progress", "plan_id": plan["id"], "objective_id": obj1["id"], "as_of": "2026-10-31"})
        self.assertEqual(prog["items"][0]["closedMonths"], {"met": 1, "totalClosed": 1, "totalQuarter": 3})

        # plan_gantt view with as_of, plan_read view & report with compact=True
        gantt_view = call("plan_gantt", {"action": "view", "id": plan["id"], "as_of": "2026-11-30", "compact": True})
        self.assertEqual(gantt_view["period"], "2026-Q4")
        view = call("plan_read", {"action": "view", "id": plan["id"], "compact": True})
        self.assertEqual(view["period"], "2026-Q4")
        rep = call("plan_read", {"action": "report", "id": plan["id"], "date": "2026-11-30", "objective_id": obj1["id"], "compact": True})
        rep_goal = rep["objectives"][0]
        rep_m = next(r for r in rep_goal["results"] if r["id"] == kr_m["id"])
        rep_q = next(r for r in rep_goal["results"] if r["id"] == kr_q["id"])
        self.assertEqual((rep_m["krKind"], rep_m["layoutBand"]), ("monthly_metric", "monthly_metrics"))
        self.assertEqual(rep_m["monthSeries"][0]["criteria"][0]["measurement"]["displayNote"], "Peak load")
        self.assertEqual((rep_q["krKind"], rep_q["layoutBand"]), ("quarterly_metric", "quarterly_metrics"))
        self.assertEqual(rep_q["quarterMetrics"][0]["trend"][0]["displayNote"], "Q4 mid")
