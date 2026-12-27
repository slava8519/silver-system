"""One plan-level commitment in the Gantt, CLI and quarterly report."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.interfaces.cli import plan_tree
from second_brain.interfaces.web.planning_web import plan_data
from second_brain.okr.api import Progress
from second_brain.planning.api import Cycles, Deadlines, Gantt, Planning, delivery_context, set_outcome, set_scope
from second_brain.vault.api import check_vault


class DeliveryCommitments(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Synthetic")
        self.progress = Progress(self.root)
        self.results = self.progress.results
        self.work = Planning(self.root)
        self.plan = self.work.create_plan("Первый период")["id"]
        self.target = self.work.create_plan("Следующий период")["id"]
        self.area = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.goal = self.results.create_objective("Первая цель", plan_id=self.plan, direction=self.area)["id"]
        self.next = self.results.create_objective("Вторая цель", plan_id=self.target, direction=self.area)["id"]
        self.cli = argparse.ArgumentParser()
        plan_tree.add_commands(self.cli.add_subparsers(dest="command"))

    def read(self, *args):
        return plan_tree.run(self.root, self.cli.parse_args(args))

    def revision(self, identifier=None):
        return self.results.active_plan(identifier or self.plan)[1]["revision"]

    def web(self, path, **fields):
        return plan_data(self.root, "/api/plan/" + path, fields, post=True)

    def source(self, text):
        note = storage.create(self.root, "note", "Сверка " + str(len(text)), body=text)
        return {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}

    def result(self, name, value, *, goal=None, weight="0.25"):
        task = self.work.create_task(name, direction=self.area)
        kr = self.results.create("КР " + name, objective_id=goal or self.goal, task_ids=[task["id"]])
        self.progress.set_readiness(task["id"], date=date.today().isoformat(), value=value, kind="fact",
                                    actor="manual", reason="Сверка", revision=task["revision"])
        saved = self.progress.set_weight(kr["id"], weight=1, task_id=task["id"], revision=kr["revision"])
        self.progress.set_weight(kr["id"], weight=weight, revision=saved["revision"])
        return kr["id"]

    def test_proposal_and_confirmation_share_one_month_and_keep_evidence(self):
        uid = self.result("Проверка", 0)
        owner = "result/" + uid
        initial = self.revision()
        source = self.source("Ожидаем поставку после испытаний в феврале.")
        proposal = ["gantt-outcome", self.plan, owner, "--mode", "deadline",
                    "--revision", initial, "--proposed-month", "2030-03", "--reason", "После испытаний",
                    "--source", source["path"], "--line", str(source["line"])]
        first = self.read(*proposal)
        self.assertTrue(first["changed"])
        self.assertFalse(self.read(*proposal)["changed"])
        self.assertIsNone(first["outcome"]["due"])
        self.assertEqual(first["outcome"]["proposalActor"], "ai")
        self.assertEqual(first["outcome"]["proposedMonth"], "2030-03")
        with self.assertRaises(storage.ConflictError):
            self.web("outcome", ownerKey=owner, mode="deadline", id=self.plan, dueMonth="2030-03", revision=initial)
        args = dict(ownerKey=owner, mode="deadline", id=self.plan, dueMonth="2030-03", revision=first["revision"])
        saved = self.web("outcome", **args)
        row = self.read("gantt-outcomes", self.plan, "--owner-key", owner, "--full")["items"][0]["outcome"]
        self.assertEqual((row["due"], row["dueMonth"], row["actor"]), (None, "2030-03", "manual"))
        self.assertNotIn("proposedMonth", row)
        self.assertEqual(row["sources"][0]["path"], source["path"])
        self.assertEqual(row["history"][0]["proposalSources"][0]["line"], source["line"])
        self.assertFalse(self.web("outcome", **args)["changed"])
        # A previous client editing other fields does not clear a precision it cannot express.
        legacy = self.web("outcome", id=self.plan, revision=saved["revision"], ownerKey=owner, mode="deadline",
                          confirmedOnTime=True)
        self.assertEqual(legacy["outcome"]["dueMonth"], "2030-03")

    def test_forecast_does_not_replace_manual_day_or_prove_customer_decision(self):
        uid = self.result("Испытания", 0)
        owner = "result/" + uid
        old = set_outcome(self.root, self.plan, owner, revision=self.revision(), mode="metric", due="2030-03-20")
        src = self.source("Заказчик предложил перенос на следующий квартал.")
        args = dict(mode="metric", actor="ai", sources=[src], reason="Изменилась зависимость")
        saved = set_outcome(self.root, self.plan, owner, revision=old["revision"], proposed_month="2030-04", **args)
        row = saved["outcome"]
        self.assertEqual((row["due"], row["actor"], row["proposedMonth"]), ("2030-03-20", "manual", "2030-04"))
        with self.assertRaises(storage.ConflictError):
            set_outcome(self.root, self.plan, owner, revision=saved["revision"], due_month="2030-04", **args)
        for invalid in (
            {"customerDecision": True, "sources": [], "reason": "Перенос"},
            {"customerDecision": "yes", "sources": [src], "reason": "Перенос"},
            {"customerDecision": True, "sources": [{**src, "quote": "Несуществующая цитата"}], "reason": "Перенос"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.web("outcome", id=self.plan, ownerKey=owner, mode="metric", revision=saved["revision"],
                         dueMonth="2030-04", **invalid)
        with self.assertRaises(ValueError):
            set_outcome(self.root, self.plan, owner, revision=saved["revision"], mode="metric",
                        actor="ai", due_month="2030-04", customer_decision=True, reason="", sources=[src])
        for bad in ("2030-00", "2030-02-31", "2030-13", "", "0000-02"):
            with self.assertRaises(ValueError):
                self.web("outcome", id=self.plan, ownerKey=owner, mode="metric", revision=saved["revision"],
                         dueMonth=bad)
        accepted = self.web("outcome", id=self.plan, ownerKey=owner, mode="metric", revision=saved["revision"],
                             dueQuarter="2030-Q2", customerDecision=True, reason="Перенос",
                             sources=[self.source("Заказчик согласовал перенос срока на Q2 2030.")])
        decision = accepted["outcome"]["customerDecision"]
        self.assertEqual((decision["from"], decision["to"]), ("2030-03-20", "2030-Q2"))
        self.assertEqual(self.results.show(uid)["planId"], self.plan)

    def test_scope_and_transfer_preserve_4_original_weights_and_recalculate_3(self):
        ids = [self.result(str(i), x) for i, x in enumerate([100, 100, 0, 0])]
        last = ids[-1]
        other = self.result("Приёмка", 100, goal=self.next, weight="1")
        before = self.results.board(self.plan)
        self.assertEqual(before["progress"]["value"], "50")
        task = self.results.show(last)["tasks"][0]["id"]
        saved = set_outcome(self.root, self.plan, "result/" + last, mode="deadline", revision=self.revision(),
                            due_month="2030-03")
        ref = self.source("Заказчик согласовал перенос срока на Q2 2030.")
        # A date alone is not consent to drop a result from the source plan.
        self.web("outcome", id=self.plan, revision=saved["revision"], ownerKey="result/" + last, mode="deadline",
                 proposedMonth="2030-04", reason="Проверка объёма", sources=[ref])
        self.assertEqual(self.results.board(self.plan)["progress"]["value"], "50")
        set_scope(self.root, self.plan, "key_result", last, "Изменение состава", self.revision())
        scoped = self.results.board(self.plan)
        self.assertAlmostEqual(float(scoped["progress"]["value"]), 66.7, places=1)
        self.assertEqual(delivery_context(self.root, self.plan, scoped["objectives"])["composition"][self.goal],
                         {"originalCount": 4, "activeCount": 3})
        set_scope(self.root, self.plan, "key_result", last, None, self.revision())
        self.assertEqual(self.results.board(self.plan)["progress"]["value"], "50")
        request = dict(id=self.plan, targetPlanId=self.target, targetObjectiveId=self.next, resultId=last,
                       revision=self.revision(), targetRevision=self.revision(self.target), dueQuarter="2030-Q2",
                       reason="Согласовали перенос", sources=[ref], customerDecision=True)
        preview = self.web("result-transfer", **request)
        self.assertEqual(preview["suggestedWeight"], "0.5")
        self.assertFalse(preview["applied"])
        self.assertEqual(preview["activeCount"], 3)
        self.assertEqual(self.results.show(last)["planId"], self.plan)
        saved = self.web("result-transfer", **request, token=preview["token"])
        self.assertTrue(saved["applied"])
        self.assertTrue(self.web("result-transfer", **request, token=preview["token"])["replayed"])
        after = self.results.board(self.plan)
        self.assertEqual(len(after["objectives"][0]["results"]), 3)
        self.assertAlmostEqual(float(after["progress"]["value"]), 66.7, places=1)
        self.assertTrue(all(r["weight"] == "0.25" for r in after["objectives"][0]["results"]))
        _, events = state_store.get_domain(self.root, "plan", self.plan, "resultTransfers")
        self.assertEqual(events[0]["originalWeights"], dict.fromkeys(ids, "0.25"))
        self.assertEqual(events[0]["weightsBefore"], {other: "1"})
        card = self.results.show(last)
        self.assertEqual((card["planId"], card["tasks"][0]["id"]), (self.target, task))
        destination = self.results.board(self.target)
        self.assertEqual(destination["progress"]["value"], "50")
        self.assertEqual({r["weight"] for r in destination["objectives"][0]["results"]}, {"0.5"})
        row = self.read("gantt-outcomes", self.target, "--owner-key", "result/" + last, "--full")["items"][0]
        self.assertEqual(row["outcome"]["dueQuarter"], "2030-Q2")
        self.assertEqual(row["outcome"]["history"][0]["dueMonth"], "2030-03")
        self.assertEqual(row["outcome"]["customerDecision"]["from"], "2030-03")
        self.assertEqual(self.read("gantt-outcomes", self.plan)["total"], 4)
        self.assertEqual(check_vault(self.root, limit=5)["status"], "ok")

    def test_cli_transfer_retry_closed_and_conflicts(self):
        uid = self.result("Образец", 0, weight="1")
        source = self.source("Заказчик решил перенести сдачу на следующий период.")
        args = ["gantt-transfer", self.plan, uid, "--target-plan", self.target, "--target-objective", self.next,
                "--revision", self.revision(), "--target-revision", self.revision(self.target),
                "--source", source["path"], "--line", str(source["line"]), "--customer-decision",
                "--actor", "manual", "--reason", "Владелец подтвердил"]
        draft = self.read(*args, "--preview")
        self.assertIsNone(draft["after"])
        with self.assertRaises(storage.ConflictError):
            self.read(*args, "--token", "0" * 64)
        with patch("second_brain.planning.result_transfer.plan_transaction.publish", side_effect=OSError):
            with self.assertRaises(OSError):
                self.read(*args, "--token", draft["token"])
        self.assertEqual(self.results.show(uid)["planId"], self.plan)
        self.progress.set_weight(uid, weight="0.8", revision=self.results.show(uid)["revision"])
        with self.assertRaises(storage.ConflictError):
            self.read(*args, "--token", draft["token"])
        cycles = Cycles(self.root)
        cycles.close(self.target, cycles.preview(self.target)["revision"])
        with self.assertRaises(storage.ConflictError):
            self.read(*args, "--preview")

    def test_quarter_is_a_boundary_without_a_day_and_manual_completion_can_be_cleared(self):
        uid = self.result("Упаковка", 0)
        owner = "result/" + uid
        source = self.source("Ожидаем поставку по итогам работ в четвёртом квартале.")
        initial = self.web("outcome", ownerKey=owner, id=self.plan, mode="deadline", revision=self.revision(),
                           dueQuarter="2029-Q4")
        args = dict(mode="deadline", revision=initial["revision"], actor="ai", sources=[source], reason="После работ")
        for month in ("2029-09", "2030-01", "2030-12"):
            with self.subTest(month=month), self.assertRaises(ValueError):
                set_outcome(self.root, self.plan, owner, proposed_month=month, **args)
        saved = set_outcome(self.root, self.plan, owner, proposed_month="2029-12", **args)
        self.assertEqual(saved["outcome"]["dueQuarter"], "2029-Q4")
        self.assertIsNone(saved["outcome"]["due"])
        self.assertEqual(saved["outcome"]["actor"], "manual")
        self.assertEqual(saved["outcome"]["proposalActor"], "ai")
        self.web("outcome", ownerKey=owner, id=self.plan, mode="deadline", revision=saved["revision"],
                 dueMonth="2029-12", confirmedOnTime=True)
        args = dict(ownerKey=owner, id=self.plan, mode="deadline", dueMonth="2029-12")
        preserved = self.web("outcome", revision=self.revision(), **args)
        self.assertTrue(preserved["outcome"]["confirmedOnTime"])
        removed = self.web("outcome", revision=self.revision(), completed=None, confirmedOnTime=False, **args)
        self.assertFalse(removed["outcome"]["confirmedOnTime"])
        self.assertEqual(removed["outcome"]["dueMonth"], "2029-12")
        self.assertTrue(removed["outcome"]["history"][-2]["confirmedOnTime"])

    def test_customer_task_move_needs_a_decision_and_never_reschedules_the_kr(self):
        from second_brain.interfaces.cli import planning_cli
        parser = argparse.ArgumentParser()
        planning_cli.add_commands(parser.add_subparsers(dest="command"))

        def cli(*args):
            return planning_cli.run(self.root, parser.parse_args(args))

        uid = self.result("Сборка", 0)
        task = self.results.show(uid)["tasks"][0]["id"]
        set_outcome(self.root, self.plan, "result/" + uid, mode="deadline", revision=self.revision(),
                    due_month="2030-03")
        first = self.web("due/preview", id=task, due="2030-03-10")
        self.web("due/apply", id=task, due="2030-03-10", revision=first["revision"])
        reason = "Договорённость о сдвиге сборки"
        for invalid in (
            {"sources": [], "reason": reason},
            {"sources": [self.source("Перенос на 2030-04-04.")], "reason": ""},
            {"sources": [self.source("Перенос на 2030-04-04.")], "reason": reason, "correction": True},
            {"sources": [{**self.source("Перенос на 2030-04-04."), "quote": "Неверная цитата"}], "reason": reason},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.web("due/preview", id=task, due="2030-04-04", customerDecision=True, **invalid)
        source = self.source("Заказчик согласовал перенос срока сборки на 2030-04-04.")
        with self.assertRaises(ValueError):
            self.web("due/preview", id=task, due="2030-04-04", reason=reason,
                     customerDecision=False, sources=[source])
        args = ["task-due", task, "--customer-decision", "--reason", reason,
                "--source", source["path"], "--line", str(source["line"])]
        with self.assertRaises(ValueError):
            Deadlines(self.root).preview(
                task, "2030-04-05", customer_decision=True, reason=reason, sources=[source],
                date_basis={"expression": "2030-04-04", "source": 0},
            )
        args.extend(["--date", "2030-04-04"])
        with self.assertRaises(ValueError):
            cli(*args, "--correction")
        preview = cli(*args)
        self.assertEqual(preview["before"], "2030-03-10")
        self.assertEqual(preview["actor"], "ai")
        with self.assertRaises(storage.ConflictError):
            cli("task-due", task, "--date", "2030-04-04", "--apply", preview["revision"])
        saved = cli(*args, "--apply", preview["revision"])
        self.assertTrue(saved["changed"])
        self.assertTrue(cli(*args, "--apply", preview["revision"])["replayed"])
        board = Gantt(self.root).view(self.plan)
        self.assertEqual(board["objectives"][0]["results"][0]["outcome"]["dueMonth"], "2030-03")
        ordinary, move = board["items"][0]["dueChanges"]
        self.assertNotIn("customerDecision", ordinary)
        self.assertTrue(move["customerDecision"])
        self.assertEqual(move["actor"], "ai")
        self.assertEqual(move["sources"][0]["path"], source["path"])
        self.assertEqual(check_vault(self.root, limit=5)["status"], "ok")
        event = cli("task-history", task)["items"][0]
        self.assertEqual(event["sources"], move["sources"])
        path = self.root / source["path"]
        body = path.read_bytes()
        path.write_text(body.decode().replace("Заказчик согласовал", "Ожидается"))
        hidden = Gantt(self.root).view(self.plan)["items"][0]["dueChanges"][-1]
        self.assertTrue(hidden["evidenceUnavailable"])
        self.assertFalse(hidden["customerDecision"])
        self.assertIsNone(hidden["reason"])
        self.assertNotIn("quote", hidden["sources"][0])
        later = cli("task-due", task, "--date", "2030-04-05")
        cli("task-due", task, "--date", "2030-04-05", "--apply", later["revision"])
        path.write_bytes(body)
        later, restored, first = cli("task-history", task)["items"]
        self.assertEqual(restored, event)
        self.assertNotIn("customerDecision", later)

    def test_move_preserves_children_metric_evidence_and_recovers_after_interrupted_publish(self):
        from second_brain.planning.api import Dependencies, set_metric
        work = self.work.create_task_in_plan(self.plan, "Тест", direction=self.area, due="2030-03-16")
        kr = self.results.create("Проверка", objective_id=self.goal, task_ids=[work["id"]], unit="шт.", target=5)
        uid = kr["id"]
        ref = self.source("2025-02-14 выполнено 3 шт.")
        self.results.measure(uid, value=3, date="2025-02-14", source=ref, revision=kr["revision"])
        child = self.work.create_task_in_plan(self.plan, "Протокол", direction=self.area)
        self.read("plan-parent", self.plan, child["id"], "--parent", work["id"], "--revision", self.revision())
        point = self.work.create_task_in_plan(self.plan, "Расчёт", direction=self.area, kind="milestone")
        set_metric(self.root, self.plan, uid, "primary", owner="result", revision=self.revision(),
                   short_label="Объём", points=[{"taskId": point["id"], "target": None}])
        sibling = self.work.create_plan("План команды")["id"]
        self.work.add_task(sibling, work["id"])
        previous = self.work.create_task("Заявка", direction=self.area)
        set_outcome(self.root, self.plan, "result/" + uid, mode="deadline", revision=self.revision(),
                    due_month="2030-03")
        note = self.source("Заказчик согласовал перенос сдачи на 2030-04.")
        request = dict(id=self.plan, targetPlanId=self.target, targetObjectiveId=self.next, resultId=uid,
                       revision=self.revision(), targetRevision=self.revision(self.target), dueMonth="2030-04",
                       reason="Изменение графика", sources=[note], customerDecision=True)
        for override in (dict(targetObjectiveId=self.goal), dict(targetRevision="0" * 64)):
            with self.assertRaises((ValueError, storage.ConflictError)):
                self.web("result-transfer", **{**request, **override})
        with self.assertRaises(storage.ConflictError):
            self.read("gantt-transfer", self.plan, uid, "--target-plan", self.target, "--target-objective", self.next,
                      "--revision", request["revision"], "--target-revision", request["targetRevision"],
                      "--source", note["path"], "--line", str(note["line"]), "--customer-decision",
                      "--reason", request["reason"], "--due-month", "2030-04", "--preview")
        first = self.web("result-transfer", **request)
        dep = Dependencies(self.root)
        dep.link(work["id"], previous["id"])
        with self.assertRaises(storage.ConflictError):
            self.web("result-transfer", **request, token=first["token"])
        preview = self.web("result-transfer", **request)
        self.assertEqual(preview["dependencies"][0]["from"]["id"], previous["id"])
        self.assertEqual(preview["children"], {child["id"]: work["id"]})
        self.assertIn(work["id"], preview["sourceRetained"])
        self.assertEqual(preview["pointIds"], [point["id"]])
        original = {key: Gantt(self.root).view(key) for key in (self.plan, self.target, sibling)}
        replace = storage.replace_bytes
        calls = []

        def interrupt(path, before, after):
            calls.append(path)
            if len(calls) == 4:
                raise OSError("прерывание после двух записей")
            return replace(path, before, after)

        with patch.object(storage, "replace_bytes", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "прерывание"):
                self.web("result-transfer", token=preview["token"], **request)
        self.assertEqual({key: Gantt(self.root).view(key) for key in original}, original)
        self.assertEqual(self.results.show(uid)["planId"], self.plan)
        self.web("result-transfer", token=preview["token"], **request)
        target = Gantt(self.root).view(self.target)
        items = {row["id"]: row for row in target["items"]}
        self.assertEqual(items[child["id"]]["parentId"], work["id"])
        self.assertEqual(items[work["id"]]["due"], "2030-03-16")
        self.assertEqual(dep.links(work["id"])["predecessors"][0]["id"], previous["id"])
        metric, = target["metrics"]
        self.assertEqual(metric["shortLabel"], "Объём")
        self.assertEqual(metric["points"][0]["taskId"], point["id"])
        self.assertEqual(metric["measurement"]["source"]["path"], ref["path"])
        self.assertEqual(metric["measurement"]["value"], "3")
        self.assertFalse(Gantt(self.root).view(self.plan)["metrics"])
        self.assertEqual(Gantt(self.root).view(sibling), original[sibling])
        self.assertEqual(self.results.show(uid)["path"], kr["path"])
        self.assertEqual({r["id"] for r in self.work.plans_for_task(work["id"])}, {self.plan, self.target, sibling})
        self.assertEqual(check_vault(self.root, limit=5)["status"], "ok")

    def test_manual_proposal_withdrawal_cannot_be_undone_by_an_agent(self):
        uid = self.result("Макет", 0)
        owner = "result/" + uid
        source = self.source("Выпуск ожидается весной.")
        args = dict(mode="deadline", proposed_month="2030-03", reason="Срок работ", sources=[source])
        set_outcome(self.root, self.plan, owner, revision=self.revision(), actor="ai", **args)
        saved = self.web("outcome", ownerKey=owner, id=self.plan, mode="deadline", revision=self.revision(),
                         clearProposal=True)
        self.assertEqual(saved["outcome"]["recordedBy"], "manual")
        self.assertNotIn("proposedMonth", saved["outcome"])
        with self.assertRaises(storage.ConflictError):
            set_outcome(self.root, self.plan, owner, revision=saved["revision"], actor="ai", **args)
        new = set_outcome(self.root, self.plan, owner, revision=saved["revision"], actor="manual", **args)
        self.assertEqual(new["outcome"]["proposalActor"], "manual")
        self.assertEqual(len(new["outcome"]["history"]), 3)
