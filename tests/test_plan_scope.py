import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.interfaces.cli import okr_progress_cli, plan_tree
from second_brain.okr.api import Progress, enrich_card
from second_brain.planning.api import Cycles, Gantt, set_scope


class PlanScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Vault")
        self.progress = Progress(self.root)
        self.okr = self.progress.results
        self.planning = self.progress.planning
        self.direction = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.plan = self.planning.create_plan("Квартал")["id"]
        self.goal = self.objective("Выпуск")
        self.gantt = Gantt(self.root)

    def objective(self, title):
        return self.okr.create_objective(title, plan_id=self.plan, direction=self.direction)["id"]

    def task(self, title, value=None, kind="fact", project=None):
        row = self.planning.create_task(title, project=project, direction=None if project else self.direction)
        if value is not None:
            self.progress.set_readiness(row["id"], value=value, kind=kind, actor="manual", reason="Проверка",
                                        date="2026-11-24", revision=row["revision"])
        return row["id"]

    def result(self, title, weight, tasks, goal=None, *, unit=None, target=None):
        kr = self.okr.create(title, objective_id=goal or self.goal, unit=unit, target=target, task_ids=[t for t, _ in tasks])
        for task, fraction in tasks:
            if fraction is not None:
                kr = self.progress.set_weight(kr["id"], task_id=task, weight=fraction, revision=kr["revision"])
        self.progress.set_weight(kr["id"], weight=weight, revision=kr["revision"])
        return kr["id"]

    def change(self, kind, row, reason, revision=None):
        return set_scope(self.root, self.plan, kind, row, reason, revision or self.planning.view(self.plan)["revision"])

    def board(self):
        return self.okr.board(self.plan)

    def test_effective_kr_weights_are_local_reversible_and_readable_in_cli_and_frozen_cards(self):
        a, b, c = [self.task(name, value) for name, value in (("Грунт", 78), ("Полив", 32), ("Рассада", 47))]
        first = self.result("Подготовить грядку", ".2", [(a, 1)])
        moved = self.result("Собрать систему полива", ".55", [(b, 1)])
        third = self.result("Высадить рассаду", ".25", [(c, 1)])
        goals = [self.objective("Дача"), self.objective("Ароматы")]
        for goal, task in zip(goals, (a, c)):
            self.result("Участие", 1, [(task, 1)], goal=goal)
        base = {first: "0.2", moved: "0.55", third: "0.25"}
        normalized = {first: "0.444444444444444444", moved: "0", third: "0.555555555555555556"}

        def selected(board):
            return next(g for g in board["objectives"] if g["id"] == self.goal)

        self.assertEqual(selected(self.board())["progress"]["effectiveWeights"], base)
        self.change("key_result", moved, "Обсудить в следующем квартале")
        board = self.board()
        goal = selected(board)
        self.assertEqual(goal["progress"]["effectiveWeights"], normalized)
        self.assertEqual(goal["progress"]["value"], "60.777778")
        self.assertEqual(goal["progress"]["contributions"].get(first), "34.666667")
        self.assertEqual({r["id"]: r["weight"] for r in goal["results"]}, base)
        self.assertEqual(board["progress"]["effectiveWeights"],
                         {g: "0.333333333333333333" for g in [self.goal, *goals]})
        card = self.okr.show(moved)
        enrich_card(self.root, card)
        self.assertEqual(card["effectiveWeight"], "0")
        self.assertEqual(card["progress"]["effectiveWeights"], {b: "1"})
        self.assertEqual(card["progress"]["value"], "32")
        parser = argparse.ArgumentParser()
        okr_progress_cli.add_commands(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["okr-progress", self.plan, "--objective", self.goal, "--limit", "3"])
        page = okr_progress_cli.run(self.root, args)
        self.assertNotIn("effectiveWeights", page["progress"])
        self.assertEqual({r["id"]: r["effectiveWeight"] for r in page["items"]}, normalized)
        self.assertEqual({r["id"]: r["weight"] for r in page["items"]}, base)

        self.change("key_result", moved, None)
        self.assertEqual(selected(self.board())["progress"]["effectiveWeights"], base)
        self.change("key_result", moved, "Позже")
        # Snapshots predate the derived fields. Reopen after editing the live tasks and
        # compare with the last live view, including the period's equal objective shares.
        cycle = Cycles(self.root)
        cycle.close(self.plan, cycle.preview(self.plan)["revision"])
        path = self.root / self.planning.view(self.plan)["path"]
        frozen_bytes = path.read_bytes()
        self.assertNotIn(b'"effectiveWeights"', frozen_bytes)
        self.progress.set_readiness(b, value=99, date="2026-11-25", kind="fact", actor="manual",
                                    reason="Новый замер", revision=self.planning.task(b)["revision"])
        frozen = self.board()
        self.assertEqual(selected(frozen)["progress"]["effectiveWeights"], normalized)
        self.assertEqual(selected(frozen)["progress"]["value"], "60.777778")
        self.assertEqual(frozen["progress"], board["progress"])
        self.assertEqual(path.read_bytes(), frozen_bytes)

    def test_group_exclusions_normalize_contributing_tasks_and_retain_wholly_excluded_branches(self):
        project = storage.read_record(storage.create(self.root, "project", "Группа", direction=self.direction))["id"]
        a, b, missing = self.task("А", 0), self.task("Б", 100, project=project), self.task("В")
        zero = self.task("Для сведения")
        one = self.result("Частичный перенос", ".75", [(a, ".25"), (b, ".5"), (missing, ".25"), (zero, "0")])
        two = self.result("Полный перенос", ".25", [(b, "1")])
        self.change("group", "project/" + project, "Перенос проекта")
        board = self.board()
        goal, = board["objectives"]
        live = next(r for r in goal["results"] if r["id"] == one)
        retained = next(r for r in goal["results"] if r["id"] == two)
        self.assertEqual(live["progress"]["effectiveWeights"], {a: "0.5", b: "0", missing: "0.5", zero: "0"})
        self.assertIsNone(live["progress"]["value"])  # Missing readiness does not make a known weight unknown.
        self.assertEqual(retained["progress"]["effectiveWeights"], {b: "0"})
        self.assertEqual(retained["progress"]["value"], "100")
        self.assertEqual(goal["progress"]["effectiveWeights"], {one: "1", two: "0"})
        self.change("objective", self.goal, "Целиком перенесена")
        board = self.board()
        self.assertEqual(board["progress"]["effectiveWeights"], {self.goal: "0"})
        self.assertEqual(board["objectives"][0]["progress"]["effectiveWeights"], {one: "1", two: "0"})
        self.change("objective", self.goal, None)
        self.change("group", "project/" + project, None)
        goal, = self.board()["objectives"]
        self.assertEqual(goal["progress"]["effectiveWeights"], {one: "0.75", two: "0.25"})
        reverted = next(r for r in goal["results"] if r["id"] == one)
        self.assertEqual(reverted["progress"]["effectiveWeights"], {a: "0.25", b: "0.5", missing: "0.25", zero: "0"})

    def test_kr_exclusion_rebalances_siblings_and_keeps_shared_task_and_own_percent(self):
        shared = self.task("Выпуск", 80)
        trial_task = self.task("Учебный стенд", 20, "estimate")
        live = self.result("Выпуск сервиса", ".4", [(shared, "1")])
        trial = self.result("Пробный выпуск", ".6", [(trial_task, "1"), (shared, "0")])
        self.assertEqual(self.board()["progress"]["value"], "44")
        plan_rev = self.board()["plan"]["revision"]
        reason = "Испытания после каникул"
        receipt = self.change("key_result", trial, reason, plan_rev)
        self.assertEqual(self.change("key_result", trial, reason, plan_rev), receipt)
        with self.assertRaises(storage.ConflictError):
            self.change("key_result", trial, None, plan_rev)
        board = self.board()
        self.assertEqual((board["progress"]["value"], board["progress"]["hasEstimates"]), ("80", False))
        goal, = board["objectives"]
        results = {kr["id"]: kr for kr in goal["results"]}
        self.assertEqual((results[trial]["progress"]["value"], results[trial]["weight"]), ("20", "0.6"))
        self.assertEqual(goal["progress"]["contributions"], {live: "80"})
        self.assertNotIn("exclusion", next(t for t in board["items"] if t["id"] == shared))
        occurrences = {row["resultId"]: row for row in self.gantt.view(self.plan)["tree"] if row["id"] == shared}
        self.assertNotIn("exclusion", occurrences[live])
        self.assertEqual(occurrences[trial]["exclusion"]["reason"], reason)
        self.assertEqual(self.gantt.detail(trial_task)["readiness"]["value"], "20")
        self.change("key_result", trial, None)
        self.assertEqual(self.board()["progress"]["value"], "44")
        text = (self.root / board["plan"]["path"]).read_text()
        self.assertEqual(text.count(" <!-- plan-scope: "), 0)
        from second_brain.core import state_store
        state = state_store.read_state(self.root, "plan", self.plan)
        self.assertEqual(len(state["scopeHistory"]), 2)
        self.assertEqual(state["scopeHistory"][0]["reason"], reason)
        self.assertIsNone(state["scopeHistory"][1]["reason"])

    def test_task_exclusion_and_closed_snapshot_stay_in_the_selected_period(self):
        task = self.task("Этикетка", 45)
        sister = self.task("Проба", 90)
        result = self.result("Сравнить образцы", "1", [(task, ".8"), (sister, ".2")])
        next_period = self.planning.create_plan("Следующий квартал")["id"]
        self.planning.add_task(next_period, task)
        reason = "Перенос испытаний | новой партии"
        self.change("task", task, reason)
        card = self.okr.show(result)
        enrich_card(self.root, card)
        self.assertEqual(card["progress"]["value"], "90")
        self.assertEqual(next(t for t in card["tasks"] if t["id"] == task)["exclusion"]["reason"], reason)
        self.assertNotIn("exclusion", self.gantt.view(next_period)["items"][0])
        live = self.gantt.view(self.plan)
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        with self.assertRaises(storage.ConflictError):
            self.change("task", task, None)
        self.progress.set_readiness(sister, value=100, date="2026-11-25", kind="fact", actor="manual",
                                    reason="Испытания завершены", revision=self.planning.task(sister)["revision"])
        frozen = self.gantt.view(self.plan)
        for field in ("progress", "tree", "exclusions"):
            self.assertEqual(live[field], frozen[field])
        self.assertEqual(frozen["progress"]["value"], "90")
        self.assertEqual(self.planning.task(task)["completed"], None)

    def test_excluding_project_and_last_participating_objective_never_produces_zero(self):
        project = storage.read_record(storage.create(self.root, "project", "Мастерская", direction=self.direction))["id"]
        workshop = self.task("Собрать макет", 34, project=project)
        other = self.task("Подготовить дом", 60)
        self.result("Выполнить проверки", 1, [(workshop, 1)])
        home = self.objective("Дом")
        self.result("Готовность дома", 1, [(other, 1)], goal=home)
        self.assertEqual(self.board()["progress"]["value"], "47")
        self.change("group", "project/" + project, "К следующему кварталу")
        board = self.board()
        self.assertEqual(board["progress"]["value"], "60")
        goal = next(g for g in board["objectives"] if g["id"] == self.goal)
        self.assertEqual(goal["exclusion"]["kind"], "children")
        for row in (goal, *goal["results"]):
            self.assertEqual(row["progress"]["value"], "34")
            self.assertTrue(row["progress"]["retained"])
            self.assertEqual(row["progress"]["contributions"], {})
        self.change("objective", home, "На следующий период")
        board = self.board()
        self.assertEqual((board["progress"]["value"], board["progress"]["count"]), (None, 0))
        goal = next(g for g in board["objectives"] if g["id"] == home)
        self.assertEqual(goal["progress"]["value"], "60")
        self.change("group", "project/" + project, None)
        self.assertEqual(self.board()["progress"]["value"], "34")

    def test_restore_a_project_group_after_its_last_task_is_unlinked(self):
        project = storage.read_record(storage.create(self.root, "project", "Лаборатория", direction=self.direction))["id"]
        task = self.task("Провести сравнение", 70, project=project)
        result_id = self.result("Сравнить", "1", [(task, "1")])
        group = "project/" + project
        self.change("group", group, "Изменился состав квартала")
        kr = self.okr.show(result_id)
        self.okr.unlink(result_id, task, revision=kr["revision"])
        self.assertFalse(self.board()["items"])
        rev = self.planning.view(self.plan)["revision"]
        restored = self.change("group", group, None, rev)
        self.assertEqual(self.change("group", group, None, rev), restored)
        self.assertNotIn("exclusions", self.board()["plan"])
        text = (self.root / self.board()["plan"]["path"]).read_text()
        self.assertNotIn(" <!-- plan-scope: ", text)
        from second_brain.core import state_store
        history = state_store.read_state(self.root, "plan", self.plan)["scopeHistory"]
        self.assertEqual((history[-1]["title"], history[-1]["reason"]), ("Лаборатория", None))

    def test_missing_active_values_and_weights_and_cli_restore(self):
        first, second, spare = self.task("A", 0), self.task("Б"), self.task("В")
        kr = self.result("Совместная проверка", 1, [(first, ".5"), (second, ".3"), (spare, None)])
        self.change("task", second, "Перенос измерений")
        card, = self.board()["objectives"][0]["results"]
        self.assertEqual(card["progress"]["missingWeights"], [spare])
        self.assertEqual(card["progress"]["effectiveWeights"], {first: None, second: "0", spare: None})
        self.assertIsNone(card["progress"]["value"])
        parser = argparse.ArgumentParser()
        plan_tree.add_commands(parser.add_subparsers(dest="command"))
        def cli(*action):
            revision = self.planning.view(self.plan)["revision"]
            args = parser.parse_args(["plan-scope", self.plan, "task", spare, *action, "--revision", revision])
            return plan_tree.run(self.root, args)
        receipt = cli("--exclude", "Отложено")
        self.assertLess(len(str(receipt).encode()), 500)
        self.assertEqual(self.board()["progress"]["value"], "0")
        cli("--restore")
        card = self.okr.show(kr)
        enrich_card(self.root, card)
        self.assertEqual(card["progress"]["missingValues"], [spare])
        self.assertIsNone(card["progress"]["value"])
        with self.assertRaisesRegex(ValueError, "строку этого плана"):
            self.change("task", "unknown", "Проверка")
        with self.assertRaisesRegex(ValueError, "причину"):
            self.change("task", spare, "")

    def test_metric_kr_exclusion_keeps_planned_none_without_work_fallback(self):
        done_task = self.task("Этап", 80)
        deadline_kr = self.result("Этапный КР", ".5", [(done_task, 1)])
        metric_kr = self.result("Метрика", ".5", [(done_task, 1)], unit="%", target="90")
        board = self.board()
        self.assertIsNone(board["progress"]["value"])
        m_row = next(r for r in board["objectives"][0]["results"] if r["id"] == metric_kr)
        self.assertEqual((m_row["progress"]["value"], m_row["progress"]["readinessBasis"]), (None, "metricPlanned"))
        self.change("key_result", metric_kr, "Временная метрика отложена")
        after = self.board()
        self.assertEqual(after["progress"]["value"], "80")
        self.assertEqual(after["objectives"][0]["progress"]["contributions"], {deadline_kr: "80"})
