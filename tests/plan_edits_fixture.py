"""A single existing task shared between an OKR plan, a future plan and an archive."""

from datetime import date

from second_brain.core import storage
from second_brain.okr.api import KeyResults, Progress
from second_brain.planning.api import Cycles, Dependencies, Gantt, Planning, Schedule

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium


def check_plan_edits(case) -> None:
    root = case.root
    work, results, progress = Planning(root), KeyResults(root), Progress(root)
    it, personal, fragrance = [storage.read_record(storage.create(root, "direction", label))["id"]
                               for label in ("ИТ-проекты", "Личное", "Парфюмерия")]
    old, new, archive = [work.create_plan(title)["id"] for title in ("OKR Q4 2026", "OKR Q1 2027", "Архив")]
    goal = results.create_objective("Цель 1 · Логистика", plan_id=old, direction=it)
    task = work.create_task_in_plan(old, "1.2.1 · Замены и согласование замен", direction=it, due="2027-02-03")["id"]
    other = work.create_task_in_plan(old, "1.2.2 · Доставка", direction=it)["id"]
    kr = results.create("КР 1.2 · Доставка", objective_id=goal["id"], task_ids=[task, other])
    for key, weight, ready in ((task, "0.25", 0), (other, "0.75", 83)):
        progress.set_weight(kr["id"], task_id=key, weight=weight, revision=results.show(kr["id"])["revision"])
        progress.set_readiness(key, value=ready, date=date.today().isoformat(), kind="estimate", actor="manual",
                               reason="По оценке", revision=work.task(key)["revision"])
    progress.set_weight(kr["id"], weight=1, revision=results.show(kr["id"])["revision"])
    pickup = work.create_task_in_plan(new, "Самовывоз", direction=it, due="2027-01-20")["id"]
    work.add_task(new, task)
    Dependencies(root).link(task, pickup)
    schedule = Schedule(root)
    for field, value in (("start", "2026-12-28"), ("forecast", "2027-02-03")):
        preview = schedule.preview(task, field, value, actor="manual")
        schedule.apply(task, field, value, preview["revision"], actor="manual")
    work.add_task(archive, task)
    cycles = Cycles(root)
    cycles.close(archive, cycles.preview(archive)["revision"])
    extra = work.create_task("Забрать пробы", direction=fragrance)["id"]
    progress.set_readiness(extra, value=0, date=date.today().isoformat(), kind="estimate", actor="manual",
                           reason="Ещё не начата", revision=work.task(extra)["revision"])
    work.create_task("Забрать посылку", direction=personal)
    with chromium() as profile:
        case.browser_html("okr?plan=" + old, profile, "plan-edits.mjs")
    case.assertEqual([row["id"] for row in results.board(old)["items"]], [other])
    case.assertEqual(results.board(old)["progress"]["value"], "83")
    case.assertEqual([row["id"] for row in results.board(new)["items"]], [pickup, task])
    case.assertEqual(results.board(archive)["items"][0]["start"], "2026-12-28")
    current = Gantt(root).detail(task)
    case.assertEqual((current["start"], current["baseline"], current["due"], current["forecast"]),
                     ("2027-01-21", "2027-02-01", "2027-02-03", "2027-02-03"))
    case.assertEqual([(row["field"], row["actor"]) for row in current["history"][:2]],
                     [("baseline", "manual"), ("start", "manual")])
    case.assertEqual(Dependencies(root).links(task)["predecessors"][0]["id"], pickup)
    case.assertEqual(work.task(extra)["title"], "Забрать пробы")
