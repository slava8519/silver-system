"""Measure only active criteria assigned to the row being evaluated."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import tempfile
from typing import Any
import unittest

from second_brain.core import storage
from second_brain.okr.api import KeyResults
from second_brain.okr.metric_progress import metric_progress
from second_brain.planning.api import Planning


def observed(value: object, day: str = "2024-01-20", *, unavailable: bool = False) -> dict[str, Any]:
    return {"value": value, "date": day, "source": {"path": "Notes/reading.md", "line": 8, "unavailable": unavailable}}


def numeric(progress: str, **fields: Any) -> dict[str, Any]:
    return {"kind": "numeric", "operator": ">=", "target": "100", "met": progress == "100",
            "effectiveProgress": progress, "weight": None, "effectiveWeight": "1",
            "measurement": observed(progress), **fields}


def answer(value: bool, **fields: Any) -> dict[str, Any]:
    return {"kind": "boolean", "met": value, "effectiveProgress": "100" if value else "0",
            "weight": None, "effectiveWeight": "1", "measurement": observed(value), **fields}


class MetricProgress(unittest.TestCase):
    def test_quality_and_zero_are_results_not_missing_values(self) -> None:
        self.assertEqual(metric_progress([answer(False)]), "0")
        self.assertEqual(metric_progress([answer(True)]), "100")
        self.assertEqual(metric_progress([numeric("0")]), "0")
        self.assertEqual(metric_progress([numeric("90"), answer(False)]), "45")
        self.assertIsNone(metric_progress([answer(False, measurement=observed(0))]))
        self.assertIsNone(metric_progress([answer(True, effectiveProgress="90")]))
        self.assertIsNone(metric_progress([answer(True, met=False)]))

    def test_equal_shares_are_recomputed_over_selected_rows_from_different_results(self) -> None:
        rows = [numeric("100", effectiveWeight="1"), answer(False, effectiveWeight="0.5"),
                answer(False, effectiveWeight="0.5")]
        initial = deepcopy(rows)
        self.assertEqual(metric_progress(rows), "33.333333")
        self.assertEqual(metric_progress(rows[:2]), "50")
        self.assertEqual(rows, initial)

    def test_explicit_weights_are_renormalized_over_active_rows_only(self) -> None:
        good = numeric("90", weight="0.2", effectiveWeight="1")
        other = answer(False, weight="0.6", effectiveWeight="0.6")
        self.assertEqual(metric_progress([good, other]), "22.5")
        self.assertEqual(metric_progress([good]), "90")
        # Two complete KRs can each bring a full-weight criterion to one goal.
        self.assertEqual(metric_progress([numeric("90", weight="1"), answer(False, weight="1")]), "45")
        cancelled = {"resolution": {"status": "cancelled"}, "weight": "0.8"}
        self.assertEqual(metric_progress([good, cancelled]), "90")
        self.assertEqual(metric_progress([answer(True), cancelled]), "100")
        self.assertIsNone(metric_progress([cancelled]))
        self.assertIsNone(metric_progress([{"excludedFromCalculation": True}]))

    def test_never_silently_discard_an_unknown_positive_share(self) -> None:
        zero = {"weight": "0", "effectiveWeight": "0", "measurement": None}
        positive = numeric("40", weight="0.5")
        self.assertEqual(metric_progress([positive, zero]), "40")
        self.assertIsNone(metric_progress([zero]))
        self.assertIsNone(metric_progress([positive, answer(True)]))
        self.assertIsNone(metric_progress([positive, answer(False, weight="0.5", measurement=None)]))
        self.assertIsNone(metric_progress([numeric("40", weight="0.5", effectiveWeight=None)]))
        self.assertIsNone(metric_progress([numeric("40", weight="0.5", effectiveWeight="0")]))
        self.assertIsNone(metric_progress([]))
        self.assertIsNone(metric_progress([{"effectiveProgress": None}]))

    def test_unavailable_missing_out_of_order_or_future_observations_do_not_score(self) -> None:
        future = (date.today() + timedelta(days=1)).isoformat()
        for bad in (None, {}, {"value": "80", "date": "2024-01-15"},
                    observed("80", unavailable=True), observed("80", future), observed("80", "2024-02-31")):
            with self.subTest(bad=bad):
                self.assertIsNone(metric_progress([numeric("80", measurement=bad)]))
                if bad is not None:
                    self.assertIsNone(metric_progress([numeric("80", baseline=bad)]))
        self.assertIsNone(metric_progress([numeric("80", baseline=observed("10", "2024-01-21"))]))
        self.assertEqual(metric_progress([numeric("80", baseline=observed("0"))]), "80")

    def test_stakeholder_acceptance_needs_its_own_current_evidence(self) -> None:
        decision = {"status": "accepted_by_stakeholder", "date": "2024-02-01",
                    "source": {"path": "Notes/approval.md", "line": 10}}
        self.assertEqual(metric_progress([numeric("20", resolution=decision, measurement=None)]), "100")
        for change in ({"source": None}, {"source": {"unavailable": True}}, {"date": "2024-15-05"},
                       {"date": (date.today() + timedelta(days=1)).isoformat()}):
            self.assertIsNone(metric_progress([answer(True, resolution={**decision, **change})]))

    def test_malformed_data_never_produces_a_partial_result(self) -> None:
        for field in ("weight", "effectiveWeight", "effectiveProgress"):
            for value in ("NaN", "Infinity", "-1", "1e10", "400", True, {}, []):
                with self.subTest(field=field, value=value):
                    self.assertIsNone(metric_progress([numeric("55", **{field: value})]))
        for change in ({"resolution": {"status": "unknown"}}, {"met": None}, {"kind": "pending"},
                       {"operator": []}, {"measurement": observed("NaN")}, {"target": "unknown"},
                       {"effectiveProgress": None}, {"effectiveProgress": "100"}):
            self.assertIsNone(metric_progress([numeric("55", **change)]))

    def test_exact_contributions_and_recurring_means_cannot_round_to_completion_or_zero(self) -> None:
        small = "0.000000001"
        self.assertEqual(metric_progress([numeric("100", weight=small), numeric("0", weight="0.999999999")]),
                         "0.0000001")
        near_zero = metric_progress([numeric(small), numeric("0"), numeric("0")])
        near_full = metric_progress([numeric("99.999999999"), answer(True), answer(True)])
        self.assertGreater(Decimal(near_zero), 0)
        self.assertLess(Decimal(near_full), 100)

    def test_real_board_scores_only_supported_comparisons_and_preserves_boundary_precision(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = storage.initialize(Path(tmp.name) / "Synthetic")
        plan = Planning(root).create_plan("Квартал")["id"]
        okr = KeyResults(root)
        cases = [
            ("ИТ", ">=", "3", "1", None, "33.33"),
            ("Личное", "<=", "5", "8", "11", "50"),
            ("Парфюмерия", ">=", "100", "99.999", None, "99.999"),
            ("ИТ", ">=", "100", "0.001", None, "0.001"),
            ("Личное", "<=", "5", "8", None, None),
            ("Парфюмерия", "=", "20", "19", None, None),
            ("ИТ", "=", "20", "20", None, "100"),
            ("Личное", ">=", "100", "80", "60", "50"),
            ("Парфюмерия", ">=", "60", "80", None, "100"),
        ]
        expected = {}
        areas: dict[str, str] = {}
        for n, (name, op, target, actual, baseline, score) in enumerate(cases):
            if name not in areas:
                areas[name] = storage.read_record(storage.create(root, "direction", name))["id"]
            goal = okr.create_objective("Цель " + str(n), plan_id=plan, direction=areas[name])
            result = okr.create("КР " + str(n), objective_id=goal["id"], unit="%", target=target)
            result = okr.add_criterion(result["id"], title="Доля", kind="numeric", operator=op, primary=True,
                                       request_id="sample", revision=result["revision"])
            for initial, value in ((True, baseline), (False, actual)):
                if value is None:
                    continue
                title = f"Измерение {n} {initial}"
                note = storage.create(root, "note", title, f"Измерено {value}%.")
                ref = {"path": note.relative_to(root).as_posix(), "line": storage.read_record(note)["body_start"]}
                result = okr.observe_criterion(result["id"], result["criteria"][0]["id"], value=value, source=ref,
                                               date="2024-01-20", baseline=initial, revision=result["revision"])
            expected[result["id"]] = score
        actual_scores = {}
        for goal in okr.board(plan)["objectives"]:
            for result in goal["results"]:
                criterion, = result["criteria"]
                self.assertEqual(criterion["effectiveProgress"], expected[result["id"]])
                actual_scores[result["id"]] = metric_progress([criterion])
        self.assertEqual(actual_scores, expected)
