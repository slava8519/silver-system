import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from second_brain.core import storage
from second_brain.vault import api as history_archive
from second_brain.okr.api import KeyResults, progress_page
from second_brain.planning.api import Cycles, Planning
from second_brain.interfaces.web.webserver import server
if __package__:
    from .vault_test_helpers import http_json_request
else:
    from vault_test_helpers import http_json_request


class KeyResultWebTests(unittest.TestCase):
    def test_planning_reads_only_the_related_cards(self):
        area = storage.read_record(storage.create(self.root, "direction", "Полевые работы"))["id"]
        project = storage.create(self.root, "project", "Экспедиция", direction=area)
        project_id = storage.read_record(project)["id"]
        planning = Planning(self.root)
        plan = planning.create_plan("Сезон")
        goal = self.service.create_objective("Завершить замеры", plan_id=plan["id"], direction=area)
        task = planning.create_task("Собрать образцы", project=project_id)
        kr = self.service.create("Образцы описаны", objective_id=goal["id"], task_ids=[task["id"]])
        personal = storage.create(self.root, "note", "Другая тема", "Заметка в другой части хранилища.")
        personal.write_bytes(personal.read_bytes().replace(b"schema_version: 1", b"schema_version: 2"))
        self.assertEqual(planning.task(task["id"])["direction"], area)
        self.assertEqual(self.request("/api/plan/okr-board?id=" + plan["id"])["items"][0]["projectTitle"], "Экспедиция")
        self.assertEqual(self.request("/api/plan/okr?id=" + kr["id"])["directionTitle"], "Полевые работы")
        self.assertEqual(self.request("/api/plan/okr-options")["tasks"][0]["projectTitle"], "Экспедиция")
        self.assertEqual([r["id"] for r in self.request("/api/plan/okr-sources")["items"]], [project_id])

    def test_source_picker_keeps_current_project_coordinates_after_rotation(self):
        path = storage.create(self.root, "project", "Сад", body=(
            "## История статусов\n### 2024-01-01\nПолив согласован.\n"
            "## Текущий план\nПолив согласован.\n"))
        identifier = storage.read_record(path)["id"]
        options = dict(as_of="2026-11-28", min_kept=0)
        plan = history_archive.rotate(self.root, identifier, **options)
        history_archive.rotate(self.root, identifier, **options, apply=plan["revision"])
        results = self.request("/api/plan/okr-source-lines?id=" + identifier + "&limit=20")["items"]
        chosen, = (r for r in results if r["quote"] == "Полив согласован.")
        self.assertEqual(chosen["archivePlan"], plan["revision"])
        ref = self.request("/api/citation", data={"id": identifier, **chosen})
        self.assertEqual((ref["path"], ref["start"]), (path.relative_to(self.root).as_posix(), chosen["line"]))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.service = KeyResults(self.root)
        self.httpd = server(self.root, port=0, mode="work")
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)

    def request(self, path, status=200, *, data=None):
        return http_json_request(self.httpd, path, data, expected_status=status)

    def test_edit_goal_result_and_new_project_initiative_from_period(self):
        area = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        project = storage.read_record(storage.create(self.root, "project", "Переезд", direction=area))["id"]
        plan = Planning(self.root).create_plan("Декабрь")
        goal = self.service.create_objective("Переехать", plan_id=plan["id"], direction=area)
        result = self.service.create("Подготовить коробки", objective_id=goal["id"])
        def write(action, row, **fields):
            return self.request("/api/plan/okr/" + action, data={"id":row["id"], "revision":row["revision"], **fields})
        created = write("initiative", result, title="Купить коробки", projectId=project, requestId="boxes")
        self.assertEqual(created, write("initiative", result, title="Купить коробки", projectId=project, requestId="boxes"))
        write("rename", goal, kind="objective", title="Сменить квартиру")
        write("rename", self.service.show(result["id"]), kind="key_result", title="Упаковать посуду")
        write("rename", created, kind="task", title="Купить коробки для посуды", resultId=result["id"])
        board = self.request("/api/plan/okr-board?id=" + plan["id"])
        self.assertEqual((board["objectives"][0]["title"], board["objectives"][0]["results"][0]["title"]),
                         ("Сменить квартиру", "Упаковать посуду"))
        self.assertEqual((board["items"][0]["project"], board["items"][0]["title"]), (project, "Купить коробки для посуды"))
        self.request("/api/plan/okr/rename", 409, data={"id":goal["id"], "revision":goal["revision"],
                                                       "kind":"objective", "title":"Устаревшее изменение"})

    def test_empty_vault_and_result_without_a_measurement(self):
        self.assertEqual(self.request("/api/plan/okrs")["items"], [])
        self.assertFalse((self.root / "Plans" / "OKR").exists())
        direction = storage.read_record(storage.create(self.root, "direction", "Дом"))["id"]
        card = self.service.create("Масса", objective="Собрать багаж", direction=direction, unit="кг")
        row, = self.request("/api/plan/okrs")["items"]
        self.assertEqual((row["id"], row["directionTitle"], row["measurement"]), (card["id"], "Дом", None))
        self.assertEqual(self.request("/api/plan/okr?id=" + card["id"])["tasks"], [])
        self.request("/api/plan/okr?id=missing", 404)

    def test_result_readiness_checks_current_plan_and_membership(self):
        area = storage.read_record(storage.create(self.root, "direction", "Дом"))["id"]
        planning = Planning(self.root)
        task = planning.create_task("Собрать вещи")
        plan = planning.create_plan("Декабрь")["id"]
        goal = self.service.create_objective("Переехать", plan_id=plan, direction=area)
        result = self.service.create("Коробки готовы", objective="Переезд", direction=area,
                                     task_ids=[task["id"]], unit="шт")
        url = "/api/plan/okr/readiness"
        payload = {"id": task["id"], "resultId": result["id"], "expectedPlanId": None,
                   "revision": task["revision"], "date": "2026-11-29", "value": "10",
                   "kind": "estimate", "reason": "Решение владельца"}
        # Existing stand-alone results remain editable until linked to a plan.
        payload["revision"] = self.request(url, data=payload)["revision"]
        result = self.service.assign_objective(result["id"], goal["id"], result["revision"])
        payload["value"] = "20"
        self.request(url, 409, data=payload)
        payload["expectedPlanId"] = plan
        saved = self.request(url, data=payload)
        self.assertEqual(saved["readiness"]["value"], "20")
        self.assertNotIn("origin", saved["readiness"])
        payload.update(revision=saved["revision"], value="30")
        planning.add_task(plan, task["id"])
        result = self.service.unlink(result["id"], task["id"], result["revision"])
        self.request(url, 409, data=payload)
        self.service.link(result["id"], task["id"], result["revision"])
        cycles = Cycles(self.root)
        cycles.close(plan, cycles.preview(plan)["revision"])
        self.assertIn("текущую карточку", self.request(url, 409, data=payload)["error"])
        old_tab = {k: v for k, v in payload.items() if k not in {"resultId", "expectedPlanId"}}
        self.assertIn("Перечитайте текущую карточку", self.request(url, 409, data=old_tab)["error"])
        self.assertEqual(planning.task(task["id"])["revision"], saved["revision"])

    def test_record_criteria_from_source_picker_and_view_weighted_work_in_closed_period(self) -> None:
        area = storage.read_record(storage.create(self.root, "direction", "Работа"))["id"]
        planning = Planning(self.root)
        plan = planning.create_plan("Период")["id"]
        goal = self.service.create_objective("Подготовить запуск", plan_id=plan, direction=area)
        task = planning.create_task("Уточнить сценарии")
        result = self.service.create("Покрытие", unit="%", objective_id=goal["id"], task_ids=[task["id"]])
        result_id = result["id"]
        note = storage.create(self.root, "note", "Контрольный прогон",
                              "2026-10-01. Вне покрытия 11%.\n2026-11-24. Вне покрытия 4%.\n2026-11-24. Склад участвует: да.")
        source, = self.request("/api/plan/okr-sources")["items"]
        evidence = self.request("/api/plan/okr-source-lines?id=" + source["id"])["items"]
        initial, actual, confirmation = [{**r, "id": source["id"], "path": source["path"]} for r in evidence]
        self.request("/api/plan/okr-source-lines?id=" + area, 400)
        def post(action, card, **kwargs):
            return self.request("/api/plan/okr/" + action, data={"id": card["id"], "revision": card["revision"], **kwargs})
        result = post("criterion", result, kind="numeric", primary=True, operator="<=", target=5,
                      title="Доля вне покрытия", requestId="coverage", baseline={"value":11,"date":"2026-10-01","source":initial})
        number = result["criteria"][0]["id"]
        result = post("criterion", result, kind="boolean", title="Склад участвует", requestId="warehouse")
        check = result["criteria"][1]["id"]
        result = post("weight", result, weight="1")
        self.assertIsNone(self.service.show(result_id)["measurement"])
        result = post("weight", result, taskId=task["id"], weight="1")
        post("readiness", task, kind="estimate", value="50.5", date="2026-11-23", reason="Ручная оценка",
             resultId=result_id, expectedPlanId=plan)
        read = self.request("/api/plan/okr-board?id=" + plan)
        self.assertIsNone(read["progress"]["value"])
        self.assertFalse(read["progress"]["hasEstimates"])
        kr_prog = read["objectives"][0]["results"][0]["progress"]
        self.assertEqual((kr_prog["readinessBasis"], kr_prog["childValue"], kr_prog["childHasEstimates"]),
                         ("metricPlanned", "50.5", True))
        live_chart = self.request("/api/plan?id=" + plan)
        self.assertEqual(live_chart["progress"], read["progress"])
        self.assertIsNone(read["objectives"][0]["results"][0]["criteriaMet"])
        self.assertEqual(self.request("/api/plan/okr-periods")["items"][0]["results"], 1)
        result = post("observe", self.service.show(result_id), criterionId=number, value=4, date="2026-11-24", source=actual)
        self.assertIsNone(result["criteriaMet"])
        result = post("observe", result, criterionId=check, value=True, date="2026-11-24", source=confirmation)
        self.assertTrue(result["criteriaMet"])
        result = post("criterion-target", result, criterionId=number, operator="<=", target=3)
        self.assertFalse(result["criteriaMet"])
        live_measured = self.request("/api/plan?id=" + plan)
        self.assertEqual(live_measured["progress"]["value"], "93.75")
        cycle = Cycles(self.root)
        cycle.close(plan, cycle.preview(plan)["revision"])
        active_plan = planning.create_plan("Следующий период")["id"]
        planning.add_task(active_plan, task["id"])
        post("readiness", planning.task(task["id"]), kind="fact", value="100", date="2026-11-25",
             reason="Подтверждено после закрытия", planId=active_plan)
        note.write_text(note.read_text().replace("Вне покрытия 4%.", "Вне покрытия 9%."))
        self.assertTrue(self.service.show(result_id)["measurement"]["source"]["unavailable"])
        old = self.request("/api/plan/okr-board?id=" + plan)
        self.assertEqual(old["progress"]["value"], "93.75")
        self.assertEqual(self.request("/api/plan?id=" + plan)["progress"], live_measured["progress"])
        self.assertEqual(self.request("/api/plan/task?id=" + task["id"])["readiness"]["value"], "100")
        self.assertFalse(old["objectives"][0]["results"][0]["criteriaMet"])
        self.assertEqual(old["objectives"][0]["results"][0]["criteria"][0]["measurement"]["value"], "4")
        snapshot = old["objectives"][0]["results"][0]
        work, = progress_page(self.service, plan, details="work")["items"]
        self.assertEqual(work["effectiveWeight"], snapshot["progress"]["effectiveWeights"][task["id"]])
        self.assertEqual(work["contribution"], snapshot["progress"]["contributions"][task["id"]])
        detail = progress_page(self.service, plan, details="criteria")
        self.assertEqual(detail["progress"]["value"], old["progress"]["value"])
        for row, original in zip(detail["items"], snapshot["criteria"]):
            self.assertEqual(row["criterionId"], original["id"])
            self.assertEqual(row["measurement"]["source"]["line"], original["measurement"]["source"]["line"])
            self.assertEqual(row["criteriaMet"], snapshot["criteriaMet"])

    def test_deadline_kr_weighted_work_freezes_while_unmeasured_metric_kr_stays_planned(self) -> None:
        area = storage.read_record(storage.create(self.root, "direction", "Работа"))["id"]
        planning = Planning(self.root)
        plan = planning.create_plan("Смешанный период")["id"]
        goal_dl = self.service.create_objective("Этапная цель", plan_id=plan, direction=area)
        goal_m = self.service.create_objective("Метрическая цель", plan_id=plan, direction=area)
        task_dl = planning.create_task("Собрать стенд", direction=area)
        task_m = planning.create_task("Наладить замер", direction=area)
        kr_dl = self.service.create("Стенд готов", objective_id=goal_dl["id"], task_ids=[task_dl["id"]])
        kr_m = self.service.create("Задержка", unit="мс", target="50", objective_id=goal_m["id"], task_ids=[task_m["id"]])
        for kr, task in ((kr_dl, task_dl), (kr_m, task_m)):
            rev = self.request("/api/plan/okr/weight", data={"id": kr["id"], "weight": "1", "revision": kr["revision"]})["revision"]
            self.request("/api/plan/okr/weight", data={"id": kr["id"], "taskId": task["id"], "weight": "1", "revision": rev})
            self.request("/api/plan/okr/readiness", data={
                "id": task["id"], "resultId": kr["id"], "expectedPlanId": plan,
                "revision": planning.task(task["id"])["revision"], "date": "2026-11-23",
                "value": "50.5", "kind": "estimate", "reason": "Оценка владельца",
            })
        board = self.request("/api/plan/okr-board?id=" + plan)
        by_goal = {g["id"]: g for g in board["objectives"]}
        self.assertEqual(by_goal[goal_dl["id"]]["progress"]["value"], "50.5")
        self.assertTrue(by_goal[goal_dl["id"]]["progress"]["hasEstimates"])
        m_prog = by_goal[goal_m["id"]]["results"][0]["progress"]
        self.assertIsNone(m_prog["value"])
        self.assertFalse(m_prog["hasEstimates"])
        self.assertEqual((m_prog["readinessBasis"], m_prog["childValue"], m_prog["childHasEstimates"]),
                         ("metricPlanned", "50.5", True))
        self.assertIsNone(board["progress"]["value"])
        Cycles(self.root).close(plan, Cycles(self.root).preview(plan)["revision"])
        active = planning.create_plan("Следующий")["id"]
        planning.add_task(active, task_dl["id"])
        self.request("/api/plan/okr/readiness", data={
            "id": task_dl["id"], "revision": planning.task(task_dl["id"])["revision"],
            "date": "2026-11-25", "value": "100", "kind": "fact", "reason": "Закрыто", "planId": active,
        })
        closed_board = self.request("/api/plan/okr-board?id=" + plan)
        self.assertEqual(next(g for g in closed_board["objectives"] if g["id"] == goal_dl["id"])["progress"]["value"], "50.5")

    def test_browser_creates_quarter_and_its_gantt_includes_linked_work_across_projects(self):
        direction = storage.read_record(storage.create(self.root, "direction", "Работа"))["id"]
        planning = Planning(self.root)
        tasks = []
        for name in ("Сервер", "Клиент"):
            project = storage.read_record(storage.create(self.root, "project", name, direction=direction))
            tasks.append(planning.create_task("Приёмка", project=project["id"]))
        a, b = [task["id"] for task in tasks]
        create = {"title": "IV квартал", "requestId": "q4"}
        quarter = self.request("/api/plan/create", data=create)["id"]
        self.assertEqual(self.request("/api/plan/create", data=create)["id"], quarter)
        planning.add_task(quarter, a)
        obj = self.request("/api/plan/objective/create", data={
            "title": "Надёжно выпускать обновления", "planId": quarter, "direction": direction, "requestId": "goal"})
        kr = self.request("/api/plan/okr/create", data={
            "objectiveId": obj["id"], "title": "Успешные выпуски", "unit": "%", "target": "99",
            "taskIds": [a], "requestId": "kr"})
        self.request("/api/plan/okr/link", data={"id": kr["id"], "taskId": b, "revision": kr["revision"]})
        options = self.request("/api/plan/okr-options")
        self.assertEqual({t["projectTitle"] for t in options["tasks"]}, {"Сервер", "Клиент"})
        self.assertEqual(options["objectives"][0]["planId"], quarter)
        board = self.request("/api/plan/okr-board?id=" + quarter)
        self.assertEqual(board["objectives"][0]["results"][0]["taskIds"], [a, b])
        self.assertEqual(board["objectives"][0]["directionTitle"], "Работа")
        gantt = self.request("/api/plan?id=" + quarter)
        self.assertEqual([r["id"] for r in gantt["items"]], [a, b])
        self.assertEqual(gantt["objectives"][0]["results"][0]["id"], kr["id"])
        # An implicitly included task is editable from the common Gantt and the
        # date lives on the same card in both its quarterly and project plans.
        project_plan = planning.create_plan("Клиент")
        planning.add_task(project_plan["id"], b)
        edit = {"id": b, "planId": quarter, "due": "2027-01-09"}
        preview = self.request("/api/plan/due/preview", data=edit)
        self.request("/api/plan/due/apply", data={**edit, "revision": preview["revision"]})
        self.assertEqual(self.request("/api/plan?id=" + project_plan["id"])["items"][0]["due"], edit["due"])
        old = self.service.create("Время отклика", objective="Старая цель", direction=direction, unit="с")
        attach = {"id": old["id"], "objectiveId": obj["id"], "revision": old["revision"]}
        assigned = self.request("/api/plan/okr/assign", data=attach)
        self.assertEqual(assigned["id"], old["id"])
        self.assertEqual(assigned["planId"], quarter)
        self.request("/api/plan/okr/create", 400, data={"title": "Пропущена цель", "requestId": "missing"})
        self.request("/api/plan/okr-board?id=unknown", 404)

    def test_sourced_measurement_links_to_one_task_in_live_and_closed_plans(self):
        direction = storage.read_record(storage.create(self.root, "direction", "Работа"))["id"]
        planning = Planning(self.root)
        task = planning.create_task("Проверить стенд", direction=direction)
        active = planning.create_plan("Запуск")
        closed = planning.create_plan("Прошлая неделя")
        for plan in (active, closed):
            planning.add_task(plan["id"], task["id"])
        cycles = Cycles(self.root)
        cycles.close(closed["id"], cycles.preview(closed["id"])["revision"])
        card = self.service.create("Время восстановления", objective="Ускорить запуск", unit="мин",
                                   direction=direction, task_ids=[task["id"]], target="15")
        quote = "2026-11-22. На стенде 18 мин."
        note = storage.create(self.root, "note", "Протокол", quote)
        self.service.measure(card["id"], value="18", date="2026-11-22", revision=card["revision"],
                             source={"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]})
        task_path = self.root / task["path"]
        renamed = task_path.with_name("Стенд.md")
        task_path.rename(renamed)
        note.rename(note.with_name("Протокол после переноса.md"))

        detail = self.request("/api/plan/okr?id=" + card["id"])
        self.assertEqual((detail["directionTitle"], detail["target"]), ("Работа", "15"))
        source = detail["measurement"]["source"]
        self.assertIn(quote, self.request(source["href"].split("#")[0]))
        row, = detail["tasks"]
        self.assertEqual(row["path"], renamed.relative_to(self.root).as_posix())
        self.assertEqual({(p["id"], p["status"]) for p in row["plans"]},
                         {(active["id"], "active"), (closed["id"], "closed")})
        for plan in row["plans"]:
            work, = self.request("/api/plan?id=" + plan["id"])["items"]
            self.assertEqual(work["id"], row["id"])
        new_note = note.with_name("Протокол после переноса.md")
        new_note.write_text(new_note.read_text().replace("18 мин", "20 мин"))
        unavailable = self.request("/api/plan/okr?id=" + card["id"])["measurement"]["source"]
        self.assertTrue(unavailable["unavailable"])
        self.assertEqual(unavailable["quote"], quote)
        self.assertTrue(self.request("/api/plan/okrs")["items"][0]["measurement"]["sourceUnavailable"])
        renamed.unlink()
        missing, = self.request("/api/plan/okr?id=" + card["id"])["tasks"]
        self.assertTrue(missing["missing"])
        self.assertIn(closed["id"], [p["id"] for p in missing["plans"]])
