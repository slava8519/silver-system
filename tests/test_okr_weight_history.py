"""Reversible exclusions and permanent KR edits use the same local proportions."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import plan_transaction, state_store, storage
from second_brain.okr import api as okr
from second_brain.planning.api import Cycles, Gantt, change_membership, plan_edit, set_parent, set_scope


class ActiveResultWeights(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.progress = okr.Progress(self.root)
        self.results = self.progress.results
        self.plans = self.progress.planning
        self.plan = self.plans.create_plan("Q4 2026")["id"]
        self.areas = [storage.read_record(storage.create(self.root, "direction", name))["id"]
                      for name in ("ИТ", "Личное", "Парфюмерия")]
        self.goal = self.results.create_objective("Выпуск", plan_id=self.plan, direction=self.areas[0])["id"]
        self.moved = self.task("1.2.1 Замены и согласование замен", 0)
        self.first = self.task("Самовывоз", 89)
        self.second = self.task("Проверка", 80)
        self.plans.add_task(self.plan, self.moved)
        self.result = self.results.create("1.2 Доставка", objective_id=self.goal,
                                          task_ids=[self.moved, self.first, self.second])["id"]
        self.weight(self.moved, ".25")
        self.weight(self.first, ".25")
        self.weight(self.second, ".5")
        self.weight(None, "1")

    def task(self, title, value):
        row = self.plans.create_task(title, direction=self.areas[0])
        self.progress.set_readiness(row["id"], value=value, date="2026-10-12", kind="fact", actor="manual",
                                    reason="Контрольный замер", revision=row["revision"])
        return row["id"]

    def weight(self, task, value, **options):
        return self.progress.set_weight(self.result, task_id=task, weight=value, revision=self.revision(), **options)

    def revision(self):
        return self.results.show(self.result)["revision"]

    def current(self):
        return self.results.board(self.plan)["objectives"][0]["results"][0]

    def test_removal_preserves_83_percent_and_exact_shares_in_preview_live_and_snapshot(self):
        self.assertEqual(self.current()["progress"]["value"], "62.25")
        set_scope(self.root, self.plan, "task", self.moved, "Перенос", self.plans.view(self.plan)["revision"])
        board = self.results.board(self.plan)
        row = board["objectives"][0]["results"][0]
        self.assertEqual(row["progress"]["value"], "83")
        expected = {self.first: "0.333333333333333333", self.second: "0.666666666666666667"}
        self.assertEqual(row["progress"]["effectiveWeights"], {self.moved: "0", **expected})
        initial = self.revision()
        okr.project_task_link(row, self.moved, present=False)
        okr.enrich_board(self.root, {**board["plan"], "items": board["items"]}, board)
        okr.add_board_shares(board)
        with storage.write_lock(self.root):
            revision, changes = self.results.prepare_task_link(
                self.result, self.moved, plan_id=self.plan, revision=initial, present=False,
            )
            self.assertEqual(self.revision(), initial)
            plan_transaction.publish(self.root, changes)
        self.assertEqual(self.revision(), revision)
        live = self.current()
        self.assertEqual(live["taskIds"], [self.first, self.second])
        self.assertEqual(live["taskWeights"], {self.first: "0.25", self.second: "0.5"})
        self.assertEqual(live["progress"], row["progress"])
        self.assertEqual(live["progress"]["weightSum"], "0.75")
        self.assertEqual(live["progress"]["effectiveWeights"], expected)
        self.assertEqual(live["progress"]["value"], "83")
        self.assertEqual(live["progress"]["contributions"], {self.first: "29.666667", self.second: "53.333333"})
        self.assertEqual(Gantt(self.root).view(self.plan)["progress"]["value"], "83")
        page = okr.progress_page(self.results, self.plan, result_id=self.result)
        self.assertEqual({r["id"]: r["effectiveWeight"] for r in page["items"]}, expected)
        card = self.results.show(self.result)
        okr.enrich_card(self.root, card)
        self.assertEqual(card["progress"], live["progress"])
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        task = self.plans.task(self.first)
        self.progress.set_readiness(self.first, value=100, date="2026-11-15", kind="fact", actor="manual",
                                    reason="Следующий замер", revision=task["revision"])
        self.assertEqual(self.current()["progress"], live["progress"])
        with self.assertRaises(storage.ConflictError):
            self.results.prepare_task_link(self.result, self.first, plan_id=self.plan, revision=revision, present=False)
        with self.assertRaises(storage.ConflictError):
            self.weight(self.first, ".4", preview=True)

    def test_older_unlink_receipt_is_read_only_and_an_unrelated_note_never_completes_partial_weights(self):
        self.results.unlink(self.result, self.moved, self.revision())
        event = state_store.read_state(self.root, "key_result", self.result)["linksHistory"][-1]
        event.pop("previousWeight")
        path, before = state_store.write_domain(self.root, "key_result", self.result, "linksHistory", [event])
        self.assertEqual(self.current()["progress"]["value"], "83")
        self.assertEqual(path.read_bytes(), before)
        event["note"] = "Снята связь с работой · [прежняя запись веса — вес 0.25](test.md)"
        state_store.write_domain(self.root, "key_result", self.result, "linksHistory", [event])
        self.assertIsNone(self.current()["progress"]["value"])

    def test_partial_allocation_requires_proof_of_existing_normalization(self):
        self.weight(self.first, ".2")
        self.assertIsNone(self.current()["progress"]["value"])
        args = dict(identifier=self.result, task_id=self.moved, revision=self.revision())
        first = plan_edit(self.root, "unlink", preview=True, **args)
        self.assertIsNone(first["after"])
        set_scope(self.root, self.plan, "task", self.moved, "Перенос", self.plans.view(self.plan)["revision"])
        excluded = self.current()["progress"]
        self.assertEqual((excluded["weightSum"], excluded["value"]), ("0.7", "82.571429"))
        with self.assertRaises(storage.ConflictError):
            plan_edit(self.root, "unlink", token=first["token"], **args)
        second = plan_edit(self.root, "unlink", preview=True, **args)
        self.assertEqual(second["after"], excluded["value"])
        plan_edit(self.root, "unlink", token=second["token"], **args)
        current = self.current()["progress"]
        self.assertEqual(current["value"], excluded["value"])
        self.assertEqual(current["contributions"], excluded["contributions"])
        self.assertEqual(current["effectiveWeights"], second["results"][0]["weightsAfter"])

    def test_weight_changes_require_explicit_reallocation_and_a_fresh_preview(self):
        initial = self.revision()
        self.results.unlink(self.result, self.moved, initial)
        current = self.revision()
        for kwargs in ({"plan_id": self.plan, "revision": initial},
                       {"plan_id": self.plans.create_plan("Q1 2027")["id"], "revision": current}):
            with self.assertRaises(storage.ConflictError):
                self.results.prepare_task_link(self.result, self.first, present=False, **kwargs)
        with self.assertRaises(storage.ConflictError):
            self.progress.set_weight(self.result, task_id=self.first, weight=".25", revision=initial, preview=True)
        with self.assertRaisesRegex(ValueError, "Сумма весов"):
            self.weight(self.first, ".6", preview=True)
        proposal = self.weight(self.first, "0,400", preview=True)
        self.assertEqual((proposal["preview"], proposal["weight"], self.revision()), (True, "0.4", current))
        self.weight(None, ".75")
        self.assertEqual(self.current()["progress"]["value"], "83")
        self.assertIsNone(self.results.board(self.plan)["progress"]["value"])
        self.weight(self.first, ".4")
        self.weight(self.first, ".25")
        self.assertIsNone(self.current()["progress"]["value"])
        self.weight(self.first, ".5")
        self.assertEqual(self.current()["progress"]["value"], "84.5")
        self.results.link(self.result, self.moved, self.revision())
        self.assertEqual(self.current()["progress"]["missingWeights"], [self.moved])
        self.assertIsNone(self.current()["progress"]["value"])
        self.weight(self.moved, 0)
        self.assertEqual(self.current()["progress"]["value"], "84.5")

    def test_detaching_two_edges_does_not_change_other_results_or_assign_weights(self):
        others = []
        for area in self.areas[1:]:
            goal = self.results.create_objective("Параллельная цель", plan_id=self.plan, direction=area)["id"]
            other = self.results.create("Отдельный результат", objective_id=goal, task_ids=[self.moved])
            others.append(other)
        self.results.unlink(self.result, self.moved, self.revision())
        self.results.unlink(self.result, self.second, self.revision())
        current = okr.progress_page(self.results, self.plan, result_id=self.result)
        self.assertEqual(current["progress"]["value"], "89")
        self.assertEqual(current["items"][0]["effectiveWeight"], "1")
        for other in others:
            self.assertEqual(self.results.show(other["id"]), other)
        self.results.unlink(self.result, self.first, self.revision())
        self.assertIsNone(okr.progress_page(self.results, self.plan, result_id=self.result)["progress"]["value"])

    def test_a_detail_cannot_also_contribute_separately_to_the_same_kr(self):
        child = self.task("Деталь", 100)
        plan = self.plans.add_task(self.plan, child)
        set_parent(self.plans, self.plan, child, self.first, plan["revision"])
        revision = self.revision()
        with self.assertRaisesRegex(ValueError, "вложенность"):
            self.results.link(self.result, child, revision)
        with self.assertRaisesRegex(ValueError, "вложенность"):
            self.results.create("Один и тот же вклад", objective_id=self.goal, task_ids=[self.first, child])
        self.assertEqual(self.revision(), revision)
        self.assertEqual(self.current()["progress"]["value"], "62.25")

    def test_removal_preserves_annotated_legacy_and_current_markdown_in_both_lists(self):
        task = self.plans.create_task("Проверка [1] & (образец) #2", direction=self.areas[2])
        keep = self.plans.task(self.first)
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                plan = self.plans.create_plan(f"Период {legacy}")
                goal = self.results.create_objective("Образцы", plan_id=plan["id"], direction=self.areas[2])
                result = self.results.create("Проверки", objective_id=goal["id"])
                for card in (plan, result):
                    path = self.root / card["path"]
                    lines = [path.read_text().rstrip(), ""]
                    if legacy:
                        lines.append("<!-- plan-members -->")
                    for row, note in ((task, " · оставить пояснение"), (keep, "")):
                        link = storage.markdown_link(row["title"], self.root / row["path"], path.parent)
                        marker = " " + storage.id_marker("task", row["id"]) if legacy else ""
                        lines.append("- " + link + note + marker)
                    if legacy:
                        lines.append("<!-- /plan-members -->")
                    path.write_bytes(("\n".join(lines) + "\n").replace("\n", "\r\n").encode())
                current = self.plans.view(plan["id"])
                self.assertEqual([r["id"] for r in current["items"]], [task["id"], keep["id"]])
                args = dict(plan_id=plan["id"], task_id=task["id"], present=False, revision=current["revision"])
                preview = change_membership(self.root, **args)
                self.assertEqual([r["id"] for r in preview["links"]], [result["id"]])
                change_membership(self.root, **args, token=preview["token"])
                self.assertEqual([t["id"] for t in self.plans.view(plan["id"])["items"]], [keep["id"]])
                self.assertEqual([t["id"] for t in self.results.show(result["id"])["tasks"]], [keep["id"]])
                for card in (plan, result):
                    raw = (self.root / card["path"]).read_bytes()
                    self.assertIn("оставить пояснение".encode(), raw)
                    self.assertNotIn(task["id"].encode(), raw)
                    self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
                    if legacy:
                        self.assertIn(storage.id_marker("task", keep["id"]).encode(), raw)
