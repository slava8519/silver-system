from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
import tempfile
import unittest
from codecs import BOM_UTF8

from second_brain.core import state_store, storage
from second_brain.__main__ import command_line, run
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults, progress_page
from second_brain.planning.api import Cycles, Planning
from second_brain.vault.api import check_vault


class CriteriaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name) / "Vault")
        self.area = storage.read_record(storage.create(self.root, "direction", "Мастерская"))["id"]
        self.plan = Planning(self.root).create_plan("Учебный квартал")
        self.service = KeyResults(self.root)
        self.goal = self.service.create_objective("Проверить выпуск", plan_id=self.plan["id"], direction=self.area)
        self.count = 0

    def proof(self, sentence):
        self.count += 1
        path = storage.create(self.root, "note", f"Проверка {self.count}", sentence)
        return {"path": path.relative_to(self.root).as_posix(), "line": storage.read_record(path)["body_start"],
                "quote": sentence}

    def create(self, **kwargs):
        return self.service.create("Готовность", objective_id=self.goal["id"], **kwargs)

    def add(self, kr, name, kind, **kwargs):
        return self.service.add_criterion(kr["id"], title=name, kind=kind, revision=kr["revision"],
                                          request_id=name, **kwargs)

    def observe(self, kr, index, value, date, proof, *, baseline=False):
        return self.service.observe_criterion(kr["id"], kr["criteria"][index]["id"], value=value, date=date,
                                              source=proof, revision=kr["revision"], baseline=baseline)

    def test_cancelled_weights_do_not_disable_equal_shares_or_bypass_the_active_cap(self) -> None:
        row = self.add(self.create(), "Покрытие", "boolean", weight="0.8")
        cancelled = row["criteria"][0]["id"]
        row = self.add(row, "Подпись", "boolean")
        row = self.add(row, "Выпуск", "boolean")
        row = self.service.resolve_criterion(row["id"], cancelled, resolution="cancelled", date="2026-01-03",
                                             reason="Снято", revision=row["revision"])
        self.assertEqual([criterion["effectiveWeight"] for criterion in row["criteria"]], ["0", "0.5", "0.5"])
        row = self.service.set_criterion_weight(row["id"], row["criteria"][1]["id"], weight="0.6",
                                                revision=row["revision"])
        self.assertIsNone(row["criteria"][1]["effectiveWeight"])
        row = self.service.set_criterion_weight(row["id"], cancelled, weight="0.7", revision=row["revision"])
        with self.assertRaisesRegex(ValueError, "Сумма весов"):
            self.service.resolve_criterion(row["id"], cancelled, resolution="measured", date="2026-01-04",
                                           reason="Возвращаем", revision=row["revision"])
        self.assertEqual(self.service.show(row["id"])["revision"], row["revision"])
        row = self.service.set_criterion_weight(row["id"], cancelled, weight="0.4", revision=row["revision"])
        row = self.service.resolve_criterion(row["id"], cancelled, resolution="measured", date="2026-01-04",
                                             reason="Возвращаем", revision=row["revision"])
        self.assertEqual(row["criteriaSummary"]["activeCount"], 3)

    def test_closed_criterion_preserves_baseline_and_absence_of_measurement_across_interfaces(self) -> None:
        initial = self.proof("2026-09-10. Измерено 11 кг.")
        pid = self.plan["id"]
        row = self.add(self.create(unit="кг", target=8), "Масса", "numeric", primary=True, operator="<=",
                       baseline={"value": 11, "date": "2026-09-10", "source": initial})
        cycle = Cycles(self.root)
        cycle.close(pid, cycle.preview(pid)["revision"])
        frozen = progress_page(self.service, pid, details="criteria")
        combined = progress_page(self.service, pid, details="calculation")
        self.assertEqual((combined["summary"]["links"], combined["summary"]["criteria"]), (0, 1))
        combined_item, = [r for r in combined["items"] if r["rowType"] == "criterion"]
        self.assertEqual(combined_item["baseline"], frozen["items"][0]["baseline"])
        self.assertIsNone(combined_item["measurement"])
        self.assertTrue(frozen["historical"])
        pair, = frozen["items"]
        self.assertEqual((pair["resultId"], pair["criterionId"]), (row["id"], row["criteria"][0]["id"]))
        self.assertEqual((pair["target"], pair["operator"], pair["unit"]), ("8", "<=", "кг"))
        self.assertEqual((pair["weight"], pair["effectiveWeight"]), (None, "1"))
        self.assertEqual(pair["baseline"]["date"], "2026-09-10")
        self.assertEqual(pair["baseline"]["source"]["line"], initial["line"])
        self.assertEqual(pair["baseline"]["source"]["sourceId"], storage.read_record(self.root / initial["path"])["id"])
        for field in ("measurement", "resolution", "met", "criteriaMet", "factualProgress", "contribution"):
            self.assertIsNone(pair[field])
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        check = {"action": "verify_citations", "citations": [pair["baseline"]["source"]]}
        self.assertTrue(server.call_tool("vault_inspect", check)["structuredContent"]["allVerified"])
        live = self.observe(row, 0, 7, "2026-10-10", self.proof("Измерено 7 кг."))
        self.assertTrue(live["criteriaMet"])
        by_title = {"action": "progress", "details": "calculation", "match": combined["planTitle"]}
        self.assertEqual(server.call_tool("okr_read", by_title)["structuredContent"], combined)
        (self.root / initial["path"]).unlink()
        self.assertFalse(server.call_tool("vault_inspect", check)["structuredContent"]["allVerified"])
        compact = server.call_tool("okr_read", {"action": "board", "plan_id": pid, "compact": True})["structuredContent"]
        original = compact["objectives"][0]["results"][0]["criteria"][0]
        self.assertEqual(original["baseline"]["value"], "11")
        self.assertNotIn("current", original)
        args = {"action": "progress", "details": "criteria", "plan_id": pid}
        refusal = server.call_tool("okr_read", dict(args, max_chars=1000))
        self.assertTrue(refusal["isError"])
        self.assertIn("max_chars", refusal["content"][0]["text"])
        for tool in ("okr_read", "okr_manage"):
            self.assertEqual(server.call_tool(tool, args)["structuredContent"], frozen)
        parsed = command_line().parse_args(["--vault", str(self.root), "okr-progress", pid, "--details", "criteria"])
        self.assertEqual(run(parsed), frozen)

    def test_criterion_decision_evidence_and_unavailable_sources_on_a_different_page(self) -> None:
        row = self.add(self.create(), "Покрытие", "numeric", unit="%", operator=">=", target=80, weight="0.4")
        row = self.add(row, "Подпись", "boolean", weight="0.6")
        row = self.observe(row, 0, 40, "2026-11-20", self.proof("Измерено 40%."))
        proof = self.proof("Принято заказчиком.")
        accepted = self.service.resolve_criterion(
            row["id"], row["criteria"][0]["id"], resolution="accepted_by_stakeholder",
            date="2026-11-21", reason="Согласовали досрочно", revision=row["revision"], source=proof,
        )
        self.service.resolve_criterion(
            row["id"], row["criteria"][1]["id"], resolution="cancelled", date="2026-11-22",
            reason="Подпись не требуется", revision=accepted["revision"],
        )
        first = progress_page(self.service, self.plan["id"], result_id=row["id"], details="criteria", limit=1)
        pair, = first["items"]
        self.assertEqual((pair["measurement"]["value"], pair["factualProgress"], pair["effectiveProgress"]),
                         ("40", "50", "100"))
        self.assertEqual((pair["weight"], pair["effectiveWeight"], pair["contribution"]), ("0.4", "1", "100"))
        self.assertEqual(pair["resolution"]["date"], "2026-11-21")
        self.assertEqual(pair["resolution"]["changedAt"], accepted["criteria"][0]["resolution"]["changedAt"])
        self.assertEqual(pair["resolution"]["source"]["path"], proof["path"])
        # Numeric criterion classifies KR as quarterly_metric with accepted resolution readiness "100".
        self.assertEqual(pair["resultReadiness"], "100")
        (self.root / proof["path"]).unlink()
        second = progress_page(self.service, self.plan["id"], result_id=row["id"], details="criteria",
                               limit=1, offset=first["nextOffset"])
        self.assertEqual(second["summary"]["unavailableSources"], 1)
        self.assertEqual(second["summary"]["excluded"], 1)
        other, = second["items"]
        self.assertEqual((other["weight"], other["effectiveWeight"], other["excluded"]), ("0.6", "0", True))
        self.assertEqual(other["resolution"]["status"], "cancelled")
        updated = progress_page(self.service, self.plan["id"], details="criteria")
        self.assertTrue(updated["items"][0]["resolution"]["source"]["unavailable"])
        combined = progress_page(self.service, self.plan["id"], details="calculation", result_id=row["id"])
        self.assertEqual(combined["summary"]["unavailableSources"], 1)
        kr, accepted_item, cancelled = combined["items"]
        self.assertEqual((kr["criteriaMet"], kr["progress"]["value"]), (True, None))
        self.assertTrue(accepted_item["resolution"]["source"]["unavailable"])
        self.assertEqual((accepted_item["contribution"], cancelled["excluded"]), ("100", True))

    def test_future_secondary_observation_and_baseline_stay_out_of_current_criterion(self):
        future = date.today() + timedelta(days=2)
        now = date.today().isoformat()
        kr = self.add(self.create(), "Покрытие", "numeric", unit="%", operator=">=", target=95)
        target = self.proof("Подтверждено 100%.")
        for baseline in (False, True):
            with self.assertRaisesRegex(ValueError, "будущ"):
                self.observe(kr, 0, 100, future.isoformat(), target, baseline=baseline)
        with patch("second_brain.okr.okr_core.calendar_date") as clock:
            clock.today.return_value = future
            kr = self.observe(kr, 0, 100, future.isoformat(), target, baseline=True)
            kr = self.observe(kr, 0, 100, future.isoformat(), target)
        kr = self.observe(kr, 0, 20, now, self.proof("Подтверждено 20%."))
        self.assertEqual([r["value"] for r in kr["criteria"][0]["history"]], ["20", "100"])
        for item in (kr, self.service.board(self.plan["id"])["objectives"][0]["results"][0]):
            criterion = item["criteria"][0]
            self.assertEqual(criterion["measurement"]["value"], "20")
            self.assertIsNone(criterion["baseline"])
            self.assertFalse(criterion["met"])

    def test_primary_baseline_new_measurements_and_boolean_must_all_be_proven(self):
        kr = self.create(unit="%", target=5)
        baseline = {"value": 11, "date": "2026-10-01", "source": self.proof("Доля пропусков 11%.")}
        first = self.add(kr, "Порог ошибок", "numeric", operator="<=", primary=True, baseline=baseline)
        self.assertIsNone(first["criteria"][0]["met"])
        self.assertIsNone(first["measurement"])
        self.assertEqual(first["criteria"][0]["baseline"]["value"], "11")
        self.assertEqual(self.add(kr, "Порог ошибок", "numeric", operator="<=", primary=True, baseline=baseline), first)
        with self.assertRaises(storage.ConflictError):
            self.add(first, "Порог ошибок", "numeric", operator=">=", primary=True)
        with self.assertRaises(ValueError):
            self.add(first, "Другая метрика", "numeric", operator=">=", primary=True)
        mixed = self.add(first, "Проверка на втором стенде", "boolean")
        yes = self.proof("2026-11-22. Второй стенд проверен — да.")
        current = self.observe(mixed, 1, True, "2026-11-22", yes)
        self.assertTrue(current["criteria"][1]["met"])
        self.assertIsNone(current["criteriaMet"])
        proof = self.proof("2026-11-22. Получено 4,2%.")
        current = self.observe(current, 0, "4,2", "2026-11-22", proof)
        self.assertTrue(current["criteriaMet"])
        self.assertEqual(current["measurement"], current["criteria"][0]["measurement"])
        self.assertEqual(current["history"], current["criteria"][0]["history"])
        raw = (self.root / current["path"]).read_bytes()
        self.assertEqual(self.service.measure(current["id"], value=4.2, date="2026-11-22", source=proof,
                                              revision=kr["revision"]), current)
        self.assertEqual((self.root / current["path"]).read_bytes(), raw)
        failed = self.observe(current, 1, False, "2026-11-23", self.proof("Второй стенд проверен — нет."))
        self.assertFalse(failed["criteriaMet"])
        backfilled = self.observe(failed, 1, True, "2026-11-20", self.proof("2026-11-20. Стенд проверен — да."))
        self.assertEqual([o["value"] for o in backfilled["criteria"][1]["history"]], [True, True, False])
        board = self.service.board(self.plan["id"])["objectives"][0]["results"][0]
        self.assertNotIn("history", board["criteria"][0])
        self.assertEqual(board["criteria"][1]["measurement"], failed["criteria"][1]["measurement"])
        self.assertFalse(board["criteriaMet"])

    def test_explicit_comparison_target_revisions_and_previous_thresholds(self):
        kr = self.create(unit="мин", target=20)
        bool_added = self.add(kr, "Протокол согласован", "boolean")
        proof = self.proof("Владелец согласовал выпуск.")
        signed = self.observe(bool_added, 0, True, "2026-11-21", proof)
        self.assertIsNone(signed["criteriaMet"])
        n = self.add(signed, "Порог", "numeric", primary=True, target=15, operator="<=")
        c = n["criteria"][1]
        self.assertEqual((c["targetHistory"][0]["fromTarget"], c["targetHistory"][0]["fromOperator"]), ("20", None))
        seen = self.observe(n, 1, 16, "2026-11-22", self.proof("Проверка заняла 16 мин."))
        self.assertFalse(seen["criteriaMet"])
        change = dict(operator=">=", target=16, revision=seen["revision"])
        updated = self.service.set_criterion_target(n["id"], c["id"], **change)
        self.assertTrue(updated["criteriaMet"])
        self.assertEqual(updated["target"], "16")
        self.assertEqual(updated["criteria"][1]["target"], "16")
        self.assertEqual(updated["criteria"][1]["targetHistory"][-1]["fromOperator"], "<=")
        self.assertEqual(self.service.set_criterion_target(n["id"], c["id"], **change), updated)
        with self.assertRaises(storage.ConflictError):
            self.service.set_criterion_target(n["id"], c["id"], operator="=", target=12, revision=seen["revision"])
        newer = self.service.set_criterion_target(n["id"], c["id"], operator="=", target="16.1", revision=updated["revision"])
        self.assertFalse(newer["criteriaMet"])
        self.assertEqual(len(newer["history"]), 1)

    def test_literal_span_selects_observed_number_when_multiple_numbers_coexist(self):
        kr = self.add(self.create(unit="%", target=95), "Покрытие", "numeric", primary=True, operator=">=")
        day = "2026-11-22"
        path = self.root / kr["path"]
        for line, first_tok, second_tok in (
            (f"{day}. Целевое покрытие 95%. Фактически измерено 20%.", "95%", "20%"),
            ("Цель 95%, фактически 20%.", "95%", "20%"),
            ("95% — цель, 20% — факт.", "95%", "20%"),
            ("Target 95%; measured 20%.", "95%", "20%"),
            ("Did not reach 95%; observed 20%.", "95%", "20%"),
        ):
            proof = self.proof(line)
            span_95 = [line.index(first_tok), line.index(first_tok) + len(first_tok)]
            span_20 = [line.index(second_tok), line.index(second_tok) + len(second_tok)]
            before = path.read_bytes()
            for val, span in ((95, span_20), (20, span_95), (95, [0, 1]), (95, [0, 999])):
                with self.assertRaises(ValueError):
                    self.service.observe_criterion(kr["id"], kr["criteria"][0]["id"], value=val, date=day,
                                                   source=proof, revision=kr["revision"], literal_span=span)
                self.assertEqual(path.read_bytes(), before)
            kr = self.service.observe_criterion(kr["id"], kr["criteria"][0]["id"], value=20, date=day,
                                                source=proof, revision=kr["revision"], literal_span=span_20)
            self.assertFalse(kr["criteriaMet"])
        kr = self.observe(kr, 0, 95, day, self.proof("Цель 95%. Фактическое покрытие 95%."))
        self.assertTrue(kr["criteriaMet"])

    def test_literal_unit_and_span_checks_apply_regardless_of_bound_words(self):
        kr = self.add(self.create(unit="%", target=95), "Порог", "numeric", primary=True, operator=">=")
        day = "2026-11-22"
        measured = self.observe(kr, 0, 20, day, self.proof("Измерено 20%."))
        for statement, value, quote, span in (
            ("Измеренное покрытие < 94%.", 95, None, None),
            ("Измеренное покрытие 95 мВт.", 95, None, None),
            ("Покрытие 95% или меньше.", 9, "95%", [0, 1]),
            ("Было 20%, стало 95%.", 95, None, [5, 8]),
        ):
            source = self.proof(statement)
            with self.subTest(statement=statement), self.assertRaises(ValueError):
                self.service.observe_criterion(measured["id"], measured["criteria"][0]["id"], value=value, date=day,
                                               source={**source, **({"quote": quote} if quote else {})},
                                               revision=measured["revision"], literal_span=span)
        self.assertEqual(self.service.show(kr["id"])["revision"], measured["revision"])
        confirmed = self.observe(measured, 0, 95, day, self.proof("Измеренное покрытие < 95%."))
        self.assertTrue(confirmed["criteriaMet"])

    def test_fresh_correction_can_restore_source_of_an_earlier_reading(self):
        kr = self.add(self.create(unit="%", target=90), "Основной", "numeric", primary=True, operator=">=")
        kr = self.add(kr, "Второй", "numeric", unit="%", target=90, operator=">=")
        low, high = self.proof("Получено 20%."), self.proof("Получено 95%.")
        for index, baseline in ((0, False), (1, False), (1, True)):
            with self.subTest(index=index, baseline=baseline):
                def write(card, value, proof):
                    return self.observe(card, index, value, "2026-11-22", proof, baseline=baseline)
                initial = write(kr, 20, low)
                wrong = write(initial, 95, high)
                fixed = write(wrong, 20, low)
                self.assertNotEqual(wrong["revision"], fixed["revision"])
                condition = fixed["criteria"][index]
                log = condition["baselineHistory" if baseline else "history"]
                self.assertEqual([row["value"] for row in log], ["20", "95", "20"])
                self.assertEqual(condition["baseline" if baseline else "measurement"]["source"]["quote"], low["quote"])
                self.assertEqual(write(fixed, 20, low), fixed)
                self.assertEqual(write(initial, 95, high), fixed)
                kr = fixed

    def test_count_in_secondary_criterion_and_existing_denominator_entries(self):
        date = "2026-11-22"
        kr = self.create(unit="прогонов")
        kr = self.add(kr, "Полные прогоны", "numeric", unit="прогонов", operator=">=", target=10)
        proof = self.proof("Зафиксированы 6 из 10 прогонов.")
        kr = self.service.measure(kr["id"], value=6, date=date, source=proof, revision=kr["revision"])
        kr = self.observe(kr, 0, 6, date, proof)
        self.assertFalse(kr["criteria"][0]["met"])
        for quote in (proof["quote"], "10 прогонов"):
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                self.observe(kr, 0, 10, date, {**proof, "quote": quote})
        # Before the count syntax was supported, the adjacent unit allowed
        # the denominator to be saved in either journal.
        from second_brain.core import state_store
        state_file = state_store.state_path(self.root, "key_result", kr["id"])
        state_file.write_text(state_file.read_text(encoding="utf-8").replace('"value": "6"', '"value": "10"'), encoding="utf-8")
        existing = self.service.show(kr["id"])
        self.assertEqual(existing["history"][0]["value"], "10")
        self.assertEqual(existing["criteria"][0]["measurement"]["value"], "10")

    def test_numeric_source_case_date_baseline_chronology_and_evidence_loss(self) -> None:
        kr = self.create()
        cond = self.add(kr, "Мощность", "numeric", unit="мВт", operator=">=", target=8)
        orig = (self.root / cond["path"]).read_bytes()
        for value, day, source in [
            (8, "2026-11-22", self.proof("Было 18 мВт.")),
            (8, "2026-11-22", self.proof("Было 8 МВт.")),
            (8, "2026-11-22", self.proof("2026-11-21. Было 8 мВт.")),
        ]:
            with self.assertRaises(ValueError):
                self.observe(cond, 0, value, day, source)
        self.assertEqual((self.root / cond["path"]).read_bytes(), orig)
        base = self.observe(cond, 0, 6, "2026-11-22", self.proof("Базовая мощность 6 мВт."), baseline=True)
        old = self.observe(base, 0, 9, "2026-11-20", self.proof("До смены стенда было 9 мВт."))
        self.assertIsNone(old["criteriaMet"])
        proof = self.proof("Проверка: 8 мВт.")
        met = self.observe(old, 0, 8, "2026-11-23", proof)
        self.assertTrue(met["criteriaMet"])
        f = self.root / proof["path"]
        moved = f.rename(f.with_name("Новый протокол.md"))
        moved.write_text(moved.read_text().replace(proof["quote"], "Вводная.\n" + proof["quote"]))
        new = self.service.show(kr["id"])["criteria"][0]
        self.assertEqual(new["measurement"]["source"]["line"], proof["line"] + 1)
        self.assertEqual(self.root / new["measurement"]["source"]["path"], moved)
        moved.write_text(moved.read_text().replace("8 мВт", "2 мВт"))
        missing = self.service.show(kr["id"])
        self.assertIsNone(missing["criteriaMet"])
        self.assertTrue(missing["criteria"][0]["measurement"]["source"]["unavailable"])

    def test_literal_span_isolates_adjacent_readings_regardless_of_retraction_words(self):
        kr = self.create(unit="%", target=30)
        for phrase in ("Прежний замер 47,2% отозван.", "Reading 47,2% was withdrawn."):
            line = phrase + " После пересчёта фактический запас составил 18%."
            proof = self.proof(line)
            span_47 = [line.index("47,2%"), line.index("47,2%") + 5]
            span_18 = [line.index("18%"), line.index("18%") + 3]
            original = (self.root / kr["path"]).read_bytes()
            for val, span in (("47.2", span_18), (18, span_47), ("7.2", [span_47[0] + 1, span_47[1]])):
                with self.subTest(val=val, span=span), self.assertRaises(ValueError):
                    self.service.measure(kr["id"], value=val, date="2026-11-23", source=proof,
                                         revision=kr["revision"], literal_span=span)
            self.assertEqual((self.root / kr["path"]).read_bytes(), original)
            kr = self.service.measure(kr["id"], value=18, date="2026-11-23", source=proof,
                                      revision=kr["revision"], literal_span=span_18)
            self.assertEqual(kr["measurement"]["value"], "18")

    def test_qualitative_only_refusals_and_closed_snapshots(self) -> None:
        kr = self.create()
        self.assertIsNone(kr["unit"])
        with self.assertRaises(ValueError):
            self.create(target=5)
        with self.assertRaises(ValueError):
            self.service.measure(kr["id"], value=2, date="2026-11-22", source=self.proof("Было 2."), revision=kr["revision"])
        cond = self.add(kr, "Приёмка", "boolean")
        proof = self.proof("2026-11-22. Приёмка — нет.")
        for value, day in [(False, "2026-11-23"), ("false", "2026-11-22"), (0, "2026-11-22"), (1, "2026-11-22")]:
            with self.assertRaises(ValueError):
                self.observe(cond, 0, value, day, proof)
        false = self.observe(cond, 0, False, "2026-11-22", proof)
        cycles = Cycles(self.root)
        pid = self.plan["id"]
        cycles.close(pid, cycles.preview(pid)["revision"])
        frozen = self.service.board(pid)
        self.observe(false, 0, True, "2026-11-24", self.proof("Приёмка — да."))
        self.assertTrue(self.service.show(kr["id"])["criteriaMet"])
        self.assertEqual(self.service.board(pid), frozen)
        with self.assertRaises(storage.ConflictError):
            self.add(self.service.show(kr["id"]), "Позднее соглашение", "boolean")

    def test_boolean_source_requires_explicit_bool_and_rejects_literal_span(self):
        kr = self.add(self.create(), "В протоколе не осталось ошибок", "boolean")
        confirmed = self.observe(kr, 0, True, "2026-11-22", self.proof("В протоколе ошибок нет."))
        self.assertTrue(confirmed["criteriaMet"])
        two = self.proof("Приёмка — да. Повторная поставка — нет.")
        for bad_val, span in (("да", None), ("нет", None), (1, None), (True, [0, 7])):
            with self.assertRaises(ValueError):
                self.service.observe_criterion(confirmed["id"], confirmed["criteria"][0]["id"],
                                               value=bad_val, date="2026-11-23", source=two,
                                               revision=confirmed["revision"], literal_span=span)
        result = self.observe(confirmed, 0, True, "2026-11-23", two)
        self.assertTrue(result["criteriaMet"])

    def test_multidate_boolean_and_numeric_criteria_use_date_and_literal_span(self):
        kr = self.add(self.create(), "Приёмка", "boolean")
        kr = self.add(kr, "Образцы", "numeric", unit="проб", operator=">=", target=8)
        proof = self.proof("21.11.2026 приёмка — нет; 22.11.2026 приёмка — да")
        with self.assertRaises(ValueError):
            self.observe(kr, 0, False, "2026-11-22", {**proof, "quote": "21.11.2026 приёмка — нет"})
        kr = self.observe(kr, 0, True, "2026-11-22", proof)
        line = "21.11.2026 — 3 из 10 проб | 22.11.2026 — 9 из 10 проб"
        proof = self.proof(line)
        span_3 = [line.index("3 из 10"), line.index("3 из 10") + len("3 из 10 проб")]
        span_9 = [line.index("9 из 10"), line.index("9 из 10") + len("9 из 10 проб")]
        with self.assertRaises(ValueError):
            self.service.observe_criterion(kr["id"], kr["criteria"][1]["id"], value=9, date="2026-11-22",
                                           source=proof, revision=kr["revision"], literal_span=span_3)
        kr = self.service.observe_criterion(kr["id"], kr["criteria"][1]["id"], value=3, date="2026-11-21",
                                            source=proof, revision=kr["revision"], literal_span=span_3, baseline=True)
        saved = self.service.observe_criterion(kr["id"], kr["criteria"][1]["id"], value=9, date="2026-11-22",
                                               source=proof, revision=kr["revision"], literal_span=span_9)
        self.assertTrue(saved["criteriaMet"])

    def test_count_observations_do_not_confuse_the_total_with_the_result(self):
        kr = self.add(self.create(unit="runs", target=10), "Completed", "numeric", operator=">=", primary=True)
        for day, text in enumerate(("4 of 10 runs", "4 out of 10 runs", "4 / 10 runs"), 1):
            proof = self.proof("Completed " + text + ".")
            for excerpt in (proof["quote"], "10 runs"):
                with self.subTest(quote=excerpt), self.assertRaises(ValueError):
                    self.observe(kr, 0, 10, f"2024-01-0{day}", {**proof, "quote": excerpt})
            kr = self.observe(kr, 0, 4, f"2024-01-0{day}", proof)
            self.assertEqual(kr["criteria"][0]["effectiveProgress"], "40")

    def test_canonical_number_size_is_checked_before_writing_a_card(self):
        with self.assertRaises(ValueError):
            self.create(unit="kg", target="." + "1" * 127)
        self.assertFalse(self.service.board(self.plan["id"])["objectives"][0]["results"])

    def test_replay_normalizes_decimal_comma_before_evaluating_targets(self):
        kr = self.add(self.create(), "Масса", "numeric", unit="кг", operator="<=", target="9.5")
        kr = self.observe(kr, 0, "9.4", "2024-01-01", self.proof("Измерено 9,4 кг."))
        identifier, cid = kr["id"], kr["criteria"][0]["id"]
        _, events = state_store.get_domain(self.root, "key_result", identifier, "criteriaEvents")
        events[0]["target"] = "9,5"
        state_store.write_domain(self.root, "key_result", identifier, "criteriaEvents", events)
        kr = self.service.show(identifier)
        self.assertTrue(kr["criteriaMet"])
        self.service.set_criterion_target(identifier, cid, operator="<=", target="8.5", revision=kr["revision"])
        _, events = state_store.get_domain(self.root, "key_result", identifier, "criteriaEvents")
        events[-1]["target"] = "8,5"
        events[-1]["fromTarget"] = "9,5"
        state_store.write_domain(self.root, "key_result", identifier, "criteriaEvents", events)
        kr = self.service.show(identifier)
        self.assertFalse(kr["criteriaMet"])
        self.assertEqual(kr["criteria"][0]["targetHistory"][0]["fromTarget"], "9.5")

    def test_full_check_locates_unavailable_metric_baseline_and_boolean_sources(self):
        kr = self.add(self.create(unit="мин"), "Время", "numeric", unit="мин", operator="<=", target=8)
        kr = self.add(kr, "Приёмка", "boolean")
        proof = self.proof("22 ноября 2026: 5 мин")
        kr = self.service.measure(kr["id"], value=5, date="2026-11-22", source=proof, revision=kr["revision"])
        kr = self.observe(kr, 0, 5, "2026-11-22", proof, baseline=True)
        check = self.proof("Приёмка — да.")
        kr = self.observe(kr, 1, True, "2026-11-22", check)
        path = self.root / kr["path"]
        raw = path.read_bytes()
        self.assertNotIn(b"<!-- okr-source:", raw)
        self.assertNotIn(b"<!-- okr-criterion:", raw)
        old = self.root / proof["path"]
        moved = old.rename(old.with_name("Перенесённый протокол.md"))
        moved.write_text(moved.read_text().replace(proof["quote"], "Введение\n" + proof["quote"]))
        self.assertEqual(check_vault(self.root)["status"], "ok")
        moved.unlink()
        changed = self.root / check["path"]
        changed.write_text(changed.read_text().replace("Приёмка — да.", "Приёмка — нет."))
        result = check_vault(self.root)
        self.assertEqual(result["status"], "issues")
        issues = result["issues"]["items"]
        self.assertEqual(len(issues), 3)
        self.assertEqual({(r["path"], r["line"], r["code"]) for r in issues},
                         {(kr["path"], 0, "okr.source_unavailable")})
        self.assertEqual(path.read_bytes(), raw)

    def test_bom_and_crlf_survive_writing_a_criterion_and_its_measurement(self):
        kr = self.create(unit="мин")
        path = self.root / kr["path"]
        path.write_bytes(BOM_UTF8 + path.read_bytes().replace(b"\n", b"\r\n"))
        kr = self.add(self.service.show(kr["id"]), "Время", "numeric", primary=True, operator="<=", target=8)
        saved = self.observe(kr, 0, 5, "2026-11-22", self.proof("2026-11-22 — 5 мин."))
        self.assertTrue(saved["criteriaMet"])
        raw = path.read_bytes()
        self.assertTrue(raw.startswith(BOM_UTF8))
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_cli_preservation_history_and_conflicting_writes(self):
        kr = self.create()
        path = self.root / kr["path"]
        contents = path.read_text() + "\nРучные уточнения владельца.\n"
        path.write_bytes(contents.replace("\n", "\r\n").encode())
        kr = self.service.show(kr["id"])
        parser = command_line()
        def cli(*args):
            return run(parser.parse_args(["--vault", str(self.root), *args]))
        created = cli("okr-criterion-add", kr["id"], "Оценка", "--kind", "numeric", "--unit", "ч",
                      "--operator", "=", "--target", "2", "--request-id", "k1", "--revision", kr["revision"])
        cid = created["criterion"]["id"]
        proof = self.proof("Оценка 2 ч.")
        args = ("okr-criterion-measure", kr["id"], cid, "--date", "2026-11-22", "--value", "2", "--source",
                proof["path"], "--line", str(proof["line"]), "--quote", proof["quote"], "--revision", created["revision"])
        observed = cli(*args)
        self.assertEqual(cli(*args), observed)
        goals = cli("okr-show", kr["id"], "--criteria", "--limit", "1")
        self.assertTrue(goals["items"][0]["met"])
        self.assertEqual(goals["total"], 1)
        self.assertNotIn("history", goals["items"][0])
        hist = cli("okr-criterion-show", kr["id"], cid, "--history", "measurements", "--limit", "1")
        self.assertEqual(hist["items"][0]["source"]["quote"], proof["quote"])
        def write(value):
            return self.service.set_criterion_target(kr["id"], cid, operator="<=", target=value, revision=observed["revision"])
        with ThreadPoolExecutor(2) as pool:
            writes = [pool.submit(write, value) for value in (3, 4)]
        self.assertEqual(sum(isinstance(w.exception(), storage.ConflictError) for w in writes), 1)
        raw = path.read_bytes()
        self.assertIn("Ручные уточнения владельца.\r\n".encode(), raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        from second_brain.core import state_store
        state_file = state_store.state_path(self.root, "key_result", kr["id"])
        state_file.write_text(state_file.read_text(encoding="utf-8").replace('"value": "2"', '"value": "20"', 1), encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            self.service.show(kr["id"])
