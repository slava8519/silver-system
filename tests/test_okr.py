from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote
import unittest

from second_brain.core import state_store, storage
from second_brain.okr.api import KeyResults
from second_brain.planning.api import Planning
from second_brain.search.api import WorkspaceQuery


class KeyResultsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.plans = Planning(self.root)
        self.results = KeyResults(self.root)
        self.area = storage.read_record(storage.create(self.root, "direction", "Работа"))["id"]

    def create(self, **options):
        return self.results.create("Время восстановления", objective="Подготовить переключение", unit="мин",
                                   direction=self.area, **options)

    def source(self, text, title="Протокол замера"):
        path = storage.create(self.root, "note", title, text, direction=self.area)
        record = storage.read_record(path)
        return {"path": path.relative_to(self.root).as_posix(), "line": record["body_start"], "quote": text}

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*.md")}

    def test_enabling_adds_one_card_without_touching_tasks_or_plans(self):
        task = self.plans.create_task("Проверить восстановление", direction=self.area)
        plans = [self.plans.create_plan(name) for name in ("Неделя", "Запуск")]
        for plan in plans:
            self.plans.add_task(plan["id"], task["id"])
        before = self.snapshot()
        self.assertEqual(self.results.list(), [])
        self.assertFalse((self.root / "Plans/OKR").exists())
        result = self.create(target="15,00", task_ids=[task["id"]], request_id="first")
        self.assertIsNone(result["measurement"])
        self.assertEqual(result["history"], [])
        self.assertEqual((result["target"], result["unit"]), ("15", "мин"))
        self.assertEqual(result["tasks"], [{k: task[k] for k in ("id", "title", "path")}])
        after = self.snapshot()
        self.assertEqual(set(after) - set(before), {Path(result["path"])})
        self.assertTrue(all(after[p] == content for p, content in before.items()))
        self.assertEqual({p["id"] for p in self.plans.plans()}, {p["id"] for p in plans})
        md = unquote((self.root / result["path"]).read_text())
        self.assertIn("../../" + task["path"], md)
        self.assertNotIn("<!-- task-id:", md)
        from second_brain.core import state_store
        state = state_store.read_state(self.root, "key_result", result["id"])
        self.assertEqual([m["id"] for m in state["members"]], [task["id"]])
        for plan in plans:
            self.assertEqual(self.plans.view(plan["id"])["items"][0]["id"], result["tasks"][0]["id"])
        self.assertEqual(self.results.list(self.area)[0]["id"], result["id"])
        self.assertNotIn("history", self.results.list()[0])
        self.assertNotIn("tasks", self.results.list()[0])
        self.assertEqual(self.results.list("another-direction"), [])

    def test_owner_clears_and_revises_the_optional_target_without_affecting_measurements(self):
        result = self.create(target=15)
        proof = self.source("2026-11-22. Время — 18 мин.")
        measured = self.results.measure(result["id"], value=18, date="2026-11-22",
                                        source=proof, revision=result["revision"])
        path = self.root / result["path"]
        original = path.read_text()
        for scalar in ("", "null", "~  # снято", '""', "''", "# до уточнения"):
            with self.subTest(scalar=scalar):
                path.write_text(original.replace('target: "15"', "target: " + scalar))
                summary, = self.results.list()
                self.assertIsNone(summary["target"])
                self.assertIsNone(summary["targetLine"])
                self.assertEqual(self.results.show(result["id"])["history"], measured["history"])
        for scalar in ("неизвестно", '"null"', "[10, 20]", "\n  - 10", "|\n  15", "10\n  20"):
            with self.subTest(scalar=scalar), self.assertRaises(ValueError):
                path.write_text(original.replace('target: "15"', "target: " + scalar))
                self.results.show(result["id"])
        path.write_text(original.replace('target: "15"', "target: 12.500 # новый ориентир"))
        revised = self.results.show(result["id"])
        self.assertEqual(revised["target"], "12.5")
        self.assertEqual(revised["history"], measured["history"])

    def test_idempotent_creation_after_rename_and_explicit_link(self):
        task = self.plans.create_task("Подготовить копию")
        result = self.create(request_id="first")
        linked = self.results.link(result["id"], task["id"], result["revision"])
        self.assertEqual(self.results.link(result["id"], task["id"], result["revision"]), linked)
        path = self.root / result["path"]
        new_name = path.rename(path.with_name("Критерий готовности.md"))
        self.assertEqual(self.root / self.create(request_id="first")["path"], new_name)
        with self.assertRaises(storage.ConflictError):
            self.create(request_id="first", target=20)
        tp = self.root / task["path"]
        updated = tp.rename(tp.with_name("Подготовка копии.md"))
        self.assertEqual(self.root / self.results.show(result["id"])["tasks"][0]["path"], updated)
        updated.unlink()
        self.assertEqual(self.results.show(result["id"])["tasks"][0],
                         {"id": task["id"], "title": None, "path": None, "missing": True})

    def test_source_citation_replay_backfill_and_same_day_correction(self):
        result = self.create()
        identifier = result["id"]
        line = "2026-11-22. Результат второго замера — 18,50 мин."
        source = self.source(line)
        def write(card, value, date, source):
            return self.results.measure(identifier, value=value, date=date, source=source, revision=card["revision"])
        first = write(result, 18.5, "2026-11-22", source)
        self.assertEqual(first, write(result, "18.5000", "2026-11-22", source))
        early = write(first, 24, "2026-11-20", self.source("2026-11-20. Время — 24 мин."))
        changed = write(early, 17, "2026-11-22", self.source("2026-11-22. Уточнено — 17 мин."))
        self.assertEqual(changed["measurement"]["value"], "17")
        self.assertEqual([(h["date"], h["value"]) for h in changed["history"]],
                         [("2026-11-20", "24"), ("2026-11-22", "18.5"), ("2026-11-22", "17")])
        md = (self.root / changed["path"]).read_text()
        self.assertNotIn("<!-- okr-source:", md)
        stored = state_store.read_state(self.root, "key_result", identifier)["measurements"]
        self.assertEqual([(m["date"], m["value"]) for m in stored],
                         [("2026-11-22", "18.5"), ("2026-11-20", "24"), ("2026-11-22", "17")])
        proof = first["measurement"]["source"]
        self.assertEqual((proof["quote"], proof["line"], proof["path"]), (line, source["line"], source["path"]))
        path = self.root / source["path"]
        path.write_text(path.read_text().replace(line, "Дополнение.\n" + line))
        moved = path.rename(path.with_name("Исторический протокол.md"))
        _, resolved = WorkspaceQuery(self.root).open_citation(proof)
        self.assertEqual((self.root / resolved["path"], resolved["start"]), (moved, source["line"] + 1))
        current = self.results.show(identifier)["history"][1]["source"]
        self.assertEqual((self.root / current["path"], current["line"]), (moved, source["line"] + 1))
        moved.write_text(moved.read_text().replace("18,50", "18,75"))
        with self.assertRaises(storage.ConflictError):
            WorkspaceQuery(self.root).open_citation(proof)
        historical = self.results.show(identifier)["history"][1]
        self.assertEqual(historical["value"], "18.5")
        self.assertEqual(historical["source"], {**proof, "unavailable": True})

    def test_unsupported_value_date_and_invalid_source_fail_without_writes(self):
        result = self.create()
        source = self.source("2026-11-22. Было 118 мин. Отдельно зафиксированы 18 с и −8 мин.")
        expected = self.snapshot()
        for value, date, proof in [
            (18, "2026-11-22", source), (8, "2026-11-22", source),
            (-8, "2026-11-20", source), (-8, None, source), (-8, "2026-02-30", source),
            ("NaN", "2026-11-22", source), (True, "2026-11-22", source),
            (-8, "2026-11-22", None), (-8, "2026-11-22", {**source, "quote": "Время — −8 мин."}),
            (-8, "2026-11-22", {**source, "path": "Notes/../Plans/OKR/.."}),
        ]:
            with self.subTest(value=value, date=date, source=proof), self.assertRaises(ValueError):
                self.results.measure(result["id"], value=value, date=date, source=proof, revision=result["revision"])
            self.assertEqual(self.snapshot(), expected)
        zero = self.source("Измерение шума — 0 мин.")
        self.assertEqual(self.results.measure(result["id"], value="0,00", date="2026-11-20",
                                             source=zero, revision=result["revision"])["measurement"]["value"], "0")

    def test_complete_quantity_respects_case_grouping_sign_and_date_even_with_a_short_quote(self):
        result = self.results.create("Мощность", objective="Проверить питание", unit="мВт", direction=self.area)
        def measure(value, text, quote=None):
            source = self.source(text)
            if quote is not None:
                source["quote"] = quote
            return self.results.measure(result["id"], value=value, date="2026-11-22",
                                        source=source, revision=result["revision"])
        for value, text, quote in [
            ("18", "22 ноября 2026. Измерено 18 МВт.", None),
            ("18", "21 ноября 2026. Измерено 18 мВт.", "18 мВт"),
            ("18", "21.11.2026. Измерено 18 мВт.", "18 мВт"),
            ("18", "2026-11-21. Измерено 18 мВт.", "18 мВт"),
            ("18", "Измерено −18 мВт.", "18 мВт"),
            ("18", "Измерено 118 мВт.", "18 мВт"),
            ("200", "Измерено 1 200 мВт.", "200 мВт"),
            ("22", "В таблице 2026-11-22 мВт.", "22 мВт"),
        ]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                measure(value, text, quote)
        self.assertEqual(measure("1200,5", "22 ноября 2026. Измерено 1 200,50 мВт.")["measurement"]["value"], "1200.5")

    def test_count_of_in_three_directions_records_the_numerator_with_its_source(self):
        date = "2026-11-22"
        for title, value, unit, phrase in [
            ("ИТ-проекты", 6, "прогонов", "6 из 10 успешных прогонов"),
            ("Личное", 0, "занятий", "0 из 8 запланированных занятий"),
            ("Парфюмерия", 1200, "образцов", "1\u202f200 из 2 500 новых контрольных образцов"),
        ]:
            with self.subTest(title=title):
                area = storage.read_record(storage.create(self.root, "direction", title))["id"]
                kr = self.results.create("Количество", objective="Достичь порога", unit=unit, direction=area)
                source = self.source(f"{date}. Подтверждены {phrase}.", title=title)
                observed = self.results.measure(kr["id"], value=value, date=date, source={**source,"quote":phrase},
                                                revision=kr["revision"])
                self.assertEqual(observed["measurement"]["value"], str(value))
                self.assertEqual(self.results.show(kr["id"])["history"][0]["source"]["quote"], phrase)

    def test_count_requires_a_whole_unsigned_pair_and_unit_in_the_same_excerpt(self):
        kr = self.results.create("Прогоны", objective="Проверить сезон", unit="прогонов", direction=self.area)
        def measure(value, text, quote):
            source = self.source(text)
            return self.results.measure(kr["id"], value=value, date="2026-11-22", source={**source,"quote":quote},
                                        revision=kr["revision"])
        for value, text, quote in [
            (6, "6 из 10 успешных прогонов", "6 из 10"),
            (6, "16 из 20 прогонов", "6 из 20 прогонов"),
            (10, "6 из 10 прогонов", "10 прогонов"),
            (10, "6 ИЗ 10 прогонов", "6 ИЗ 10 прогонов"),
            (6, "−6 из 10 прогонов", "6 из 10 прогонов"),
            (6, "+6 из 10 прогонов", "6 из 10 прогонов"),
            (6, "1,6 из 10 прогонов", "6 из 10 прогонов"),
            (6, "3/6 из 10 прогонов", "6 из 10 прогонов"),
            (6, "12:06 из 10 прогонов", "06 из 10 прогонов"),
            (22, "2026-11-22 из 30 прогонов", "22 из 30 прогонов"),
            (6, "2026-11-21. 6 из 10 прогонов", "6 из 10 прогонов"),
            (600, "−1 600 из 2 000 прогонов", "600 из 2 000 прогонов"),
            (200, "6 из 1 200 прогонов", "200 прогонов"),
            (1200, "6 из 1 200 прогонов", "1 200 прогонов"),
            (6, "6 из −10 прогонов", "6 из −10 прогонов"),
            (6, "6 из 10.5 прогонов", "6 из 10.5 прогонов"),
            (6, "6 из 10 прогонов/нед.", "6 из 10 прогонов"),
            (6, "6 из 10 Прогонов", "6 из 10 Прогонов"),
            (16, "16 из 10 прогонов", "16 из 10 прогонов"),
        ]:
            with self.subTest(value=value, text=text, quote=quote), self.assertRaises(ValueError):
                measure(value, text, quote)
        self.assertIsNone(self.results.show(kr["id"])["measurement"])
        with_words = measure(6, "6 из 10 команд провели серию прогонов", "6 из 10 команд провели серию прогонов")
        self.assertEqual(with_words["measurement"]["value"], "6")
        two_counts = self.source("2026-11-22. 6 из 10 прогонов и 8 из 10 прогонов.")
        with self.assertRaises(ValueError):
            self.results.measure(kr["id"], value=8, date="2026-11-22", source=two_counts,
                                 literal_span=[12, 25], revision=with_words["revision"])
        text = "Первая группа — 6 из 10 прогонов. Вторая группа провела 10 прогонов."
        saved = self.results.measure(kr["id"], value=10, date="2026-11-22",
                                     source={**self.source(text), "quote": "Вторая группа провела 10 прогонов"},
                                     revision=with_words["revision"])
        self.assertEqual(saved["measurement"]["value"], "10")

    def test_multiple_dates_require_literal_date_and_span_disambiguation(self):
        for unit, first, second in (("мин", "3 мин", "9 мин"), ("проб", "3 из 10 проб", "9 из 10 проб")):
            with self.subTest(unit=unit):
                kr = self.results.create("Замер", objective="Проверить", direction=self.area, unit=unit)
                line = f"2026-11-21 — {first}. 2026-11-22 — {second}."
                report = self.source(line)
                span_first = [line.index(first), line.index(first) + len(first)]
                span_second = [line.index(second), line.index(second) + len(second)]
                def measure(value, excerpt, *, span=None, revision=None):
                    return self.results.measure(kr["id"], value=value, date="2026-11-22",
                                                source={**report, "quote": excerpt},
                                                literal_span=span, revision=revision or kr["revision"])
                before = (self.root / kr["path"]).read_bytes()
                for args in ((3, f"2026-11-21 — {first}", None), (5, report["quote"], None),
                             (3, report["quote"], span_second), (3, report["quote"], [0, 4])):
                    with self.subTest(args=args), self.assertRaises(ValueError):
                        measure(args[0], args[1], span=args[2])
                self.assertEqual((self.root / kr["path"]).read_bytes(), before)
                saved = measure(9, report["quote"], span=span_second)
                self.assertEqual(saved["measurement"]["value"], "9")
                saved = self.results.measure(kr["id"], value=3, date="2026-11-21", source=report,
                                             literal_span=span_first, revision=saved["revision"])
                self.assertEqual([(r["date"], r["value"]) for r in saved["history"]],
                                 [("2026-11-21", "3"), ("2026-11-22", "9")])

    def test_concurrent_measurements_and_preserving_owner_text(self):
        result = self.create()
        path = self.root / result["path"]
        manual = (path.read_text().replace("schema_version: 1", "custom: [one, two]\nschema_version: 1")
                  + "\n## Обсуждение\nТекст владельца\n").replace("\n", "\r\n").encode()
        path.write_bytes(manual)
        proof = self.source("2026-11-22. Замеры — 2 мин и 4 мин.")
        def measure(value, revision):
            return self.results.measure(result["id"], value=value, date="2026-11-22", source=proof, revision=revision)
        with self.assertRaises(storage.ConflictError):
            measure(2, result["revision"])
        self.assertEqual(path.read_bytes(), manual)
        revision = self.results.show(result["id"])["revision"]
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(measure, v, revision) for v in (2, 4)]
        self.assertEqual(sum(isinstance(f.exception(), storage.ConflictError) for f in futures), 1)
        saved = path.read_bytes()
        self.assertEqual(saved, manual)
        # A tampered measurement value in state must still agree with the original quote.
        state_file = state_store.state_path(self.root, "key_result", result["id"])
        state_text = state_file.read_text(encoding="utf-8")
        state_file.write_text(state_text.replace('"value": "2"', '"value": "123"').replace('"value": "4"', '"value": "123"'), encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            self.results.show(result["id"])

    def test_invalid_links_and_duplicate_ids_fail_before_publishing(self):
        with self.assertRaises(FileNotFoundError):
            self.create(task_ids=["missing"])
        self.assertFalse((self.root / "Plans/OKR").exists())
        with self.assertRaises(ValueError):
            self.create(target=float("inf"))
        result = self.create()
        path = self.root / result["path"]
        path.with_name("Копия.md").write_bytes(path.read_bytes())
        with self.assertRaisesRegex(ValueError, "ID"):
            self.results.show(result["id"])
