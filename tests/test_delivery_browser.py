"""One real dashboard, three directions and a shared reporting contract."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
import unittest

from second_brain.core import storage
from second_brain.interfaces.web.webserver import server
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Planning, set_outcome, GanttReport, Gantt

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


def delivery_fixture(root: Path) -> dict:
    keys, planning = KeyResults(root), Planning(root)
    plan = planning.create_plan("План квартала")["id"]
    today = date.today()
    second = (today.month - 1) // 3 * 3 + 2
    agreed, proposed = (f"{today.year}-{n:02}" for n in (second, second + 1))

    def source(name: str, text: str) -> dict:
        path = storage.create(root, "note", name, text)
        return {"path": path.relative_to(root).as_posix(), "line": storage.read_record(path)["body_start"], "quote": text}

    proof = source("Доступ", "Доступ закрыт. Команда не может снять ограничение. Срок сдачи под угрозой. "
                   "Нужен пропуск от службы доступа.")
    facts = source("Замер", f"{today.isoformat()}. Проверено 3 шт.")
    calendar = source("Основания", f"Предлагается {proposed}. Зависимость завершится в начале месяца.")
    goals = []
    for area, name in (("ИТ", "Стенды"), ("Личное", "Альбомы"), ("Парфюмерия", "Образцы")):
        direction = storage.read_record(storage.create(root, "direction", area))["id"]
        goal = keys.create_objective(area, direction=direction, plan_id=plan)["id"]
        task = planning.create_task_in_plan(plan, "Проверить " + name.lower(), direction=direction, due=agreed + "-21")
        first = keys.create(name, objective_id=goal, task_ids=[task["id"]], unit="шт.", target=4)
        second_kr = keys.create("Выпуск · " + name, objective_id=goal)
        measured = keys.add_criterion(first["id"], title="Проверено", unit="шт.", operator=">=", target=4,
                                      primary=True, kind="numeric", revision=first["revision"], request_id="check")
        keys.measure(first["id"], date=today.isoformat(), source=facts, value=3, revision=measured["revision"])
        set_outcome(root, plan, "result/" + first["id"], mode="deadline", due_month=agreed,
                    revision=planning.view(plan)["revision"])
        set_outcome(root, plan, "result/" + second_kr["id"], mode="deadline", proposed_month=proposed, actor="ai",
                    reason="Ожидаем завершения зависимости", sources=[calendar], revision=planning.view(plan)["revision"])
        goals.append({"id": goal, "title": area, "first": first["id"], "second": second_kr["id"], "task": task["id"]})
    return dict(plan=plan, day=today.isoformat(), agreed=agreed, proposed=proposed, proof=proof, goals=goals)


class DeliveryBrowserTests(unittest.TestCase):
    def test_delivery_dashboard(self) -> None:
        with TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp) / "Synthetic")
            data = delivery_fixture(root)
            keys, planning = KeyResults(root), Planning(root)
            target = planning.create_plan("Следующий период")["id"]
            direction = keys.show(data["goals"][0]["first"])["direction"]
            data["target"] = target
            data["nextGoal"] = keys.create_objective("Перенесённые работы", direction=direction, plan_id=target)["id"]
            def cite(title: str, text: str) -> dict:
                note = storage.create(root, "note", title, text)
                return {"path": note.relative_to(root).as_posix(), "line": storage.read_record(note)["body_start"], "quote": text}

            data["cleared"] = cite("Сверка", "Пропуск выдан. Доступ открыт.")
            data["decision"] = cite("Согласование", "Заказчик согласовал перенос выпуска на следующий квартал.")
            data["revised"] = cite("Заказчик", f"Заказчик согласовал перенос сдачи стендов на {data['proposed']}.")
            data["work"] = cite("Проверка", f"Заказчик согласовал перенос проверки на {data['proposed']}-03.")
            with server(root, 0, mode="work") as http, chromium() as profile:
                worker = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.01})
                worker.start()
                try:
                    url = f"http://127.0.0.1:{http.server_port}/#plan/{data['plan']}?tab=report&asOf={data['day']}"
                    with profile.cdp() as port:
                        script = Path(__file__).parent / "browser/gantt-deliveries.mjs"
                        result = subprocess.run(["node", str(script), str(port), url, json.dumps(data)], text=True,
                                                capture_output=True, timeout=60)
                        self.assertEqual(result.returncode, 0, result.stderr)
                finally:
                    http.shutdown()
                    worker.join()
            snapshot, first = GanttReport(root), data["goals"][0]
            current = snapshot.view(data["plan"])
            self.assertEqual(len(current["snapshots"]), 1)
            stored = snapshot.view(data["plan"], snapshot_id=current["snapshots"][0]["id"])
            self.assertEqual(sum(len(row["results"]) for row in stored["objectives"]), 6)
            self.assertEqual(sum(len(row["results"]) for row in current["objectives"]), 5)
            self.assertEqual(len(current["decisions"]), 3)
            self.assertEqual(len(stored["decisions"]), 2)
            event, = (r for r in current["decisions"] if r.get("taskId"))
            self.assertEqual(event["taskId"], first["task"])
            self.assertEqual(event["resultIds"], [first["first"]])
            self.assertEqual(event["to"], data["proposed"] + "-03")
            self.assertEqual(event["sources"][0]["quote"], data["work"]["quote"])
            after = Gantt(root).view(target)["objectives"][0]["results"][0]
            self.assertEqual(after["id"], first["second"])
            self.assertEqual(after["outcome"]["actor"], "manual")
            for row in current["objectives"]:
                for result in row["results"]:
                    self.assertIsNone(result["outcome"]["due"])
                    self.assertEqual(result["deliveryStatus"], "agreed")
