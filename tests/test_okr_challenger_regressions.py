"""Regression tests for Challenger 1 & Challenger 3 findings (R-Tests)."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from typing import Any
import unittest

from second_brain.core import storage
from second_brain.inbox.api import Capture, Inbox
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr import api as okr_api
from second_brain.planning import api as planning_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli_json
    from .vault_test_helpers import call_mcp, http_json_request
else:
    from cli_test_helpers import run_cli_json
    from vault_test_helpers import call_mcp, http_json_request


class OkrChallengerRegressionsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Challenger Vault")
        self.httpd = server(self.root, 0, mode="work")
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)
        self.mcp = SecondBrainMCPServer(self.root)
        self.addCleanup(self.mcp.close)

        self.dir_it = self.cli("create", "direction", "ИТ-проекты")["id"]

    def cli(self, *args: str) -> Any:
        return run_cli_json(self.root, *args)

    def http(self, path: str, payload: Any = None, *, status: int = 200) -> Any:
        return http_json_request(self.httpd, path, payload, expected_status=status)

    def orig_source(self, filename: str, text: str) -> dict[str, Any]:
        cap = Capture(self.root).save_file(filename, text.encode("utf-8"))
        processed = Inbox(self.root).process({
            "path": cap["path"],
            "revision": cap["revision"],
            "person": {"name": "Аудитор", "new": True},
            "facts": [{"kind": "observation", "direction": self.dir_it, "visibility": "shared", "line": 1, "text": text.splitlines()[0]}],
        })
        return {**processed["source"], "line": 1}

    def note_source(self, title: str, body: str) -> dict[str, Any]:
        note = self.cli("create", "note", title, "--body", body, "--direction", self.dir_it)
        line = storage.read_record(self.root / note["path"])["body_start"]
        return {"path": note["path"], "line": line, "quote": body.splitlines()[0]}

    def test_monthly_metric_m1_accepted_on_leaves_m2_m3_unaccepted_and_scoped_redaction(self) -> None:
        plan = self.cli("plan-create", "OKR Q3 2026", "--period", "2026-Q3", "--status", "active", "--request-id", "c1-p")
        g1 = self.cli("okr-objective-create", "Регулярность", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "c1-g1")
        kr = self.cli(
            "okr-create", "Регулярные релизы", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "Месячная метрика",
            "--criteria-json", json.dumps([{"title": "Релизы", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "4"}]),
            "--request-id", "c1-kr",
        )
        cid = kr["criteria"][0]["id"]
        src_m1 = self.orig_source("accept_jul.md", "2026-07-31 Секретное согласие заказчика.\n")
        src_m2 = self.note_source("Факт авг", "2026-08-31 выполнено 1 шт.")

        r = self.cli(
            "okr-criterion-resolve", kr["id"], cid, "--resolution", "accepted_by_stakeholder", "--date", "2026-07-31",
            "--source", src_m1["path"], "--line", "1", "--reason", "Принято заказчиком в июле", "--revision", kr["revision"],
        )
        self.cli("okr-criterion-measure", kr["id"], cid, "--value", "1", "--date", "2026-08-31", "--source", src_m2["path"], "--line", str(src_m2["line"]), "--revision", r["revision"])

        rep = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-09-30")
        series = rep["objectives"][0]["results"][0]["monthSeries"]
        self.assertEqual([m["month"] for m in series], ["2026-07", "2026-08", "2026-09"])
        self.assertEqual(series[0]["criteria"][0]["acceptedOn"], "2026-07-31")
        self.assertIsNone(series[1]["criteria"][0].get("acceptedOn"))
        self.assertIsNone(series[2]["criteria"][0].get("acceptedOn"))

        md = "\n".join(planning_api.delivery_lines(rep, False))
        self.assertIn("Принято", md)
        self.assertIn("Релизы · 1 шт · ≥ 4 шт", md)
        self.assertIn("Нет замера", md)

        saved = self.http("/api/plan/report/save", {"id": plan["id"], "asOf": "2026-09-30", "revision": rep["revision"]})
        snap_path = self.root / saved["snapshots"][0]["path"]
        raw = snap_path.read_text(encoding="utf-8")
        (self.root / src_m1["path"]).unlink()

        safe = planning_api.redact_gantt_report(self.root, snap_path, raw)
        self.assertEqual(len(safe.splitlines()), len(raw.splitlines()))
        self.assertNotIn("Принято заказчиком в июле", safe)
        self.assertIn("Релизы · 1 шт · ≥ 4 шт", safe)
        self.assertIn("Нет замера", safe)

    def test_unweighted_criterion_bound_to_objective_matches_board_and_report(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 Bind", "--period", "2026-Q4", "--status", "active", "--request-id", "c2-p")
        g1 = self.cli("okr-objective-create", "Цель с привязкой", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "c2-g1")
        kr = self.cli(
            "okr-create", "Метрика без веса", "--objective-id", g1["id"], "--kr-kind", "monthly_metric", "--reason", "Без веса критерия",
            "--criteria-json", json.dumps([{"title": "Сборки", "kind": "numeric", "period": "month", "mode": "every", "unit": "шт", "operator": ">=", "target": "2"}]),
            "--request-id", "c2-kr",
        )
        cid = kr["criteria"][0]["id"]
        src = self.note_source("Факт окт", "2026-10-31 пройдено 3 шт.")
        self.cli("okr-criterion-measure", kr["id"], cid, "--value", "3", "--date", "2026-10-31", "--source", src["path"], "--line", str(src["line"]), "--revision", kr["revision"])
        ms = self.cli("task-create", "Веха", "--kind", "milestone", "--direction", self.dir_it)
        self.cli("plan-add", plan["id"], ms["id"])
        self.cli("gantt-metric", plan["id"], kr["id"], cid, "--owner", "objective", "--point", f"{ms['id']}=target", "--revision", self.cli("plan-summary", plan["id"])["revision"])

        rep = planning_api.GanttReport(self.root).view(plan["id"], "2026-11-30")
        board = okr_api.KeyResults(self.root).board(plan["id"], as_of="2026-11-30")
        rep_kr = rep["objectives"][0]["results"][0]
        board_kr = board["objectives"][0]["results"][0]
        self.assertEqual(rep_kr["closedMonths"], {"met": 1, "totalClosed": 2, "totalQuarter": 3})
        self.assertEqual([(m["month"], m["state"]) for m in rep_kr["monthSeries"]], [("2026-10", "met"), ("2026-11", "missing"), ("2026-12", "future")])
        self.assertEqual(rep_kr["readiness"], board_kr["progress"]["value"])

    def test_redact_gantt_report_preserves_lines_on_unlinked_proposed_deadline(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 Proposal", "--period", "2026-Q4", "--status", "active", "--request-id", "c3-p")
        g1 = self.cli("okr-objective-create", "Цель А", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "c3-g1")
        g2 = self.cli("okr-objective-create", "Цель Б", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "c3-g2")
        kr1 = self.cli("okr-create", "Этап с предложением", "--objective-id", g1["id"], "--kr-kind", "deadline", "--reason", "План", "--request-id", "c3-kr1")
        self.cli("okr-create", "Соседний КР", "--objective-id", g2["id"], "--kr-kind", "deadline", "--reason", "План Б", "--request-id", "c3-kr2")

        src_prop = self.orig_source("proposal.md", "2026-11-10 Конфиденциальная причина переноса на декабрь.\n")
        rev = self.cli("gantt-outcomes", plan["id"])["revision"]
        planning_api.set_outcome(
            self.root, plan["id"], f"result/{kr1['id']}", mode="deadline", proposed_month="2026-12",
            actor="ai", reason="Секретная причина предложения", sources=[src_prop], revision=rev,
        )
        rep = self.http(f"/api/plan/report?id={plan['id']}&asOf=2026-11-30")
        saved = self.http("/api/plan/report/save", {"id": plan["id"], "asOf": "2026-11-30", "revision": rep["revision"]})
        snap_path = self.root / saved["snapshots"][0]["path"]
        raw = snap_path.read_text(encoding="utf-8")
        (self.root / src_prop["path"]).unlink()

        safe = planning_api.redact_gantt_report(self.root, snap_path, raw)
        self.assertEqual(len(safe.splitlines()), len(raw.splitlines()))
        self.assertNotIn("Секретная причина предложения", safe)
        self.assertIn("Цель Б", safe)
        self.assertIn("Соседний КР", safe)

    def test_summarize_primary_redacts_display_note_and_create_kr_keeps_short_label(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 Short", "--period", "2026-Q4", "--status", "active", "--request-id", "c4-p")
        g1 = self.cli("okr-objective-create", "Цель", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "c4-g1")
        created = okr_api.create_kr(
            self.root,
            title="Конверсия воронки",
            objective_id=g1["id"],
            kr_kind="quarterly_metric",
            reason="Старт",
            criteria=[{"title": "Конверсия", "shortLabel": "CR", "kind": "numeric", "period": "quarter", "primary": True, "unit": "%", "operator": ">=", "target": "20"}],
            request_id="c4-create-idemp",
        )
        retried = okr_api.create_kr(
            self.root,
            title="Конверсия воронки",
            objective_id=g1["id"],
            kr_kind="quarterly_metric",
            reason="Старт",
            criteria=[{"title": "Конверсия", "shortLabel": "CR", "kind": "numeric", "period": "quarter", "primary": True, "unit": "%", "operator": ">=", "target": "20"}],
            request_id="c4-create-idemp",
        )
        self.assertEqual(created["id"], retried["id"])
        self.assertEqual(created["criteria"][0]["shortLabel"], "CR")
        self.assertEqual(retried["criteria"][0]["shortLabel"], "CR")

        svc = okr_api.KeyResults(self.root)
        shown = svc.show(created["id"])
        self.assertEqual(shown["criteria"][0]["shortLabel"], "CR")
        board = svc.board(plan["id"])
        self.assertEqual(board["objectives"][0]["results"][0]["criteria"][0]["shortLabel"], "CR")

        src = self.orig_source("secret_obs.md", "2026-10-31 Конверсия 25%.\n")
        self.cli(
            "okr-criterion-measure", created["id"], created["criteria"][0]["id"],
            "--value", "25", "--date", "2026-10-31", "--source", src["path"], "--line", "1",
            "--display-note", "Приватная заметка", "--revision", created["revision"],
        )
        (self.root / src["path"]).unlink()
        card_path = self.root / created["path"]
        rec, _ = okr_api.parse_key_result(card_path, card_path.read_bytes())
        for detailed in (False, True):
            summary = svc.summarize(card_path, rec, detailed=detailed)
            crit_m = summary["criteria"][0].get("measurement")
            self.assertTrue(summary["measurement"] is None or summary["measurement"].get("displayNote") is None)
            self.assertTrue(crit_m is None or crit_m.get("displayNote") is None)
            self.assertNotIn("Приватная заметка", json.dumps(summary, ensure_ascii=False))

    def test_http_nan_weights_400_and_observe_display_note_conflict_409(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 HTTP", "--period", "2026-Q4", "--status", "active", "--request-id", "c6-p")
        g1 = self.cli("okr-objective-create", "HTTP Цель", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "c6-g1")
        kr = self.cli(
            "okr-create", "HTTP КР", "--objective-id", g1["id"], "--kr-kind", "quarterly_metric", "--reason", "HTTP",
            "--criteria-json", json.dumps([{"title": "Метрика", "kind": "numeric", "period": "quarter", "unit": "%", "operator": ">=", "target": "50"}]),
            "--request-id", "c6-kr",
        )
        self.http(
            "/api/plan/okr/weights",
            {"id": g1["id"], "scope": "objective", "weights": [{"id": kr["id"], "weight": float("nan")}], "revision": self.cli("plan-summary", plan["id"])["revision"]},
            status=400,
        )

        src = self.note_source("Замер HTTP", "2026-11-10 достигнуто 55%.")
        cid = kr["criteria"][0]["id"]
        obs = self.http("/api/plan/okr/observe", {
            "id": kr["id"], "criterionId": cid, "value": 55, "date": "2026-11-10",
            "source": {"path": src["path"], "line": src["line"]}, "displayNote": "Заметка А", "revision": kr["revision"],
        })
        self.http("/api/plan/okr/observe", {
            "id": kr["id"], "criterionId": cid, "value": 55, "date": "2026-11-10",
            "source": {"path": src["path"], "line": src["line"]}, "displayNote": "Заметка Б", "revision": kr["revision"],
        }, status=409)

    def test_okr_create_without_v2_flags_journals_ops_undo_and_mcp_plan_read_as_of(self) -> None:
        plan = self.cli("plan-create", "OKR Q4 Ops", "--period", "2026-Q4", "--status", "active", "--request-id", "c7-p")
        g1 = self.cli("okr-objective-create", "Операции", "--plan", plan["id"], "--direction", self.dir_it, "--request-id", "c7-g1")
        cli_kr = self.cli("okr-create", "Простой CLI КР", "--objective-id", g1["id"], "--request-id", "c7-cli-kr")
        mcp_kr = call_mcp(self.mcp, "okr_manage", {
            "action": "create_kr", "objective_id": g1["id"], "title": "Простой MCP КР", "request_id": "c7-mcp-kr",
        })
        self.assertEqual(cli_kr["krKind"], "deadline")
        self.assertEqual(mcp_kr["krKind"], "deadline")

        ops = self.cli("ops", "list", "--limit", "10")["items"]
        create_ops = [op for op in ops if op["command"] == "okr.create"]
        self.assertGreaterEqual(len(create_ops), 2)
        for idx, op in enumerate(create_ops[:2]):
            prev = self.cli("ops", "undo", op["opId"])
            undone = self.cli("ops", "undo", op["opId"], "--apply", prev["previewRevision"], "--request-id", f"c7-undo-{idx}")
            self.assertEqual(undone["status"], "COMMITTED")

        self.assertEqual(okr_api.KeyResults(self.root).board(plan["id"])["objectives"][0]["results"], [])

        view_res = call_mcp(self.mcp, "plan_read", {"action": "view", "plan_id": plan["id"], "as_of": "2026-11-15"})
        rep_res = call_mcp(self.mcp, "plan_read", {"action": "report", "plan_id": plan["id"], "as_of": "2026-11-15"})
        self.assertEqual((view_res["id"], rep_res["asOf"]), (plan["id"], "2026-11-15"))
        self.assertEqual(vault_api.check_vault(self.root, links=True)["issues"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
