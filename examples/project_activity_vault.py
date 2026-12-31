"""Create an isolated example of a year's project and its narrower quarter OKR."""

from __future__ import annotations

from pathlib import Path
import sys

if __package__:
    from ._scaffold import atomic_vault, ensure_repo_on_path, run_vault_cli
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _scaffold import atomic_vault, ensure_repo_on_path, run_vault_cli

ensure_repo_on_path()
from examples.okr_review_vault import generate as generate_quarter
from second_brain.core import api as core
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Cycles, Gantt, Planning
from second_brain.projects.api import ProjectMembership


def generate(destination):
    with atomic_vault(
        destination,
        busy_message="Учебный каталог уже занят: {target}",
    ) as (staged, target):
        root, quarter, _ = generate_quarter(staged)
        planning, results, gantt = Planning(root), KeyResults(root), Gantt(root)
        area_path = core.create(root, "direction", "Городская мастерская")
        area = core.read_record(area_path)["id"]
        project_path = core.create(root, "project", "Обновление мастерской — 2026",
                                   "В течение года мастерская обновляет рабочие места и выдачу инструментов.",
                                   direction=area, status="В работе", project_start="2026-01-12", due="2026-12-18",
                                   next_step="Проверить выдачу инструмента на вечерней смене.")
        project = core.read_record(project_path)["id"]
        core.create(root, "project", "Таблички для выставочных полок", direction=area,
                    status="Идея", next_step="Выбрать помещение для выставки.")
        new_plan = planning.create_plan("Годовой план мастерской · 2026")
        annual = new_plan["id"]
        ProjectMembership(root).set(annual, project, present=True, revision=new_plan["revision"])
        task_ids = []
        for title, start, due in (
            ("Описать рабочие места", "2026-02-02", "2026-03-12"),
            ("Промаркировать ячейки выдачи", "2026-10-05", "2026-10-30"),
            ("Проверить выдачу в вечернюю смену", "2026-11-09", "2026-12-04"),
            ("Подготовить итоговую схему мастерской", "2026-12-07", "2026-12-18"),
        ):
            task = planning.create_task(title, project=project, due=due)
            gantt.edit({"id": task["id"], "revision": task["revision"], "field": "start",
                        "actor": "manual", "value": start})
            planning.add_task(annual, task["id"])
            task_ids.append(task["id"])

        goal = results.create_objective("Ускорить выдачу инструмента", plan_id=quarter, direction=area)
        result = results.create("Сократить время поиска инструмента", objective_id=goal["id"],
                                unit="мин", target=3, task_ids=task_ids[1:3])
        result = results.add_criterion(result["id"], title="Время поиска инструмента", kind="numeric",
                                       primary=True, operator="<=", request_id="tool-search", revision=result["revision"])
        results.context_project(result["id"], project, present=True, revision=result["revision"])

        review = planning.create_plan("Инвентаризация рабочих мест · весна 2026")["id"]
        planning.add_task(review, task_ids[0])
        cycles = Cycles(root)
        cycles.close(review, cycles.preview(review)["revision"])
    return target.resolve(), project, annual, quarter


if __name__ == "__main__":
    run_vault_cli(
        __doc__,
        lambda args: generate(args.destination),
        format_output=lambda out: f"{out[0]}\n#activity\n#project-gantt/{out[1]}\n#plan/{out[2]}\n#okr?plan={out[3]}",
    )
