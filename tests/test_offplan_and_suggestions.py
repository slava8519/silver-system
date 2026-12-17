from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain import mcp_server
from second_brain.interfaces.web import webserver
from second_brain.core import storage
from second_brain.vault import api as vault_check
from second_brain.okr import okr, okr_links
from second_brain.okr.api import Progress
from second_brain.planning import api as cycles
from second_brain.planning import api as offplan_gantt
from second_brain.planning import api as planning
from second_brain.projects import api as direction_analytics
from second_brain.projects import api as project_membership
from second_brain.projects import api as project_updates


class OffplanGanttAndSuggestionsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name))
        self.dir_it_path = storage.create(self.root, "direction", "ИТ-проекты")
        self.dir_personal_path = storage.create(self.root, "direction", "Личное")
        self.dir_perfume_path = storage.create(self.root, "direction", "Парфюмерия")
        self.dir_it = storage.read_record(self.dir_it_path)["id"]
        self.dir_personal = storage.read_record(self.dir_personal_path)["id"]
        self.dir_perfume = storage.read_record(self.dir_perfume_path)["id"]
        self.mcp = mcp_server.SecondBrainMCPServer(self.root)

    def _source(self, path: Path, quote: str) -> dict:
        lines = path.read_text(encoding="utf-8").splitlines()
        line = next(i + 1 for i, text in enumerate(lines) if quote in text)
        return {"path": path.relative_to(self.root).as_posix(), "line": line, "quote": quote}

    def _mcp(self, name: str, args: dict) -> dict:
        resp = self.mcp.call_tool(name, args)
        self.assertFalse(resp.get("isError"), f"MCP tool {name} failed: {resp}")
        return resp["structuredContent"]

    def _http(self, server, method: str, path: str, payload: dict | None = None):
        conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}",
                   "X-Brain-Vault": server.vault_binding} if payload is not None else {}
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        conn.close()
        return resp.status, json.loads(raw)

    def test_independent_results_reuse_visible_tasks_and_filter_project_context(self) -> None:
        projects = [
            storage.read_record(storage.create(self.root, "project", title, direction=direction, status=status))["id"]
            for title, direction, status in (
                ("Пилот", self.dir_it, "Активен"), ("Коллекция", self.dir_perfume, "Активен"),
                ("Поездка", self.dir_personal, "Завершён"),
            )
        ]
        pilot, collection, trip = projects
        work = planning.Planning(self.root)
        task = work.create_task("Демонстрация", project=pilot, direction=self.dir_it, due="2026-10-10")
        svc = okr.KeyResults(self.root)
        free = svc.create("Принять демонстрацию", direction=self.dir_personal, objective="Запуск",
                          task_ids=[task["id"], task["id"]])
        done = svc.create("Оплачен перелёт", direction=self.dir_personal, objective="Отпуск")
        for result, project in ((free, pilot), (free, collection), (done, trip)):
            okr_links.set_connection(svc, result["id"], project, kind="project", present=True,
                                     revision=svc.show(result["id"])["revision"])

        gantt = offplan_gantt.OffplanGantt(self.root)
        view = gantt.view()
        self.assertEqual(view["summary"]["standaloneResultCount"], 1)
        row, = view["standaloneResults"]
        self.assertEqual(row["taskIds"], [task["id"]])
        self.assertEqual(row["projectIds"], sorted([pilot, collection]))
        self.assertEqual(row["revision"], svc.show(free["id"])["revision"])
        self.assertEqual(row["path"], free["path"])
        self.assertEqual(row["objective"], "Запуск")
        self.assertIsNone(row["progress"]["value"])
        self.assertNotIn("tasks", row)
        self.assertEqual([item["id"] for item in view["items"]], [task["id"]])
        for area in (self.dir_it, self.dir_personal, self.dir_perfume):
            filtered, = gantt.view(direction=area)["standaloneResults"]
            self.assertEqual(filtered["id"], free["id"])
        with_done = {row["id"]: row for row in gantt.view(include_completed=True)["standaloneResults"]}
        self.assertEqual(set(with_done), {free["id"], done["id"]})
        self.assertEqual(with_done[done["id"]]["taskIds"], [])
        self.assertIsNone(with_done[done["id"]]["start"])
        self.assertIsNone(with_done[done["id"]]["end"])
        self.assertIsNone(with_done[done["id"]]["progress"]["value"])
        compact = self._mcp("plan_read", {"action": "offplan_gantt", "compact": True})
        self.assertEqual(compact["standaloneResults"][0]["taskIds"], [task["id"]])

        mixed = svc.create("Показ на выезде", direction=self.dir_it, objective="Демонстрация", task_ids=[task["id"]])
        svc.context_project(mixed["id"], trip, present=True, revision=mixed["revision"])
        personal = gantt.view(direction=self.dir_personal)
        self.assertEqual([r["id"] for r in personal["standaloneResults"]], [free["id"]])
        all_personal = gantt.view(direction=self.dir_personal, include_completed=True)
        self.assertIn(mixed["id"], {r["id"] for r in all_personal["standaloneResults"]})
        active = gantt.view(direction=self.dir_it)
        self.assertIn(mixed["id"], {r["id"] for r in active["standaloneResults"]})

    def test_independent_result_preserves_progress_and_initiatives_outside_visible_rows(self) -> None:
        work = planning.Planning(self.root)
        first = work.create_task("Подготовить состав", direction=self.dir_perfume, due="2026-10-10")
        second = work.create_task("Протестировать", direction=self.dir_it, due="2026-10-15")
        plan = work.create_plan("План запуска")
        work.add_task(plan["id"], second["id"])
        svc = okr.KeyResults(self.root)
        result = svc.create("Выпустить партию", direction=self.dir_perfume, objective="Коллекция",
                            task_ids=[first["id"], second["id"]])
        progress = Progress(self.root)
        for task, value in ((first, 0), (second, 80)):
            progress.set_readiness(task["id"], value=value, date="2026-10-09", kind="estimate", actor="manual",
                                   reason="Проверено", revision=work.task(task["id"])["revision"])
        weighted = progress.set_weight(result["id"], task_id=second["id"], weight="0.75", revision=result["revision"])
        gantt = offplan_gantt.OffplanGantt(self.root)
        self.assertIsNone(gantt.view()["standaloneResults"][0]["progress"]["value"])
        progress.set_weight(result["id"], task_id=first["id"], weight="0.25", revision=weighted["revision"])
        row, = gantt.view(include_standalone=True)["standaloneResults"]
        self.assertEqual(row["progress"], {"value": "60", "hasEstimates": True})
        self.assertEqual((row["start"], row["end"]), ("2026-10-10", "2026-10-15"))
        self.assertEqual(row["missingTaskCount"], 0)
        self.assertEqual(row["taskIds"], [first["id"], second["id"]])
        other, = row["tasks"]
        self.assertEqual(other["id"], second["id"])
        self.assertEqual(other["title"], second["title"])
        self.assertNotIn("brief", other)
        self.assertEqual(gantt.view(direction=self.dir_personal)["standaloneResults"], [])
        filtered, = gantt.view(direction=self.dir_it)["standaloneResults"]
        self.assertEqual(filtered["progress"], row["progress"])
        self.assertEqual(filtered["taskIds"], row["taskIds"])

        (self.root / first["path"]).unlink()
        missing, = gantt.view()["standaloneResults"]
        self.assertEqual(missing["taskIds"], row["taskIds"])
        self.assertEqual(missing["missingTaskCount"], 1)
        self.assertIsNone(missing["progress"]["value"])
        self.assertEqual([item["id"] for item in missing["tasks"]], [second["id"]])

    def test_independent_result_journal_http_uses_null_plan_and_rechecks_membership(self) -> None:
        work = planning.Planning(self.root)
        task = work.create_task("Проверить расчёт", direction=self.dir_it)
        planning.Gantt(self.root).edit(dict(id=task["id"], revision=work.task(task["id"])["revision"],
                                            actor="manual", field="latest", text="Расчёт проверен.", date="2026-11-09"))
        svc = okr.KeyResults(self.root)
        result = svc.create("Расчёт согласован", objective="Запуск", direction=self.dir_it)
        server, _thread = webserver.start_background(self.root, port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        query = "?kind=key_result&id=" + result["id"]
        status, card = self._http(server, "GET", "/api/plan/okr?id=" + result["id"])
        self.assertEqual(status, 200)
        self.assertIsNone(card["planId"])
        status, linked = self._http(server, "POST", "/api/plan/okr/link", {
            "id": result["id"], "taskId": task["id"], "revision": card["revision"],
        })
        self.assertEqual(status, 200, linked)
        status, view = self._http(server, "GET", "/api/plan/offplan-gantt")
        self.assertEqual(status, 200)
        row, = view["standaloneResults"]
        self.assertEqual(row["taskIds"], [task["id"]])
        status, detail = self._http(server, "GET", "/api/plan/row" + query)
        self.assertEqual(status, 200)
        self.assertIsNone(detail["planId"])
        self.assertEqual(detail["revision"], row["revision"])
        self.assertFalse(detail["readOnly"])
        edit = dict(id=result["id"], planId=None, kind="key_result", field="brief",
                    revision=detail["revision"], text="На согласовании.")
        status, saved = self._http(server, "POST", "/api/plan/row/edit", edit)
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["brief"]["text"], edit["text"])
        self.assertEqual(self._http(server, "POST", "/api/plan/row/edit", edit)[0], 409)
        edit.update(revision=saved["revision"], field="latest", text="Согласовали.", date="2026-11-10")
        status, saved = self._http(server, "POST", "/api/plan/row/edit", edit)
        self.assertEqual(status, 200, saved)
        status, journal = self._http(server, "GET", "/api/plan/row/events" + query)
        self.assertEqual(status, 200)
        self.assertEqual(journal["latest"][0]["text"], edit["text"])
        status, events = self._http(server, "GET", "/api/plan/row/work-events" + query)
        self.assertEqual(status, 200)
        self.assertEqual(events["items"][0]["taskId"], task["id"])
        self.assertEqual(events["items"][0]["text"], "Расчёт проверен.")
        self.assertEqual(self._http(server, "GET", "/api/plan/row?kind=plan&id=test")[0], 400)

        plan = work.create_plan("Декабрь")
        goal = svc.create_objective("Запуск", plan_id=plan["id"], direction=self.dir_it)
        assigned = svc.assign_objective(result["id"], goal["id"], saved["revision"])
        self.assertEqual(self._http(server, "GET", "/api/plan/row" + query + "&planId=" + plan["id"])[0], 200)
        for suffix in ("", "/events", "/work-events"):
            self.assertEqual(self._http(server, "GET", "/api/plan/row" + suffix + query)[0], 409)
        edit.update(revision=assigned["revision"])
        self.assertEqual(self._http(server, "POST", "/api/plan/row/edit", edit)[0], 409)
        (self.root / goal["path"]).unlink()
        self.assertEqual(offplan_gantt.OffplanGantt(self.root).view()["standaloneResults"], [])
        self.assertEqual(self._http(server, "GET", "/api/plan/row" + query)[0], 409)

    def test_offplan_gantt_excludes_planned_projects_and_toggles_standalone_and_completed(self):
        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)
        mem_svc = project_membership.ProjectMembership(self.root)

        # Projects in active plan OKR Q4 (3 ways: included, task-linked, KR context)
        p_incl = storage.read_record(storage.create(self.root, "project", "Плановый проект А", direction=self.dir_it))["id"]
        p_task = storage.read_record(storage.create(self.root, "project", "Плановый проект Б", direction=self.dir_it))["id"]
        p_ctx = storage.read_record(storage.create(self.root, "project", "Контекстный проект КР", direction=self.dir_it))["id"]

        # Project only in CLOSED Q3 plan (still active now -> MUST show in off-plan Gantt!)
        p_q3_still_active = storage.read_record(
            storage.create(self.root, "project", "Наследие Q3 без Q4", direction=self.dir_it, due="2026-11-30")
        )["id"]

        # Spontaneous off-plan projects
        p_pilot = storage.read_record(
            storage.create(
                self.root, "project", "Пилот новой технологии",
                direction=self.dir_it, project_start="2026-10-10", due="2026-11-10",
            )
        )["id"]
        p_perfume = storage.read_record(
            storage.create(self.root, "project", "Зимняя партия кедра", direction=self.dir_perfume, due="2026-11-20")
        )["id"]
        p_done = storage.read_record(
            storage.create(self.root, "project", "Летняя поездка", direction=self.dir_personal, status="Завершён")
        )["id"]

        # Closed Q3 plan with p_q3_still_active
        q3 = plan_svc.create_plan("OKR Q3")
        q3_t = plan_svc.create_task("Этап Q3", direction=self.dir_it, project=p_q3_still_active, due="2026-09-25")
        plan_svc.add_task(q3["id"], q3_t["id"])
        cyc = cycles.Cycles(self.root)
        cyc.close(q3["id"], cyc.preview(q3["id"])["revision"])

        # Active Q4 OKR plan
        q4 = plan_svc.create_plan("OKR Q4")
        q4_view = plan_svc.view(q4["id"])
        mem_svc.set(q4["id"], p_incl, present=True, revision=q4_view["revision"], actor="manual")
        goal = kr_svc.create_objective("Устойчивость платформы", plan_id=q4["id"], direction=self.dir_it)
        t_kr = plan_svc.create_task("Оптимизация Б", direction=self.dir_it, project=p_task, due="2026-11-05")
        kr = kr_svc.create("Время отклика < 200 мс", objective_id=goal["id"], target=200, unit="мс", task_ids=[t_kr["id"]])
        okr_links.set_connection(kr_svc, kr["id"], p_ctx, kind="project", present=True, revision=kr_svc.show(kr["id"])["revision"])

        # Task inside off-plan pilot + 2 standalone off-plan tasks (no project, no active plan)
        t_pilot = plan_svc.create_task("Собрать прототип пилота", direction=self.dir_it, project=p_pilot, due="2026-10-25")
        t_free_it = plan_svc.create_task("Обновить документацию онбординга", direction=self.dir_it, due="2026-10-28")
        t_free_pers = plan_svc.create_task("Продлить страховку авто", direction=self.dir_personal, due="2026-10-30")

        # Default OffplanGantt: active off-plan projects only, standalone OFF, completed OFF
        view = self._mcp("plan_read", {"action": "offplan_gantt"})
        proj_ids = {p["id"] for p in view["projects"]}
        self.assertEqual(proj_ids, {p_pilot, p_perfume, p_q3_still_active})
        self.assertNotIn(p_incl, proj_ids)
        self.assertNotIn(p_task, proj_ids)
        self.assertNotIn(p_ctx, proj_ids)
        self.assertNotIn(p_done, proj_ids)
        self.assertEqual(view["summary"]["offplanProjectCount"], 3)
        self.assertEqual(view["summary"]["completedProjectCount"], 1)
        self.assertEqual(view["summary"]["standaloneTaskCount"], 2)
        self.assertEqual(view["standaloneTasks"], [])

        # Taskless off-plan project still gets timeline span from its due date
        perf_entry = next(p for p in view["projects"] if p["id"] == p_perfume)
        self.assertEqual((perf_entry["start"], perf_entry["end"]), ("2026-11-20", "2026-11-20"))
        pilot_entry = next(p for p in view["projects"] if p["id"] == p_pilot)
        self.assertEqual([t["id"] for t in pilot_entry["tasks"]], [t_pilot["id"]])

        # Toggle standalone=True and completed=True
        full_view = self._mcp("plan_read", {"action": "offplan_gantt", "include_standalone": True, "include_completed": True})
        self.assertIn(p_done, {p["id"] for p in full_view["projects"]})
        self.assertEqual({t["id"] for t in full_view["standaloneTasks"]}, {t_free_it["id"], t_free_pers["id"]})

        # Direction filter
        perf_only = offplan_gantt.OffplanGantt(self.root).view(direction=self.dir_perfume)
        self.assertEqual([p["id"] for p in perf_only["projects"]], [p_perfume])

        # HTTP endpoint + automatic removal from OffplanGantt once included in active Q4 plan
        server, _thread = webserver.start_background(self.root, port=0)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        status, http_before = self._http(server, "GET", "/api/plan/offplan-gantt")
        self.assertEqual(status, 200)
        self.assertIn(p_pilot, {p["id"] for p in http_before["projects"]})
        q4_plan_meta = next(p for p in http_before["activePlans"] if p["id"] == q4["id"])

        # Move p_pilot into OKR Q4 via shared project-membership endpoint
        status, _ = self._http(server, "POST", "/api/plan/project-membership", {
            "id": q4["id"], "projectId": p_pilot, "present": True, "revision": q4_plan_meta["revision"],
        })
        self.assertEqual(status, 200)

        status, http_after = self._http(server, "GET", "/api/plan/offplan-gantt")
        self.assertEqual(status, 200)
        self.assertNotIn(p_pilot, {p["id"] for p in http_after["projects"]})

    def test_work_suggestions_detects_offplan_project_candidates_and_kr_candidates(self):
        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)

        # Active Q4 OKR for IT billing autotests
        p_billing = storage.read_record(
            storage.create(self.root, "project", "Стабилизация биллинга", direction=self.dir_it)
        )["id"]
        q4 = plan_svc.create_plan("OKR Q4 2026")
        goal = kr_svc.create_objective("Ускорить выпуск релизов", plan_id=q4["id"], direction=self.dir_it)
        t_existing_kr = plan_svc.create_task("Распараллелить прогон автотестов биллинга", direction=self.dir_it, project=p_billing)
        kr = kr_svc.create(
            "Время прогона автотестов биллинга < 10 мин",
            objective_id=goal["id"], target=10, unit="мин", task_ids=[t_existing_kr["id"]],
        )
        okr_links.set_connection(kr_svc, kr["id"], p_billing, kind="project", present=True, revision=kr_svc.show(kr["id"])["revision"])

        # 1) Spontaneous technology pilot in IT direction -> should propose creating an off-plan project!
        note_it = storage.create(
            self.root, "note", "Созвон по технологиям",
            "2026-10-12 — провели созвон по началу тестирования движка Playwright для мобильного контура.\n"
            "2026-10-13 — подготовить тестовый контур Playwright на стейджинге.\n"
            "2026-10-14 — настроить кэш автотестов биллинга в CI.\n",
            direction=self.dir_it,
        )
        d_rev = project_updates.read_updates(self.root, self.dir_it)["revision"]
        d_rev = project_updates.write_update(
            self.root, self.dir_it, field="event",
            text="Провели созвон по началу тестирования движка Playwright для мобильного контура.",
            date="2026-10-12",
            sources=[self._source(note_it, "2026-10-12 — провели созвон по началу тестирования движка Playwright для мобильного контура.")],
            revision=d_rev,
        )["revision"]
        d_rev = project_updates.write_update(
            self.root, self.dir_it, field="desk",
            text="Подготовить тестовый контур Playwright на стейджинге.",
            date="2026-10-13",
            sources=[self._source(note_it, "2026-10-13 — подготовить тестовый контур Playwright на стейджинге.")],
            revision=d_rev,
        )["revision"]
        # Direction desk item matching existing billing autotests KR!
        project_updates.write_update(
            self.root, self.dir_it, field="desk",
            text="Настроить кэш автотестов биллинга в CI.",
            date="2026-10-14",
            sources=[self._source(note_it, "2026-10-14 — настроить кэш автотестов биллинга в CI.")],
            revision=d_rev,
        )

        # 2) Cluster of 2 standalone off-plan tasks in Perfumery -> standalone_tasks project candidate!
        t_p1 = plan_svc.create_task("Подобрать флаконы для кедровой серии", direction=self.dir_perfume, due="2026-10-20")
        t_p2 = plan_svc.create_task("Провести мацерацию кедровой серии", direction=self.dir_perfume, due="2026-10-25")

        # 3) Unlinked extra task inside KR's context project (p_billing) -> high-signal KR candidate!
        t_extra_billing = plan_svc.create_task("Добавить ретраи флаки-тестов", direction=self.dir_it, project=p_billing, due="2026-10-22")

        # 4) Unlinked off-plan project matching billing autotests KR -> link_project_to_kr candidate!
        p_side_autotests = storage.read_record(
            storage.create(self.root, "project", "Ускорение автотестов биллинга", direction=self.dir_it, due="2026-11-15")
        )["id"]

        # 5) Unrelated personal desk item (must NOT falsely match IT billing KR!)
        pers_rev = project_updates.read_updates(self.root, self.dir_personal)["revision"]
        project_updates.write_update(
            self.root, self.dir_personal, field="desk", text="Купить подарки родителям", actor="manual", revision=pers_rev,
        )

        # Query via MCP plan_read and okr_read
        sug_plan = self._mcp("plan_read", {"action": "work_suggestions", "limit": 20})
        sug_okr = self._mcp("okr_read", {"action": "work_suggestions", "limit": 20})
        self.assertEqual(sug_plan["summary"], sug_okr["summary"])

        # Verify Playwright initiative detected as off-plan project candidate with >= 2 clustered entries
        playwright_cand = next(
            (c for c in sug_plan["projectCandidates"] if c["kind"] == "direction_initiative" and "Playwright" in c["suggestedTitle"]),
            None,
        )
        self.assertIsNotNone(playwright_cand, f"Expected Playwright candidate in {sug_plan['projectCandidates']}")
        self.assertEqual(playwright_cand["defaultScope"], "offplan")
        self.assertEqual(playwright_cand["signal"], "high")
        self.assertEqual(len(playwright_cand["entryIds"]), 2)

        # Verify Perfumery standalone tasks cluster detected
        perf_cand = next(
            (c for c in sug_plan["projectCandidates"] if c["kind"] == "standalone_tasks" and c["directionId"] == self.dir_perfume),
            None,
        )
        self.assertIsNotNone(perf_cand)
        self.assertEqual(set(perf_cand["taskIds"]), {t_p1["id"], t_p2["id"]})

        # Verify all 3 KR candidates detected (context-project task, off-plan project, direction desk)
        okr_cands = sug_plan["okrCandidates"]
        task_hit = next((c for c in okr_cands if c["kind"] == "task" and c["taskId"] == t_extra_billing["id"]), None)
        self.assertIsNotNone(task_hit)
        self.assertEqual(task_hit["matchReason"], "context_project")
        self.assertEqual(task_hit["krId"], kr["id"])
        self.assertEqual(task_hit["signal"], "high")

        proj_hit = next((c for c in okr_cands if c["kind"] == "project" and c["projectId"] == p_side_autotests), None)
        self.assertIsNotNone(proj_hit)
        self.assertEqual(proj_hit["suggestedAction"], "link_project_to_kr")
        self.assertEqual(proj_hit["krId"], kr["id"])

        desk_hit = next((c for c in okr_cands if c["kind"] == "direction_desk" and "кэш автотестов биллинга" in c["text"]), None)
        self.assertIsNotNone(desk_hit)
        self.assertEqual(desk_hit["suggestedAction"], "create_task_for_kr")
        self.assertEqual(desk_hit["krId"], kr["id"])

        # Personal gift item must NOT falsely appear in okrCandidates
        self.assertFalse(any("подарки" in (c.get("text") or c.get("taskTitle") or "") for c in okr_cands))

        # End-to-end HTTP flow: promote Playwright candidate to off-plan project -> appears in offplan-gantt!
        server, _thread = webserver.start_background(self.root, port=0)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        status, promoted = self._http(server, "POST", "/api/lifecycle/promote-to-project", {
            "id": playwright_cand["directionId"],
            "revision": playwright_cand["directionRevision"],
            "title": "Тестирование Playwright для мобильного контура",
            "entryIds": playwright_cand["entryIds"],
            "due": "2026-11-10",
            "closeDeskItems": True,
            "requestId": "http-promote-pw-1",
        })
        self.assertEqual(status, 201)
        new_proj_id = promoted["project"]["id"]

        # New project immediately appears on Off-plan Gantt (outside OKR Q4)
        status, gantt_now = self._http(server, "GET", "/api/plan/offplan-gantt")
        self.assertEqual(status, 200)
        self.assertIn(new_proj_id, {p["id"] for p in gantt_now["projects"]})

        # Link extra billing task to KR via HTTP -> disappears from /api/plan/suggestions!
        status, _ = self._http(server, "POST", "/api/plan/okr/link", {
            "id": kr["id"], "taskId": t_extra_billing["id"], "revision": task_hit["krRevision"],
        })
        self.assertEqual(status, 200)

        status, sug_after = self._http(server, "GET", "/api/plan/suggestions?planId=" + q4["id"])
        self.assertEqual(status, 200)
        self.assertFalse(any(c.get("taskId") == t_extra_billing["id"] for c in sug_after["okrCandidates"]))
        self.assertFalse(any("Playwright" in c.get("suggestedTitle", "") for c in sug_after["projectCandidates"]))

        # open_web(view="offplan-gantt") works cleanly
        self.assertEqual(self.mcp._web_hash("offplan-gantt", None, False), "#offplan-gantt")
        self.assertEqual(self.mcp._web_hash("offplan-gantt", self.dir_it, False), f"#offplan-gantt?direction={self.dir_it}")

        # Vault integrity remains 100% clean
        report = vault_check.check_vault(self.root)
        self.assertEqual(report["issues"]["total"], 0, f"Unexpected vault_check issues: {report['issues']}")

    def test_sibling_kr_tasks_and_closed_plan_tasks_excluded_from_suggestions_and_offplan(self):
        plan_svc = planning.Planning(self.root)
        kr_svc = okr.KeyResults(self.root)

        # Closed Q3 plan with an uncompleted standalone task (no project, no completed date)
        q3 = plan_svc.create_plan("OKR Q3 2026")
        t_q3_old_1 = plan_svc.create_task("Ускорение биллинга автотестов этап Q3", direction=self.dir_it, due="2026-09-20")
        t_q3_old_2 = plan_svc.create_task("Архивация биллинга автотестов Q3", direction=self.dir_it, due="2026-09-25")
        t_q3_carried = plan_svc.create_task("Доделать биллинг автотестов в Q4", direction=self.dir_it, due="2026-10-15")
        plan_svc.add_task(q3["id"], t_q3_old_1["id"])
        plan_svc.add_task(q3["id"], t_q3_old_2["id"])
        plan_svc.add_task(q3["id"], t_q3_carried["id"])
        cyc = cycles.Cycles(self.root)
        cyc.close(q3["id"], cyc.preview(q3["id"])["revision"])

        # Active Q4 plan with TWO sibling KRs sharing a context project and overlapping topic
        p_bill = storage.read_record(storage.create(self.root, "project", "Биллинг", direction=self.dir_it))["id"]
        q4 = plan_svc.create_plan("OKR Q4 2026")
        goal = kr_svc.create_objective("Качество биллинга", plan_id=q4["id"], direction=self.dir_it)
        t_kr1 = plan_svc.create_task("Автотесты биллинга мониторинг", direction=self.dir_it, project=p_bill, due="2026-11-10")
        kr1 = kr_svc.create("КР 1.1: Автотесты биллинга", objective_id=goal["id"], task_ids=[t_kr1["id"]])
        kr2 = kr_svc.create("КР 1.3: Мониторинг автотестов биллинга", objective_id=goal["id"])
        okr_links.set_connection(kr_svc, kr2["id"], p_bill, kind="project", present=True, revision=kr_svc.show(kr2["id"])["revision"])

        # Explicitly carry t_q3_carried into active Q4 plan (without linking to a KR yet)
        plan_svc.add_task(q4["id"], t_q3_carried["id"])

        # Off-plan Gantt must NOT show uncompleted closed-plan tasks in standaloneTasks
        off = offplan_gantt.OffplanGantt(self.root).view(include_standalone=True)
        standalone_ids = {t["id"] for t in off["standaloneTasks"]}
        self.assertNotIn(t_q3_old_1["id"], standalone_ids)
        self.assertNotIn(t_q3_old_2["id"], standalone_ids)
        self.assertNotIn(t_q3_carried["id"], standalone_ids)
        self.assertEqual(off["summary"]["standaloneTaskCount"], 0)

        # work_suggestions must NOT re-suggest t_kr1 (already in KR 1.1) for sibling KR 1.3,
        # and must NOT suggest closed-plan tasks t_q3_old_1/2, while ALLOWING carried-over t_q3_carried!
        sug = direction_analytics.work_suggestions(self.root, plan_id=q4["id"])
        suggested_task_ids = {c["taskId"] for c in sug["okrCandidates"] if c["kind"] == "task"}
        self.assertNotIn(t_kr1["id"], suggested_task_ids)
        self.assertNotIn(t_q3_old_1["id"], suggested_task_ids)
        self.assertNotIn(t_q3_old_2["id"], suggested_task_ids)
        self.assertIn(t_q3_carried["id"], suggested_task_ids)
        # Closed-plan standalone tasks must not form standalone_tasks project candidates either
        standalone_cand_tasks = {tid for c in sug["projectCandidates"] if c["kind"] == "standalone_tasks" for tid in c["taskIds"]}
        self.assertNotIn(t_q3_old_1["id"], standalone_cand_tasks)
        self.assertNotIn(t_q3_old_2["id"], standalone_cand_tasks)

    def test_offplan_gantt_exposes_status_group_and_task_brief(self):
        from second_brain.planning.api import Gantt

        p_hold = storage.read_record(storage.create(
            self.root, "project", "Замороженный пилот", direction=self.dir_it, status="on_hold"
        ))
        plan_svc = planning.Planning(self.root)
        task = plan_svc.create_task("Проверить контур", project=p_hold["id"], due="2026-12-10")
        gantt = Gantt(self.root)
        detail = gantt.detail(task["id"])
        gantt.edit({"id": task["id"], "revision": detail["revision"], "field": "brief", "text": "Контур ждёт согласования.", "actor": "manual"})

        view = offplan_gantt.OffplanGantt(self.root).view()
        proj = next(p for p in view["projects"] if p["id"] == p_hold["id"])
        self.assertEqual(proj["statusGroup"], "on_hold")
        self.assertEqual(proj["tasks"][0]["brief"], "Контур ждёт согласования.")


if __name__ == "__main__":
    unittest.main()
