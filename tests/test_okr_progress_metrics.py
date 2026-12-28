from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.inbox.api import Inbox
from second_brain.interfaces.cli import okr_progress_cli
from second_brain.okr.api import Progress, enrich_board, enrich_card
from second_brain.planning.api import Cycles, Gantt, refresh_planning


class WeightedProgressMetrics(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Synthetic")
        self.service = Progress(self.root)
        self.results = self.service.results
        self.planning = self.service.planning
        self.area = storage.read_record(storage.create(self.root, "direction", "Лаборатория"))["id"]
        self.plan = self.planning.create_plan("Квартал")["id"]
        self.goal = self.results.create_objective("Подготовить серию", plan_id=self.plan, direction=self.area)["id"]
        self.parser = argparse.ArgumentParser()
        okr_progress_cli.add_commands(self.parser.add_subparsers(dest="command"))

    def cli(self, *words: str):
        return okr_progress_cli.run(self.root, self.parser.parse_args(words))

    def create_result(self, tasks, title="Погрешность", goal=None, *, unit=None, target=None):
        return self.results.create(title, objective_id=goal or self.goal, unit=unit, target=target,
                                   task_ids=[t["id"] for t in tasks])

    def task(self, title):
        return self.planning.create_task(title, direction=self.area)

    def weight(self, kr, value, task=None):
        return self.service.set_weight(kr["id"], weight=value, task_id=task["id"] if task else None,
                                       revision=self.results.show(kr["id"])["revision"])

    def reading(self, task, value, *, kind="fact", date="2026-11-23"):
        return self.service.set_readiness(task["id"], value=value, date=date, kind=kind, actor="manual",
                                          reason="Сверка владельца в лаборатории",
                                          revision=self.planning.task(task["id"])["revision"])

    def test_old_snapshot_derives_contributions_only_from_its_frozen_readings(self):
        task = self.task("Контроль")
        kr = self.create_result([task])
        self.weight(kr, 1, task)
        self.weight(kr, 1)
        self.reading(task, 40)

        def previous_format(root, view, structure):
            enrich_board(root, view, structure)
            for goal in structure["objectives"]:
                goal["progress"].pop("contributions")
                for result in goal["results"]:
                    result["progress"].pop("contributions")

        with patch("second_brain.okr.okr_progress.enrich_board", previous_format):
            cycles = Cycles(self.root)
            closed = cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        path = self.root / closed["path"]
        original = path.read_bytes()
        self.reading(task, 90, date="2026-11-24")
        goal, = self.results.board(self.plan)["objectives"]
        self.assertEqual(goal["progress"]["contributions"], {kr["id"]: "40"})
        self.assertEqual(goal["results"][0]["progress"]["contributions"], {task["id"]: "40"})
        self.assertEqual(path.read_bytes(), original)

    def test_incomplete_inputs_do_not_fabricate_zero_and_invalid_weights_do_not_write(self):
        first, second = self.task("Первый"), self.task("Второй")
        kr = self.create_result([first, second])
        row = self.results.board(self.plan)["objectives"][0]["results"][0]
        self.assertEqual(row["progress"]["missingWeights"], [first["id"], second["id"]])
        self.assertEqual(row["progress"]["missingValues"], [first["id"], second["id"]])
        self.assertIsNone(row["progress"]["value"])
        self.weight(kr, ".4", first)
        self.weight(kr, ".3", second)
        self.reading(first, 0)
        self.reading(second, 0)
        incomplete = self.cli("okr-progress", self.plan, "--result", kr["id"])["progress"]
        self.assertEqual((incomplete["value"], incomplete["weightSum"]), (None, "0.7"))
        path = self.root / kr["path"]
        before = path.read_bytes()
        for invalid in ("0.61", -1, 2, "nan"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.weight(kr, invalid, second)
        self.assertEqual(before, path.read_bytes())
        self.weight(kr, ".6", second)
        self.weight(kr, 1)
        self.assertEqual(self.results.board(self.plan)["progress"]["value"], "0")
        self.weight(kr, None, second)
        self.assertIsNone(self.results.board(self.plan)["progress"]["value"])
        sibling = self.create_result([], "Другая серия")
        with self.assertRaisesRegex(ValueError, "Сумма весов"):
            self.weight(sibling, ".01")
        self.assertIsNone(self.results.board(self.plan)["progress"]["value"])
        self.weight(sibling, 0)
        self.weight(kr, ".6", second)
        self.assertEqual(self.results.board(self.plan)["progress"]["value"], "0")
        with self.assertRaisesRegex(ValueError, "свяжите"):
            self.weight(sibling, 1, second)

    def test_explicit_owner_basis_protected_history_quote_and_stale_revision(self):
        task = self.task("Приёмка")
        quote = "2026-11-23. Подтверждена готовность 30%."
        path = storage.create(self.root, "note", "Осмотр", quote, direction=self.area)
        ref = {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"]}
        args = {"value": 30, "date": "2026-11-23", "kind": "fact", "actor": "ai",
                "revision": task["revision"], "source": ref}
        with self.assertRaisesRegex(ValueError, "источник"):
            self.service.set_readiness(task["id"], **{**args, "source": None})
        with self.assertRaisesRegex(ValueError, "цитате"):
            self.service.set_readiness(task["id"], **{**args, "value": 50})
        first = self.service.set_readiness(task["id"], **args)
        self.assertEqual(self.service.set_readiness(task["id"], **args)["revision"], first["revision"])
        self.assertIn("href", first["readiness"]["source"])
        with self.assertRaises(storage.ConflictError):
            self.service.set_readiness(task["id"], **{**args, "kind": "estimate", "revision": first["revision"]})
        manual = self.reading(task, 50, kind="estimate")
        with self.assertRaises(storage.ConflictError):
            self.service.set_readiness(task["id"], **{**args, "revision": manual["revision"]})
        with self.assertRaises(storage.ConflictError):
            self.service.set_readiness(task["id"], value=60, date="2026-11-24", kind="fact", actor="manual",
                                       reason="Новое подтверждение", revision=first["revision"])
        self.reading(task, 20, date="2026-11-21")
        check = self.service.readiness(task["id"], limit=2)
        self.assertEqual(check["readiness"]["value"], "50")
        self.assertEqual([r["value"] for r in check["items"]], ["50", "30"])
        self.assertEqual(check["total"], 3)
        self.assertTrue(check["truncated"])
        path.rename(path.with_name("Переименованный осмотр.md"))
        history = self.service.readiness(task["id"])
        self.assertIn("Переименованный", history["items"][1]["source"]["path"])
        path.with_name("Переименованный осмотр.md").write_text(
            path.with_name("Переименованный осмотр.md").read_text().replace("готовность 30%", "другая величина"))
        self.assertTrue(self.service.readiness(task["id"])["items"][1]["source"]["unavailable"])
        self.assertEqual(self.cli("task-readiness", task["id"], "--limit", "1", "--offset", "2")["items"][0]["value"],
                         "20")

    def archived(self, text):
        relative = "Inbox/Заметки встречи.txt"
        (self.root / relative).write_text(text, encoding="utf-8")
        inbox = Inbox(self.root)
        first = text.splitlines()[0]
        return inbox.process({"path": relative, "revision": inbox.preview(relative)["revision"],
                              "person": {"name": "Анна", "new": True},
                              "facts": [{"kind": "observation", "direction": self.area, "visibility": "shared",
                                         "line": 1, "text": first}]})["source"]

    def test_archived_readiness_rollup_event_and_frozen_evidence(self):
        first, second = self.task("Освещение"), self.task("Звук")
        result = self.create_result([first, second])
        self.weight(result, 1)
        for task in (first, second):
            self.weight(result, ".5", task)
        day = "2026-11-23"
        first_line = f"{day}. Анна проверила три сцены из четырёх."
        second_line = f"{day}. Звук готов на 35%."
        original = self.archived(f"{first_line}\n{second_line} Соседнее замечание.\n")
        for task, value, kind, line, quote in ((first, 75, "estimate", 1, first_line),
                                              (second, 35, "fact", 2, second_line)):
            args = dict(value=value, kind=kind, date=day, actor="ai", revision=task["revision"],
                        reason="Результат проверки сцены.", source={**original, "line": line, "quote": quote})
            saved = self.service.set_readiness(task["id"], **args)
            self.assertEqual(self.service.set_readiness(task["id"], **args)["revision"], saved["revision"])
            reopened = self.service.readiness(task["id"])
            source = reopened["readiness"]["source"]
            self.assertEqual(reopened["items"][0]["source"], source)
            self.assertEqual(source["quote"], quote)
            self.assertEqual(source["href"], f'/original/{original["id"]}?start={line}')
            self.assertNotIn("Соседнее замечание", str(reopened))
        from second_brain.core import originals
        with patch.object(originals, "original_text", wraps=originals.original_text) as read:
            board = self.results.board(self.plan)
            self.assertEqual(read.call_count, 1)
        self.assertEqual(board["progress"]["value"], "55")
        self.assertTrue(board["progress"]["hasEstimates"])
        self.assertEqual(board["objectives"][0]["results"][0]["progress"]["value"], "55")
        refreshed = refresh_planning(self.root)
        self.assertEqual((refreshed["issues"], refreshed["eventsAdded"]), ([], 1))
        gantt = Gantt(self.root)
        self.assertEqual(gantt.detail(first["id"])["latest"], [])
        event, = gantt.detail(second["id"])["latest"]
        self.assertEqual(event["sources"][0], gantt.detail(second["id"])["readiness"]["source"])
        self.assertEqual(refresh_planning(self.root)["changed"], 0)
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        self.reading(first, 85, date="2026-11-24")
        frozen = gantt.view(self.plan)
        reading = next(t["readiness"] for t in frozen["items"] if t["id"] == first["id"])
        self.assertEqual((reading["value"], reading["source"]["quote"]), ("75", first_line))
        self.assertEqual(frozen["progress"]["value"], "55")

    def test_task_fact_selects_the_dated_percentage_or_count_before_writing(self):
        for first, second, use_count in (("30%", "90%", False), ("3 из 10", "9 из 10", True)):
            task = self.task("Проверка " + first)
            line = f"2026-11-21 — {first}. 2026-11-22 — {second}."
            original = self.archived(line)
            spans = {"2026-11-21": [line.index(first), line.index(first) + len(first)],
                     "2026-11-22": [line.index(second), line.index(second) + len(second)]}
            for day, fraction, wrong, other in (("2026-11-21", 3, 9, "2026-11-22"), ("2026-11-22", 9, 3, "2026-11-21")):
                rev = self.planning.task(task["id"])["revision"]
                bad_quote = {**original, "line": 1, "quote": f"{other} — {second if day == '2026-11-21' else first}"}
                full_ref = {**original, "line": 1, "literal_span": spans[day]}
                args = dict(kind="fact", date=day, actor="ai", revision=rev)
                for src, val in ((bad_quote, fraction), ({**original, "line": 1, "literal_span": spans[other]}, fraction), (full_ref, wrong)):
                    with self.assertRaises(ValueError):
                        self.service.set_readiness(task["id"], **args, source=src, value=val * 10, count=[val, 10] if use_count else None)
                self.assertEqual(self.planning.task(task["id"])["revision"], rev)
                row = self.service.set_readiness(task["id"], **args, source=full_ref, value=fraction * 10, count=[fraction, 10] if use_count else None)
                self.assertEqual(row["readiness"]["value"], str(fraction * 10))

    def test_archived_fact_checks_full_line_revision_path_and_unchanged_card(self):
        task = self.task("Проверка")
        original = self.archived("Встреча с Анной.\n2026-11-23. Готовность 30%.\n")
        args = dict(value=30, kind="fact", date="2026-11-23", actor="ai", revision=task["revision"])
        reference = {**original, "line": 2, "quote": "Готовность 30%."}
        mismatches = [({"value": 75}, reference), ({"date": "2026-11-22"}, reference),
                      ({}, {**reference, "ref": "0" * 64}), ({}, {**reference, "id": "0" * 64}),
                      ({}, {**reference, "quote": "90%"}), ({}, {**reference, "line": 3}),
                      ({}, {**reference, "path": original["path"][:-4] + ".md"}),
                      ({}, {**reference, "path": "Sources/Originals/../Processed/не источник.md"}),
                      ({}, {**reference, "path": original["path"][:-4] + ".pdf"})]
        for updates, source in mismatches:
            with self.subTest(updates=updates, source=source), self.assertRaises(ValueError):
                self.service.set_readiness(task["id"], **{**args, **updates}, source=source)
        self.assertEqual(self.service.readiness(task["id"])["revision"], task["revision"])
        saved = self.service.set_readiness(task["id"], **args, source=reference)
        (self.root / original["path"]).write_text("Другая встреча.\n2026-11-23. Готовность 30%.\n")
        self.assertTrue(self.service.readiness(task["id"])["readiness"]["source"]["unavailable"])
        with self.assertRaises(storage.ConflictError):
            self.service.set_readiness(task["id"], **args, source=reference)
        self.assertEqual(self.service.readiness(task["id"])["revision"], saved["revision"])

    def test_parallel_writers_respect_sibling_weights_and_owner_task_revision(self):
        a, b = self.create_result([], "Одна серия"), self.create_result([], "Другая серия")
        task = self.task("Испытание")
        def race(entries, operation):
            barrier = threading.Barrier(len(entries))
            def work(entry):
                barrier.wait(timeout=3)
                try:
                    operation(entry)
                    return "saved"
                except ValueError as error:
                    return str(error)
            with ThreadPoolExecutor(max_workers=len(entries)) as pool:
                return list(pool.map(work, entries))
        answers = race([a, b], lambda kr: self.service.set_weight(kr["id"], weight=".7", revision=kr["revision"]))
        self.assertEqual(answers.count("saved"), 1)
        self.assertTrue(any("Сумма весов" in s for s in answers))
        answers = race([30, 50], lambda v: self.service.set_readiness(
            task["id"], value=v, date="2026-11-23", kind="estimate", revision=task["revision"],
            actor="manual", reason="Проверка владельца"))
        self.assertEqual(answers.count("saved"), 1)
        self.assertTrue(any("изменилась" in s for s in answers))
        self.assertEqual(self.service.readiness(task["id"])["total"], 1)

    def test_cli_weight_revision_manual_updates_and_compact_drilldown(self):
        a, b = self.task("Вода"), self.task("Глина")
        kr = self.create_result([a, b])
        cmd = ("okr-weight", kr["id"], "--task", a["id"])
        first = self.cli(*cmd, "--value", ".4", "--revision", kr["revision"])
        with self.assertRaises(storage.ConflictError):
            self.cli(*cmd, "--value", ".25", "--revision", kr["revision"])
        self.cli(*cmd, "--clear", "--revision", first["revision"])
        self.cli("task-readiness", b["id"], "--date", "2026-11-24", "--kind", "estimate", "--value", "12,5",
                 "--actor", "manual", "--reason", "Проверка опытного образца", "--revision", b["revision"])
        page = self.cli("okr-progress", self.plan, "--result", kr["id"], "--limit", "1", "--offset", "1")
        self.assertEqual((page["total"], len(page["items"])), (2, 1))
        self.assertEqual(page["items"][0]["readiness"]["value"], "12.5")
        self.assertEqual(page["progress"]["missingWeightCount"], 2)
        self.assertNotIn("missingWeights", page["progress"])
        with self.assertRaises(ValueError):
            self.cli("task-readiness", a["id"], "--reason", "Нет величины")

    def test_metric_kr_disables_work_estimate_fallback_and_preserves_child_value(self):
        task = self.task("Сборка стенда")
        kr = self.create_result([task], title="Пропускная способность", unit="%", target="90")
        self.weight(kr, 1, task)
        self.weight(kr, 1)
        self.reading(task, 75, kind="estimate")
        board = self.results.board(self.plan)
        row = board["objectives"][0]["results"][0]
        self.assertIsNone(row["progress"]["value"])
        self.assertEqual(row["progress"]["status"], "incomplete")
        self.assertFalse(row["progress"]["hasEstimates"])
        self.assertEqual(row["progress"]["readinessBasis"], "metricPlanned")
        self.assertEqual(row["progress"]["childValue"], "75")
        self.assertTrue(row["progress"]["childHasEstimates"])
        self.assertIsNone(board["progress"]["value"])


if __name__ == "__main__":
    unittest.main()
