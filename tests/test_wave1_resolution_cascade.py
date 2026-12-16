from __future__ import annotations

from decimal import Decimal
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain import mcp_server
from second_brain.interfaces.web import webserver
from second_brain.core import storage
from second_brain.vault import api as lifecycle
from second_brain.vault import api as vault_check
from second_brain.planning import api as offplan_gantt
from second_brain.planning import api as plan_tree_core
from second_brain.planning import api as planning
from second_brain.projects import api as cascade_close
from second_brain.projects import api as direction_overview
from second_brain.okr import okr, okr_links, okr_progress


class Wave1ResolutionAndCascadeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name))
        self.dir_it = storage.read_record(storage.create(self.root, "direction", "ИТ-проекты"))["id"]
        self.dir_personal = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        self.dir_perfume = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        self.mcp = mcp_server.SecondBrainMCPServer(self.root)

    def _source(self, path: Path, quote: str) -> dict:
        lines = path.read_text(encoding="utf-8").splitlines()
        line = next(i + 1 for i, text in enumerate(lines) if quote in text)
        return {"path": path.relative_to(self.root).as_posix(), "line": line, "quote": quote}

    def _mcp(self, name: str, args: dict) -> dict:
        resp = self.mcp.call_tool(name, args)
        self.assertFalse(resp.get("isError"), f"MCP tool {name} failed: {resp}")
        return resp["structuredContent"]

    def _http(self, server, method: str, path: str, payload: dict | None = None, headers: dict[str, str] | None = None):
        conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req_headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}",
                       "X-Brain-Vault": server.vault_binding} if payload is not None else {}
        if headers:
            req_headers.update(headers)
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        conn.close()
        return resp.status, json.loads(raw)

    def test_criteria_acceptance_cancellation_and_weight_renormalization(self):
        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        plan = plan_svc.create_plan("OKR Q4 2026")
        goal = kr_svc.create_objective("Устойчивость баз данных", plan_id=plan["id"], direction=self.dir_it)
        kr = kr_svc.create("Внедрить PostgreSQL в Salt", objective_id=goal["id"])

        note = storage.create(
            self.root,
            "note",
            "Решения по PostgreSQL",
            "2026-11-20 — проверено 2 стенда из целевых 4.\n"
            "2026-11-21 — по второму критерию выполнено 1 скрипт из 4.\n"
            "2026-11-25 — заказчик подтвердил: 2 стендов достаточно, ударили по рукам, принято.\n"
            "2026-11-26 — миграция старого скрипта отменена по решению владельца.\n"
            "2026-11-27 — документация передана: да.\n",
            direction=self.dir_it,
        )

        # Add 3 weighted criteria: 0.4 + 0.2 + 0.4 = 1.0
        card = kr_svc.add_criterion(
            kr["id"], title="Испытано стендов", kind="numeric", unit="стенда", operator=">=", target="4",
            weight="0.4", revision=kr["revision"], request_id="c1",
        )
        c1_id = card["criteria"][0]["id"]
        card = kr_svc.add_criterion(
            kr["id"], title="Миграция старого скрипта", kind="numeric", unit="скрипт", operator=">=", target="4",
            weight="0.2", revision=card["revision"], request_id="c2",
        )
        c2_id = card["criteria"][1]["id"]
        card = kr_svc.add_criterion(
            kr["id"], title="Документация передана", kind="boolean",
            weight="0.4", revision=card["revision"], request_id="c3",
        )
        c3_id = card["criteria"][2]["id"]

        # Record honest factual measurements: c1 = 2/4 (50%, met=False), c2 = 1/4 (25%, met=False), c3 = True (100%)
        card = kr_svc.observe_criterion(
            kr["id"], c1_id, value="2", date="2026-11-20",
            source=self._source(note, "2026-11-20 — проверено 2 стенда"), revision=card["revision"],
        )
        card = kr_svc.observe_criterion(
            kr["id"], c2_id, value="1", date="2026-11-21",
            source=self._source(note, "2026-11-21 — по второму критерию выполнено 1 скрипт"), revision=card["revision"],
        )
        card = kr_svc.observe_criterion(
            kr["id"], c3_id, value=True, date="2026-11-27",
            source=self._source(note, "2026-11-27 — документация передана: да."), revision=card["revision"],
        )
        self.assertIs(card["criteriaMet"], False)
        c1 = next(c for c in card["criteria"] if c["id"] == c1_id)
        self.assertEqual(c1["factualProgress"], "50")
        self.assertIs(c1["met"], False)

        # accepted_by_stakeholder without source must fail
        with self.assertRaises(ValueError):
            kr_svc.resolve_criterion(
                kr["id"], c1_id, resolution="accepted_by_stakeholder", date="2026-11-25",
                reason="Ударили по рукам", revision=card["revision"],
            )

        # Accept c1 with stakeholder decision source -> met=True, effectiveProgress=100, factual 2 & 50% preserved!
        card = self._mcp("okr_manage", {
            "action": "criterion_resolve",
            "id": kr["id"],
            "criterion_id": c1_id,
            "resolution": "accepted_by_stakeholder",
            "date": "2026-11-25",
            "reason": "Заказчик подтвердил достаточность 2 из 4 стендов",
            "source": self._source(note, "2026-11-25 — заказчик подтвердил: 2 стендов достаточно, ударили по рукам"),
            "revision": card["revision"],
        })
        c1 = next(c for c in card["criteria"] if c["id"] == c1_id)
        self.assertIs(c1["met"], True)
        self.assertEqual(c1["effectiveProgress"], "100")
        self.assertEqual(c1["measurement"]["value"], "2")
        self.assertEqual(c1["factualProgress"], "50")
        self.assertEqual(c1["resolution"]["status"], "accepted_by_stakeholder")
        self.assertEqual(c1["resolution"]["actor"], "ai")
        self.assertFalse(c1["resolution"]["ownerConfirmed"])
        # Still False overall while c2 is active and unmet
        self.assertIs(card["criteriaMet"], False)

        # Cancel c2 -> excluded from calculation, preserves factual 1 & 25%, sibling weights 0.4/0.4 -> 0.5/0.5!
        card = self._mcp("okr_manage", {
            "action": "criterion_resolve",
            "id": kr["id"],
            "criterion_id": c2_id,
            "resolution": "cancelled",
            "date": "2026-11-26",
            "reason": "Скрипт выведен из контура",
            "source": self._source(note, "2026-11-26 — миграция старого скрипта отменена"),
            "revision": card["revision"],
        })
        by_id = {c["id"]: c for c in card["criteria"]}
        self.assertTrue(by_id[c2_id]["excludedFromCalculation"])
        self.assertEqual(by_id[c2_id]["effectiveWeight"], "0")
        self.assertEqual(by_id[c2_id]["measurement"]["value"], "1")
        self.assertEqual(by_id[c2_id]["factualProgress"], "25")
        self.assertEqual(by_id[c1_id]["effectiveWeight"], "0.5")
        self.assertEqual(by_id[c3_id]["effectiveWeight"], "0.5")
        self.assertEqual(Decimal(by_id[c1_id]["effectiveWeight"]) + Decimal(by_id[c3_id]["effectiveWeight"]), Decimal(1))
        self.assertIs(card["criteriaMet"], True)
        self.assertEqual(card["criteriaSummary"]["activeCount"], 2)
        self.assertEqual(card["criteriaSummary"]["cancelledCount"], 1)
        self.assertEqual(card["criteriaSummary"]["acceptedCount"], 1)
        self.assertEqual(vault_check.check_vault(self.root)["issues"]["total"], 0)

    def test_duplicate_project_id_cannot_select_an_arbitrary_cascade_target(self):
        project = storage.create(self.root, "project", "Alpha", direction=self.dir_it)
        original = project.read_bytes()
        identifier = storage.read_record(project)["id"]
        copy = self.root / "Notes" / "Second.md"
        copy.write_bytes(original)
        args = dict(target_kind="project", target_id=identifier, reason="Review", resolution="cancelled")
        for preview in (True, False):
            with self.assertRaisesRegex(storage.ConflictError, "Один ID"):
                cascade_close.close_with_cascade(self.root, **args, dry_run=preview)
        self.assertEqual(project.read_bytes(), original)
        self.assertEqual(copy.read_bytes(), original)
        project.unlink()
        updated = cascade_close.close_with_cascade(self.root, **args)
        self.assertEqual(updated["projectsUpdated"][0]["path"], "Notes/Second.md")

    def test_explicit_null_is_not_a_revision_for_membership_or_closing(self):
        planning_service = planning.Planning(self.root)
        task = planning_service.create_task("Проверить сборку", direction=self.dir_it)
        plan = planning_service.create_plan("Поставка")
        for change in (
            dict(action="add_to_plan", plan_id=plan["id"], task_id=task["id"]),
            dict(action="close_with_cascade", id=task["id"], resolution="cancelled", reason="Снято"),
            dict(action="set_resolution", id=task["id"], resolution="cancelled", reason="Снято"),
        ):
            error = self.mcp.call_tool("task_manage", dict(change, revision=None))
            self.assertTrue(error["isError"])
            self.assertIn("revision", str(error))
        server, _ = webserver.start_background(self.root, port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for action, target in (("close-cascade", "targetKind"), ("resolution", "kind")):
            status, _ = self._http(server, "POST", "/api/plan/" + action, {
                target: "task", "id": task["id"], "resolution": "cancelled", "reason": "Снято", "revision": None,
            })
            self.assertEqual(status, 400)
        self.assertEqual(planning_service.task(task["id"])["revision"], task["revision"])
        self.assertEqual(planning_service.view(plan["id"])["revision"], plan["revision"])

    def test_cancellation_reweights_other_cards_and_manual_changes_do_not_reuse_evidence(self):
        plans = planning.Planning(self.root)
        results = okr.KeyResults(self.root)
        progress = okr_progress.Progress(self.root)
        plan = plans.create_plan("Season")["id"]
        goal = results.create_objective("Launch", plan_id=plan, direction=self.dir_it)
        first, second = [plans.create_task(title, direction=self.dir_it) for title in ("Trial", "Report")]
        results_by_task = {}
        for task in (first, second):
            kr = results.create(task["title"], objective_id=goal["id"], task_ids=[task["id"]])
            results_by_task[task["id"]] = kr["id"]
            change = progress.set_weight(kr["id"], task_id=task["id"], weight=1, revision=kr["revision"])
            progress.set_weight(kr["id"], weight="0.5", revision=change["revision"])
            progress.set_readiness(task["id"], kind="fact", value=40, date="2020-03-01", reason="Review",
                                   actor="manual", revision=task["revision"])
        note = storage.create(self.root, "note", "Review", "Trial cancelled")
        cascade_close.resolve_item(
            self.root, kind="task", item_id=first["id"], resolution="cancelled", date="2020-03-02",
            reason="Cancelled", actor="ai", owner_confirmed=False, source=self._source(note, "Trial cancelled"),
        )
        board = results.board(plan)
        parent = board["objectives"][0]
        for row in parent["results"]:
            card = results.show(row["id"])
            okr_progress.enrich_card(self.root, card)
            self.assertEqual(card["progress"], row["progress"])
            self.assertEqual(card["effectiveWeight"], parent["progress"]["effectiveWeights"][row["id"]])
            self.assertEqual(card.get("exclusion"), row.get("exclusion"))
            if row["id"] == results_by_task[first["id"]]:
                self.assertEqual(card["tasks"][0]["resolution"]["source"]["quote"], "Trial cancelled")
                self.assertTrue(card["tasks"][0]["excludedFromCalculation"])
                self.assertEqual(card["effectiveWeight"], "0")
            else:
                self.assertEqual(card["effectiveWeight"], "1")
        path = self.root / first["path"]
        before = path.read_text()
        path.write_text(before.replace('resolution: "cancelled"', 'resolution: "accepted_by_stakeholder"'))
        updated = next(t for t in results.board(plan)["items"] if t["id"] == first["id"])
        self.assertEqual(updated["resolution"]["status"], "accepted_by_stakeholder")
        self.assertFalse(updated["resolution"]["ownerConfirmed"])
        for field in ("source", "date", "reason", "actor"):
            self.assertIsNone(updated["resolution"][field])
        path.write_text(before.replace('resolution: "cancelled"\n', ''))
        restored = next(t for t in results.board(plan)["items"] if t["id"] == first["id"])
        self.assertNotIn("resolution", restored)
        self.assertNotIn("excludedFromCalculation", restored)
        self.assertEqual(restored["readiness"]["value"], "40")

    def test_closed_plans_cannot_cancel_active_work_through_a_frozen_key_result(self):
        plans = planning.Planning(self.root)
        cycles = planning.Cycles(self.root)
        results = okr.KeyResults(self.root)
        for area in (self.dir_it, self.dir_personal, self.dir_perfume):
            with self.subTest(area=area):
                task = plans.create_task("Trial", direction=area)
                previous = plans.create_plan("Previous")["id"]
                current = plans.create_plan("Current")["id"]
                plans.add_task(current, task["id"])
                goal = results.create_objective("Launch", plan_id=previous, direction=area)
                kr = results.create("Confirm", objective_id=goal["id"], task_ids=[task["id"]])
                kr = results.add_criterion(kr["id"], title="Accept", kind="boolean",
                                           revision=kr["revision"], request_id="trial")
                cycles.close(previous, cycles.preview(previous)["revision"])
                before = plans.view(current)
                for preview in (True, False):
                    with self.assertRaisesRegex(storage.ConflictError, "План закрыт"):
                        cascade_close.close_with_cascade(
                            self.root, target_kind="key_result", target_id=kr["id"], dry_run=preview,
                            resolution="cancelled", reason="Rejected", revision=kr["revision"],
                        )
                self.assertEqual(results.show(kr["id"])["revision"], kr["revision"])
                self.assertEqual(plans.view(current), before)

    def test_task_acceptance_cancellation_weight_renormalization_and_cascade_close(self):
        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        prog_svc = okr_progress.Progress(self.root)

        # IT project + OKR Q4 + 3 weighted tasks (0.2, 0.4, 0.4) + 1 subtask
        proj_path = storage.create(
            self.root, "project", "ЕКЦ", direction=self.dir_it,
            status="В работе", next_step="Довести 2 стенда до приёмки", due="2026-12-20",
        )
        proj = storage.read_record(proj_path)
        plan = plan_svc.create_plan("OKR Q4 2026")
        goal = kr_svc.create_objective("Запуск ЕКЦ", plan_id=plan["id"], direction=self.dir_it)
        t1 = plan_svc.create_task("Дополнительный стенд 3", direction=self.dir_it, project=proj["id"])
        t2 = plan_svc.create_task("Прогоны на 2 стендах", direction=self.dir_it, project=proj["id"])
        t3 = plan_svc.create_task("Итоговый отчёт ЕКЦ", direction=self.dir_it, project=proj["id"])
        t2_sub = plan_svc.create_task("Сборка логов стенда 2", direction=self.dir_it, project=proj["id"])
        kr = kr_svc.create("Сдача ЕКЦ заказчику", objective_id=goal["id"], task_ids=[t1["id"], t2["id"], t3["id"]])
        okr_links.set_connection(kr_svc, kr["id"], proj["id"], kind="project", present=True, revision=kr_svc.show(kr["id"])["revision"])
        plan_svc.add_task(plan["id"], t2_sub["id"])
        plan_view = plan_svc.view(plan["id"])
        plan_tree_core.set_parent(plan_svc, plan["id"], t2_sub["id"], t2["id"], plan_view["revision"])

        # Assign weights 0.2, 0.4, 0.4 on KR tasks + 1.0 on KR->Goal
        kr_rev = kr_svc.show(kr["id"])["revision"]
        kr_rev = prog_svc.set_weight(kr["id"], weight="1", revision=kr_rev)["revision"]
        kr_rev = prog_svc.set_weight(kr["id"], task_id=t1["id"], weight="0.2", revision=kr_rev)["revision"]
        kr_rev = prog_svc.set_weight(kr["id"], task_id=t2["id"], weight="0.4", revision=kr_rev)["revision"]
        kr_rev = prog_svc.set_weight(kr["id"], task_id=t3["id"], weight="0.4", revision=kr_rev)["revision"]

        note = storage.create(
            self.root,
            "note",
            "Протокол приёмки ЕКЦ",
            "2026-11-20 — по стенду 3 сделано 40% подготовительных работ.\n"
            "2026-11-22 — пройдено 2 из 4 стендов, готовность 50%.\n"
            "2026-11-23 — отчёт ЕКЦ готов на 100%.\n"
            "2026-11-25 — стенд 3 отменён, не нужен заказчику.\n"
            "2026-11-28 — заказчик принял результаты по 2 стендам, ударили по рукам, проект ЕКЦ выполнен.\n",
            direction=self.dir_it,
        )

        # Record honest factual readiness for all 3 tasks
        prog_svc.set_readiness(
            t1["id"], value="40", date="2026-11-20", kind="fact", actor="ai",
            revision=plan_svc.task(t1["id"])["revision"],
            source=self._source(note, "2026-11-20 — по стенду 3 сделано 40%"),
        )
        prog_svc.set_readiness(
            t2["id"], value="50", date="2026-11-22", kind="fact", actor="ai", count=[2, 4],
            revision=plan_svc.task(t2["id"])["revision"],
            source=self._source(note, "2026-11-22 — пройдено 2 из 4 стендов"),
        )
        prog_svc.set_readiness(
            t3["id"], value="100", date="2026-11-23", kind="fact", actor="ai",
            revision=plan_svc.task(t3["id"])["revision"],
            source=self._source(note, "2026-11-23 — отчёт ЕКЦ готов на 100%"),
        )

        # Before cancellation: 0.2*40 + 0.4*50 + 0.4*100 = 8 + 20 + 40 = 68%
        board_0 = kr_svc.board(plan["id"])
        self.assertEqual(board_0["objectives"][0]["results"][0]["progress"]["value"], "68")

        # Cancel t1 via MCP task_manage(action="set_resolution")
        self._mcp("task_manage", {
            "action": "set_resolution",
            "kind": "task",
            "id": t1["id"],
            "resolution": "cancelled",
            "date": "2026-11-25",
            "reason": "Стенд 3 не требуется заказчику",
            "source": self._source(note, "2026-11-25 — стенд 3 отменён"),
        })

        # Verify: t1 preserves factual readiness 40%, excluded from denominator,
        # t2 & t3 weights re-normalize 0.4/0.4 -> 0.5/0.5 (sum = 1), KR = (0.4*50 + 0.4*100)/0.8 = 75%!
        board_1 = kr_svc.board(plan["id"])
        kr_prog_1 = board_1["objectives"][0]["results"][0]["progress"]
        self.assertEqual(kr_prog_1["value"], "75")
        self.assertEqual(kr_prog_1["effectiveWeights"][t1["id"]], "0")
        self.assertEqual(kr_prog_1["effectiveWeights"][t2["id"]], "0.5")
        self.assertEqual(kr_prog_1["effectiveWeights"][t3["id"]], "0.5")
        t1_row = next(r for r in board_1["items"] if r["id"] == t1["id"])
        self.assertEqual(t1_row["readiness"]["value"], "40")
        self.assertEqual(t1_row["resolution"]["status"], "cancelled")
        self.assertEqual(t1_row["resolution"]["factualReadiness"], "40")
        self.assertTrue(t1_row["excludedFromCalculation"])

        # Standalone KR card enrich_card matches board identically!
        kr_card_1 = kr_svc.show(kr["id"])
        okr_progress.enrich_card(self.root, kr_card_1)
        self.assertEqual(kr_card_1["progress"]["value"], "75")
        self.assertEqual(kr_card_1["progress"]["effectiveWeights"][t2["id"]], "0.5")

        # Add criterion to KR so cascade also resolves it
        kr_card_c = kr_svc.add_criterion(
            kr["id"], title="4 стенда ЕКЦ", kind="numeric", unit="стенда", operator=">=", target="4",
            revision=kr_svc.show(kr["id"])["revision"], request_id="ekc-c1",
        )
        self.assertIsNone(kr_card_c["criteriaMet"])

        # Dry-run cascade close of KR with accepted_by_stakeholder!
        accept_src = self._source(note, "2026-11-28 — заказчик принял результаты по 2 стендам, ударили по рукам")
        preview = self._mcp("okr_manage", {
            "action": "close_with_cascade",
            "target_kind": "key_result",
            "id": kr["id"],
            "resolution": "accepted_by_stakeholder",
            "date": "2026-11-28",
            "reason": "Заказчик подтвердил достаточность 2 стендов",
            "source": accept_src,
            "dry_run": True,
        })
        self.assertTrue(preview["dryRun"])
        self.assertEqual(len(preview["projects"]), 1)
        self.assertTrue(preview["projects"][0]["willClose"])
        self.assertTrue(preview["projects"][0]["willClearNextStep"])
        preview_task_ids = {t["id"] for t in preview["tasks"]}
        # t2, t3, and descendant subtask t2_sub are open; t1 is already cancelled!
        self.assertEqual(preview_task_ids, {t2["id"], t3["id"], t2_sub["id"]})
        self.assertEqual({t["id"] for t in preview["tasksAlreadyClosed"]}, {t1["id"]})
        self.assertEqual(len(preview["criteria"]), 1)

        # Apply cascade close atomically!
        applied = self._mcp("okr_manage", {
            "action": "close_with_cascade",
            "target_kind": "key_result",
            "id": kr["id"],
            "resolution": "accepted_by_stakeholder",
            "date": "2026-11-28",
            "reason": "Заказчик подтвердил достаточность 2 стендов",
            "source": accept_src,
            "dry_run": False,
        })
        self.assertFalse(applied["dryRun"])
        self.assertEqual(applied["projectsUpdated"][0]["status"], "done")
        self.assertTrue(applied["projectsUpdated"][0]["clearedNextStep"])

        # Project card updated: status=done, resolution=accepted_by_stakeholder, next_step cleared!
        proj_after = storage.read_record(proj_path)
        self.assertEqual(proj_after["status"], "done")
        self.assertEqual(proj_after["resolution"], "accepted_by_stakeholder")
        self.assertIsNone(proj_after.get("next_step"))
        self.assertTrue(direction_overview.is_closed_project_status(proj_after["status"]))

        # Board progress now 100% (t2 accepted -> 100% while preserving factual 50% [2,4]!, t3 -> 100%, t1 -> cancelled 0 weight)
        board_2 = kr_svc.board(plan["id"])
        self.assertEqual(board_2["objectives"][0]["results"][0]["progress"]["value"], "100")
        self.assertIs(board_2["objectives"][0]["results"][0]["criteriaMet"], True)
        t2_row = next(r for r in board_2["items"] if r["id"] == t2["id"])
        self.assertEqual(t2_row["completed"], "2026-11-28")
        self.assertEqual(t2_row["readiness"]["value"], "50")
        self.assertEqual(t2_row["readiness"]["count"], [2, 4])
        self.assertEqual(t2_row["resolution"]["status"], "accepted_by_stakeholder")
        t2_sub_row = next(r for r in board_2["items"] if r["id"] == t2_sub["id"])
        self.assertEqual(t2_sub_row["completed"], "2026-11-28")

        # HTTP cascade cancel on Perfumery & Personal off-plan projects!
        perf_path = storage.create(
            self.root, "project", "Зимняя коллекция амбры",
            direction=self.dir_perfume, status="В работе", next_step="Заказать пробники", due="2026-12-15",
        )
        perf_proj = storage.read_record(perf_path)
        t_perf = plan_svc.create_task("Сделать мацерацию", direction=self.dir_perfume, project=perf_proj["id"])

        pers_path = storage.create(
            self.root, "project", "Ремонт балкона",
            direction=self.dir_personal, status="В работе", next_step="Вызвать замерщика",
        )
        pers_proj = storage.read_record(pers_path)
        t_pers_1 = plan_svc.create_task("Выбрать плитку", direction=self.dir_personal, project=pers_proj["id"])
        t_pers_2 = plan_svc.create_task("Утеплить стены", direction=self.dir_personal, project=pers_proj["id"])

        server, _thread = webserver.start_background(self.root, port=0)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        # Safety guard: closing only t_pers_1 must warn & NOT close pers_proj while t_pers_2 is still open!
        st, prev_pers = self._http(server, "POST", "/api/plan/close-cascade", {
            "targetKind": "task", "id": t_pers_1["id"], "resolution": "measured",
            "date": "2026-11-28", "reason": "Плитка выбрана", "dryRun": True,
        })
        self.assertEqual(st, 200)
        self.assertFalse(prev_pers["projects"][0]["willClose"])
        self.assertTrue(prev_pers["warnings"])

        # Cancel Perfumery project via HTTP -> disappears from active OffplanGantt!
        st, res_perf = self._http(server, "POST", "/api/plan/close-cascade", {
            "targetKind": "project", "id": perf_proj["id"], "resolution": "cancelled",
            "date": "2026-11-28", "reason": "Перенесли на следующий год", "dryRun": False,
        })
        self.assertEqual(st, 200)
        self.assertEqual(res_perf["projectsUpdated"][0]["status"], "cancelled")
        self.assertEqual(res_perf["tasksUpdated"][0]["id"], t_perf["id"])
        self.assertEqual(res_perf["tasksUpdated"][0]["resolution"], "cancelled")
        off_now = offplan_gantt.OffplanGantt(self.root).view()
        self.assertNotIn(perf_proj["id"], {p["id"] for p in off_now["projects"]})

        # Rename the cited decision note -> resolution.source.path rewrites cleanly & vault_check stays 0!
        note_rec = storage.read_record(note)
        lifecycle.rename_record(self.root, note_rec["id"], note_rec["revision"], "Протокол приёмки ЕКЦ финал")
        report = vault_check.check_vault(self.root)
        self.assertEqual(report["issues"]["total"], 0, f"Unexpected vault_check issues: {report['issues']}")

    def test_http_plan_resolution_contract_and_errors(self):
        plan_svc = planning.Planning(self.root)
        proj_path = storage.create(
            self.root, "project", "Запуск нового стенда",
            direction=self.dir_it, status="В работе", next_step="Подготовить конфиг",
        )
        proj = storage.read_record(proj_path)
        task = plan_svc.create_task("Проверить квоты кластера", direction=self.dir_it, project=proj["id"])
        note_path = storage.create(
            self.root, "note", "Решение по стенду",
            "2026-11-20 — по квотам сделано 40% проверок.\n"
            "2026-11-28 — заказчик принял результаты проверки квот.\n",
            direction=self.dir_it,
        )
        okr_progress.Progress(self.root).set_readiness(
            task["id"],
            value="40",
            date="2026-11-20",
            kind="fact",
            actor="ai",
            revision=task["revision"],
            source=self._source(note_path, "2026-11-20 — по квотам сделано 40%"),
        )
        task_after = plan_svc.task(task["id"])
        source = self._source(note_path, "заказчик принял результаты проверки квот")

        server, _thread = webserver.start_background(self.root, port=0)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        # Validation errors (400)
        st, err = self._http(server, "POST", "/api/plan/resolution", {"kind": "task", "id": task["id"]})
        self.assertEqual(st, 400)
        self.assertIn("error", err)

        st, err = self._http(
            server,
            "POST",
            "/api/plan/resolution",
            {"kind": "task", "id": task["id"], "resolution": "cancelled", "extra": True},
            headers={"X-Brain-Language": "en"},
        )
        self.assertEqual(st, 400)
        self.assertEqual(err["error"], "Specify kind, id, and resolution.")

        st, err = self._http(
            server,
            "POST",
            "/api/plan/resolution",
            {"kind": "key_result", "id": task["id"], "resolution": "measured"},
        )
        self.assertEqual(st, 400)
        self.assertIn("error", err)

        st, err = self._http(
            server,
            "POST",
            "/api/plan/resolution",
            {"kind": "task", "id": task["id"], "resolution": "bogus"},
        )
        self.assertEqual(st, 400)
        self.assertIn("error", err)

        st, err = self._http(
            server,
            "POST",
            "/api/plan/resolution",
            {"kind": "task", "id": task["id"], "resolution": "accepted_by_stakeholder", "reason": "Ок"},
        )
        self.assertEqual(st, 400)
        self.assertIn("error", err)

        # Conflict (409) & Not Found (404)
        st, err = self._http(
            server,
            "POST",
            "/api/plan/resolution",
            {
                "kind": "task",
                "id": task["id"],
                "resolution": "cancelled",
                "reason": "Устаревшая версия",
                "revision": "0" * 64,
            },
        )
        self.assertEqual(st, 409)
        self.assertIn("error", err)

        st, err = self._http(
            server,
            "POST",
            "/api/plan/resolution",
            {
                "kind": "task",
                "id": "missing-task-id",
                "resolution": "cancelled",
                "reason": "Не существует",
            },
        )
        self.assertEqual(st, 404)
        self.assertIn("error", err)

        # Valid task resolution (200)
        st, task_res = self._http(
            server,
            "POST",
            "/api/plan/resolution",
            {
                "kind": "task",
                "id": task["id"],
                "resolution": "accepted_by_stakeholder",
                "date": "2026-11-28",
                "reason": "Заказчик принял проверку квот",
                "source": source,
                "revision": task_after["revision"],
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(task_res["action"], "set_resolution")
        self.assertEqual(task_res["kind"], "task")
        self.assertEqual(task_res["resolution"], "accepted_by_stakeholder")
        self.assertEqual(task_res["item"]["id"], task["id"])
        self.assertEqual(task_res["item"]["resolution"], "accepted_by_stakeholder")
        self.assertEqual(task_res["item"]["completed"], "2026-11-28")
        self.assertEqual(task_res["item"]["factualReadiness"], "40")
        self.assertNotEqual(task_res["item"]["revision"], task_after["revision"])

        # Valid project resolution (200)
        st, proj_res = self._http(
            server,
            "POST",
            "/api/plan/resolution",
            {
                "kind": "project",
                "id": proj["id"],
                "resolution": "cancelled",
                "date": "2026-11-29",
                "reason": "Стенд перенесён",
                "revision": proj["revision"],
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(proj_res["action"], "set_resolution")
        self.assertEqual(proj_res["kind"], "project")
        self.assertEqual(proj_res["item"]["id"], proj["id"])
        self.assertEqual(proj_res["item"]["status"], "cancelled")
        self.assertEqual(proj_res["item"]["resolution"], "cancelled")
        self.assertTrue(proj_res["item"]["clearedNextStep"])
        proj_card = storage.read_record(proj_path)
        self.assertEqual(proj_card["status"], "cancelled")
        self.assertEqual(proj_card["resolution"], "cancelled")

        report = vault_check.check_vault(self.root)
        self.assertEqual(report["issues"]["total"], 0, f"Unexpected vault_check issues: {report['issues']}")


if __name__ == "__main__":
    unittest.main()
