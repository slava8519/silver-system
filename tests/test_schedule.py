from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import storage
from second_brain.planning.api import Deadlines, Gantt, GanttFeedback, Planning, Schedule
from second_brain.vault.api import check_vault


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.planning = Planning(self.root)
        self.schedule = Schedule(self.root)
        self.task = self.planning.create_task("Выполнить сверку", due="2020-04-24")
        self.identifier = self.task["id"]
        self.path = self.root / self.task["path"]
        self.plans = [self.planning.create_plan(title) for title in ("Проект", "Неделя")]
        for p in self.plans:
            self.planning.add_task(p["id"], self.identifier)

    def put(self, field, value, **options):
        options = {"actor": "manual", **options}
        preview = self.schedule.preview(self.identifier, field, value, **options)
        return self.schedule.apply(self.identifier, field, value, preview["revision"], **options)

    def test_fields_are_independent_and_shared_by_two_unchanged_plans(self):
        files = [(self.root / p["path"]).read_bytes() for p in self.plans]
        initial = self.path.read_bytes()
        preview = self.schedule.preview(self.identifier, "forecast", "2020-04-28", actor="ai")
        self.assertEqual(self.path.read_bytes(), initial)
        self.assertEqual((preview["due"], preview["before"], preview["completed"]), ("2020-04-24", None, None))
        self.assertEqual(set(p["id"] for p in preview["plans"]), set(p["id"] for p in self.plans))
        self.put("forecast", "2020-04-28", actor="ai")
        self.put("forecast", "2020-04-27", reason="Проверку перенесли на понедельник")
        self.put("completed", "2020-04-26", reason="Владелец подтвердил проверку")
        self.assertEqual([c["field"] for c in self.schedule.history(self.identifier)], ["forecast", "forecast", "completed"])
        for p, original in zip(self.plans, files):
            row, = self.planning.view(p["id"])["items"]
            self.assertEqual((row["due"], row["forecast"], row["completed"]),
                             ("2020-04-24", "2020-04-27", "2020-04-26"))
            self.assertEqual((self.root / p["path"]).read_bytes(), original)
            for field in ("due", "forecast", "completed"):
                self.assertTrue(self.path.read_text().splitlines()[row[field + "Line"] - 1].startswith(field + ":"))
        deadline = Deadlines(self.root)
        receipt = deadline.preview(self.identifier, "2020-04-30")
        deadline.apply(self.identifier, "2020-04-30", receipt["revision"])
        self.put("forecast", None)
        self.assertEqual(self.planning.task(self.identifier)["completed"], "2020-04-26")
        self.put("completed", None, reason="Исправлена ошибочная отметка")
        self.assertEqual(self.planning.task(self.identifier)["due"], "2020-04-30")

    def test_forecast_uses_date_basis_and_literal_dates_independently_of_prose(self) -> None:
        lines = [
            "2020-04-15. Прогноз сдачи 25 апреля 2020, согласованный срок 2020-04-24.",
            "Прогноз 25 апреля 2021.",
            "Прогноз сдачи 2020-04-25 отменён.",
            "Письмо от 2020-04-25.",
        ]
        note = storage.create(self.root, "note", "Ожидаемая дата", "\n".join(lines))
        first = storage.read_record(note)["body_start"]
        refs = [dict(path=note.relative_to(self.root).as_posix(), line=first + i) for i in range(len(lines))]
        target = "2020-04-25"
        for day, sources, basis in [
            ("2020-04-30", [refs[0]], None),
            (target, [dict(refs[1], quote="Прогноз 25 апреля")], None),
            (target, [refs[0]], {"expression": "2020-04-24", "source": 0}),
            ("2020-04-24", [refs[0]], {"expression": "25 апреля 2020", "source": 0}),
            (target, [refs[0]], {"expression": "25 апреля 2020", "source": 0, "span": [0, 10]}),
        ]:
            with self.subTest(day=day, sources=sources, basis=basis), self.assertRaises(ValueError):
                self.put("forecast", day, actor="ai", sources=sources, date_basis=basis)
        self.assertEqual(self.schedule.history(self.identifier), [])
        result = self.put("forecast", target, actor="ai", sources=[refs[0]],
                          date_basis={"expression": "25 апреля 2020", "source": 0})
        self.assertEqual((result["due"], result["forecast"], result["completed"]), ("2020-04-24", target, None))
        neutral = self.put("forecast", target, actor="ai", sources=[refs[2]])
        self.assertEqual(neutral["forecast"], target)
        calculated = self.put("forecast", "2020-04-26", actor="ai", reason="На контроль нужен ещё один день.")
        self.assertEqual(calculated["change"]["sources"], [])

    def test_clipped_dates_and_missing_citations_cannot_confirm_completion(self) -> None:
        cases = (
            ("120.04.2025. Проверка завершена.", "20.04.2025", "2025-04-20",
             {"expression": "20.04.2025", "source": 0}),
            ("Код 12025-04-20. Проверка завершена.", "2025-04-20", "2025-04-20",
             {"expression": "2025-04-20", "source": 0}),
            ("Версия 2020-04-25. Проверка завершена.", "Версия 2020-04-25", "2020-04-25",
             {"expression": "2020-04-25", "source": 0}),
            ("2020-04-25. Проверка завершена.", "Проверка завершена.", "2020-04-25", None),
        )
        for full, quote, day, basis in cases:
            with self.subTest(full=full):
                path = storage.create(self.root, "note", quote, full)
                source = dict(path=path.relative_to(self.root).as_posix(), line=storage.read_record(path)["body_start"],
                              quote=quote)
                with self.assertRaises(ValueError):
                    self.put("completed", day, actor="ai", sources=[source], date_basis=basis)
        self.assertEqual(self.schedule.history(self.identifier), [])
        ok_path = storage.create(self.root, "note", "С остатком", "2020-04-25. Проверка завершена. Осталось ещё три.")
        ok_src = dict(path=ok_path.relative_to(self.root).as_posix(), line=storage.read_record(ok_path)["body_start"],
                      quote="2020-04-25. Проверка завершена.")
        saved = self.put("completed", "2020-04-25", actor="ai", sources=[ok_src])
        self.assertEqual(saved["completed"], "2020-04-25")

    def test_completion_requires_a_result_and_can_be_earlier_than_planned(self):
        gantt = Gantt(self.root)
        gantt.edit({"id": self.identifier, "revision": self.planning.task(self.identifier)["revision"],
                    "actor": "manual", "field": "start", "value": "2020-04-23"})
        for options in ({"actor": "manual"}, {"actor": "ai", "reason": "Возможно готово"},
                        {"actor": "ai", "owner_confirmed": True}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.put("completed", "2020-04-22", **options)
        future = (date.today() + timedelta(days=1)).isoformat()
        with self.assertRaises(ValueError):
            self.put("completed", future, reason="Планируем закончить завтра")
        verified = self.put("completed", "2020-04-22", actor="ai", reason="Владелец сообщил, что работа завершена",
                            owner_confirmed=True)
        self.assertTrue(verified["change"]["ownerConfirmed"])
        self.assertEqual(verified["change"]["actor"], "ai")
        self.assertEqual(self.put("forecast", future)["completed"], "2020-04-22")
        with self.assertRaises(ValueError):
            self.put("forecast", "2030-02-31")
        for field in ({}, [], None, "due"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.schedule.preview(self.identifier, field, None, actor="manual")

    def test_clear_completed_requires_verified_source_or_owner_confirmation(self):
        self.put("completed", "2020-04-26", actor="ai", reason="Владелец подтвердил", owner_confirmed=True)
        good = "Возможно, факт завершения задачи отозван?"
        note = storage.create(self.root, "note", "Сверка завершения",
                              "На встрече обсуждали календарь отпусков.\n" + good)
        first = storage.read_record(note)["body_start"]
        before = self.path.read_bytes()
        ref = {"path": note.relative_to(self.root).as_posix(), "line": first}
        for opts in ({"actor": "ai"}, {"actor": "ai", "reason": "Без источника"},
                     {"actor": "ai", "sources": [{**ref, "quote": "несуществующая цитата"}]}):
            with self.assertRaises(ValueError):
                self.schedule.preview(self.identifier, "completed", None, **opts)
        self.assertEqual(self.path.read_bytes(), before)
        options = {"actor": "ai", "sources": [{**ref, "line": first + 1}]}
        result = self.put("completed", None, **options)
        self.assertIsNone(result["completed"])
        self.assertEqual(result["change"]["sources"][0]["quote"], good)
        repeat = self.schedule.apply(self.identifier, "completed", None, result["revision"], **options)
        self.assertTrue(repeat["replayed"])
        self.assertEqual(len(self.schedule.history(self.identifier)), 2)

    def test_verified_evidence_is_bound_to_preview_and_survives_file_rename(self):
        quote = "Работа завершена 21 апреля 2020 года."
        note = storage.create(self.root, "note", "Результат сверки", quote)
        line = note.read_text().splitlines().index(quote) + 1
        source = {"path": note.relative_to(self.root).as_posix(), "line": line, "quote": quote}
        args = dict(actor="ai", sources=[source])
        preview = self.schedule.preview(self.identifier, "completed", "2020-04-21", **args)
        original = note.read_bytes()
        note.write_text(note.read_text().replace(quote, "Результат неизвестен."))
        with self.assertRaises(storage.ConflictError):
            self.schedule.apply(self.identifier, "completed", "2020-04-21", preview["revision"], **args)
        note.unlink()
        with self.assertRaises(storage.ConflictError):
            self.schedule.apply(self.identifier, "completed", "2020-04-21", preview["revision"], **args)
        self.assertIsNone(self.planning.task(self.identifier)["completed"])
        note.write_bytes(original)
        saved = self.schedule.apply(self.identifier, "completed", "2020-04-21", preview["revision"], **args)
        ref, = saved["change"]["sources"]
        self.assertIn(ref["id"], ref["href"])
        self.assertIn(ref["ref"], ref["href"])
        moved = note.rename(note.with_name("Другое имя.md"))
        replay = self.schedule.apply(self.identifier, "completed", "2020-04-21", preview["revision"], **args)
        self.assertTrue(replay["replayed"])
        def displayed():
            cli_source, = self.schedule.history(self.identifier)[0]["sources"]
            gantt_source, = Gantt(self.root).detail(self.identifier)["scheduleHistory"][0]["sources"]
            self.assertEqual(cli_source, gantt_source)
            return cli_source

        self.assertEqual(displayed()["path"], moved.relative_to(self.root).as_posix())
        self.assertEqual(check_vault(self.root)["issues"]["total"], 0)
        moved.write_bytes(original.replace(quote.encode(), "Результат неизвестен.".encode()))
        source = displayed()
        self.assertTrue(source["unavailable"])
        self.assertEqual(source["quote"], quote)
        self.assertNotIn("href", source)
        issue, = check_vault(self.root)["issues"]["items"]
        self.assertEqual((issue["code"], issue["path"], issue["line"]),
                         ("completion.source_unavailable", self.task["path"], saved["change"]["line"]))
        moved.write_bytes(original)
        self.assertFalse(displayed().get("unavailable"))
        self.assertEqual(check_vault(self.root)["issues"]["total"], 0)

    def test_returning_to_a_reviewed_deadline_keeps_both_changes_pending(self):
        feedback = GanttFeedback(self.root)
        deadlines = Deadlines(self.root)
        def pending():
            return list(feedback.pending(self.plans[0]["id"]))
        initial, = pending()
        feedback.acknowledge(self.identifier, initial["token"])
        self.assertEqual(pending(), [])
        for value in ("2020-04-25", "2020-04-24"):
            change = deadlines.preview(self.identifier, value)
            deadlines.apply(self.identifier, value, change["revision"])
        current, = pending()
        self.assertEqual(current["dueHistoryTotal"], 2)
        self.assertEqual([item["after"] for item in deadlines.history(self.identifier)], ["2020-04-25", "2020-04-24"])
        with self.assertRaises(storage.ConflictError):
            feedback.acknowledge(self.identifier, initial["token"])
        feedback.acknowledge(self.identifier, current["token"])
        self.assertEqual(pending(), [])

    def test_completion_date_must_be_supported_by_a_checked_quote(self):
        line = "Работа завершена 21 апреля 2020 года."
        note = storage.create(self.root, "note", "Приёмка", line)
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        header = note.read_text().removesuffix(line)
        before = self.path.read_bytes()
        for text, quote, day, basis in (
            (line, line, "2020-01-01", None), (line, "21 апреля", "2019-04-21", None),
            (line, "Работа завершена", "2020-04-21", None),
            ("Срок 2020-04-20 или 2020-04-21.", None, "2020-04-20", {"expression": "2020-04-21", "source": 0}),
            ("Завершено 4 марта.", None, "2020-03-05", None),
        ):
            note.write_text(header + text)
            with self.subTest(text=text, quote=quote, day=day), self.assertRaises(ValueError):
                self.put("completed", day, actor="ai", sources=[{**source, "quote": quote or text}], date_basis=basis)
            self.assertEqual(self.path.read_bytes(), before)
        note.write_text(header + "Завершено 4 марта 2020.")
        self.assertEqual(self.put("completed", "2020-03-04", actor="ai", sources=[source])["completed"], "2020-03-04")

    def test_completion_accepts_any_phrasing_with_valid_date_and_rejects_bad_date_basis(self):
        source_file = storage.create(self.root, "note", "Протокол приёмки", "Результаты")
        header = source_file.read_bytes()
        before = self.path.read_bytes()
        day = "2020-04-21"
        future = (date.today() + timedelta(days=1)).isoformat()
        for text, excerpt, target_day, basis in (
            ("2020-04-22 — итог.", None, day, None),
            ("Проверка 21 апреля без года.", None, day, None),
            ("Срок — 2020-04-21; завершено 2020-04-22.", None, day, {"expression": "2020-04-22", "source": 0}),
            ("Проверка 2020-04-21 или 2020-04-21.", None, day, {"expression": "2020-04-21", "source": 0, "span": [0, 8]}),
            (f"{future} завершено.", None, future, None),
        ):
            source_file.write_bytes(header + b"\n" + text.encode())
            ref = {"path": source_file.relative_to(self.root).as_posix(), "line": len(source_file.read_text().splitlines()),
                   "quote": excerpt or text}
            with self.subTest(text=text, target_day=target_day), self.assertRaises(ValueError):
                self.put("completed", target_day, actor="ai", sources=[ref], date_basis=basis)
            self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.schedule.history(self.identifier), [])
        for text in (
            "2020-04-21 проверка не завершена, результат не принят.",
            "2020-04-21. Проверка пройдена без замечаний. Когда будет следующая проверка?",
            "Срок — 2020-04-21; проверка завершена 2020-04-22.",
        ):
            source_file.write_bytes(header + b"\n" + text.encode())
            ref = {"path": source_file.relative_to(self.root).as_posix(),
                   "line": len(source_file.read_text().splitlines()), "quote": text}
            with self.subTest(text=text):
                accepted = self.schedule.preview(self.identifier, "completed", day, actor="ai", sources=[ref],
                                                 date_basis={"expression": day, "source": 0})
                self.assertEqual(accepted["after"], day)

    def test_replay_after_later_change_and_conflicts(self):
        preview = self.schedule.preview(self.identifier, "forecast", "2020-04-25", actor="ai")
        for field, value, actor in (("forecast", None, "ai"), ("completed", "2020-04-25", "manual"),
                                    ("forecast", "2020-04-25", "manual")):
            with self.subTest(field=field, value=value, actor=actor), self.assertRaises(storage.ConflictError):
                self.schedule.apply(self.identifier, field, value, preview["revision"], actor=actor, reason="Иная правка")
        self.planning.add_task(self.planning.create_plan("Ещё план")["id"], self.identifier)
        with self.assertRaises(storage.ConflictError):
            self.schedule.apply(self.identifier, "forecast", "2020-04-25", preview["revision"], actor="ai")
        first = self.put("forecast", "2020-04-25", actor="ai")
        second = self.put("forecast", "2020-04-29", actor="ai")
        replay = self.schedule.apply(self.identifier, "forecast", "2020-04-25", first["revision"], actor="ai")
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["forecast"], second["forecast"])
        self.assertFalse(self.put("forecast", "2020-04-29")["changed"])
        preview = self.schedule.preview(self.identifier, "forecast", None, actor="ai")
        self.path.write_text(self.path.read_text().replace('forecast: "2020-04-29"', 'forecast: "2020-04-28"'))
        with self.assertRaises(storage.ConflictError):
            self.schedule.apply(self.identifier, "forecast", None, preview["revision"], actor="ai")
        self.assertEqual(self.planning.task(self.identifier)["forecast"], "2020-04-28")

    def test_manual_yaml_text_newlines_and_one_atomic_receipt(self):
        original = self.path.read_bytes()
        for custom in (b"forecast: [recheck]", b"forecast: |\n  on Tuesday", b"forecast:\n- a custom value"):
            bad = original.replace(b"---\n", b"---\n" + custom + b"\n", 1)
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                self.put("forecast", None)
            self.assertEqual(self.path.read_bytes(), bad)
        custom = 'forecast: "2020-04-25" # владельца\nextra: [custom]'.encode()
        raw = original.replace(b"---\n", b"---\n" + custom + b"\n", 1).replace(b"\n", b"\r\n")
        self.path.write_bytes(raw)
        preview = self.schedule.preview(self.identifier, "forecast", None, actor="manual")
        def commit():
            return self.schedule.apply(self.identifier, "forecast", None, preview["revision"], actor="manual")
        with patch("second_brain.core.storage.os.replace", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                commit()
        self.assertEqual(self.path.read_bytes(), raw)
        with ThreadPoolExecutor(2) as pool:
            results = [f.result() for f in [pool.submit(commit), pool.submit(commit)]]
        self.assertEqual(sorted(r["replayed"] for r in results), [False, True])
        saved = self.path.read_bytes()
        self.assertIn("# владельца\r\nextra: [custom]".encode(), saved)
        self.assertNotIn(b"\n", saved.replace(b"\r\n", b""))
        entry, = self.schedule.history(self.identifier)
        self.assertEqual((entry["before"], entry["after"], entry["line"]), ("2020-04-25", None, 0))
        self.assertNotIn(b"<!-- brain-schedule:", saved)
        from second_brain.core import state_store
        state_entry, = state_store.read_state(self.root, "task", self.identifier)["scheduleHistory"]
        self.assertEqual((state_entry["before"], state_entry["after"]), ("2020-04-25", None))


if __name__ == "__main__":
    unittest.main()
