"""Calendar arithmetic for selected expressions in reviewed evidence."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
import unittest

from second_brain.core.calendar_phrases import resolve_calendar_expression as resolve


class CalendarPhrasesTests(unittest.TestCase):
    def test_numeric_years_have_a_fixed_century_and_obey_the_calendar(self) -> None:
        for value, expected in {
            "29.02.00": "2000-02-29", "01.01.01": "2001-01-01", "30.11.26": "2026-11-30",
            "31.12.99": "2099-12-31", "31.12.1999": "1999-12-31", "2008-02-29": "2008-02-29",
            "1 декабря 2026 г.": "2026-12-01", "09 МАЯ 2025 г": "2025-05-09",
            "2\u00a0января 2023 года": "2023-01-02", "29 февраля 2024": "2024-02-29",
        }.items():
            with self.subTest(value=value):
                self.assertEqual(resolve(value), expected)

    def test_rejects_non_dates_non_strings_and_fragments_of_statements(self) -> None:
        invalid: tuple[Any, ...] = (
            None, 42, False, {}, [], "", "  ", "29.02.23", "31.06.2026", "31.12.0000",
            "00.12.26", "01.00.26", "14.10.123", "29 февраля 2023", "30.11.26 и 01.12.26",
            "1.2.3", "версия 12.10.26", "26/12/14", "20261214", "2026-W50-1",
            "01.01.26\n", "1 декабря\n2026", "1 декабря 2026 г. в 12:00", "скоро", "не вчера",
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve(value, anchor="2026-12-14")

    def test_missing_year_requires_a_nearby_date_and_direction(self) -> None:
        for value, anchor, relation, expected in (
            ("28.12", "2027-01-03", "before", "2026-12-28"),
            ("04.01", "2026-12-15", "after", "2027-01-04"),
            ("29.02", "2024-03-31", "before", "2024-02-29"),
            ("29.02", "2024-02-29", "on", "2024-02-29"),
            ("01.02", "2023-01-01", "after", "2023-02-01"),
        ):
            with self.subTest(value=value, relation=relation):
                self.assertEqual(resolve(value, anchor=anchor, relation=relation), expected)
        for value, base, direction in (
            ("31.12", None, "before"), ("31.12", "2026-12-31", None),
            ("28.12", "2026-12-30", "on"), ("01.02", "2024-01-31", "before"),
            ("01.01", "2024-01-01", "after"), ("29.02", "2023-03-01", "before"),
            ("29.02", "2024-04-01", "before"), ("02.02", "2024-01-01", "after"),
            ("01.01", "2024-12-02", "before"), ("30.11", "2025-02-03", "after"),
        ):
            with self.subTest(value=value, anchor=base, relation=direction), self.assertRaises(ValueError):
                resolve(value, anchor=base, relation=direction)

    def test_offsets_use_the_explicit_anchor_only(self) -> None:
        for value, expected in (
            ("Позавчера", "2023-12-30"), ("ВЧЕРА", "2023-12-31"), ("сегодня", "2024-01-01"),
            ("завтра", "2024-01-02"), ("послезавтра", "2024-01-03"),
            ("the day before yesterday", "2023-12-30"), ("tomorrow", "2024-01-02"),
        ):
            with self.subTest(value=value):
                self.assertEqual(resolve(value, anchor="2024-01-01"), expected)
        self.assertEqual(resolve("вчера", anchor="2024-03-01", relation="before"), "2024-02-29")

    def test_weekdays_count_one_to_seven_days_in_the_requested_direction(self) -> None:
        expressions = ("в понедельник", "во вторник", "в среду", "в четверг",
                       "в пятницу", "в субботу", "в воскресенье")
        for delta in range(7):
            anchor = date(2026, 12, 27) + timedelta(days=delta)
            for index, phrase in enumerate(expressions):
                for sign, relation in ((1, "after"), (-1, "before")):
                    with self.subTest(anchor=anchor, phrase=phrase, relation=relation):
                        result = date.fromisoformat(resolve(phrase, anchor=anchor.isoformat(), relation=relation))
                        self.assertEqual(result.weekday(), index)
                        self.assertIn(sign * (result - anchor).days, range(1, 8))
        for phrase, relation, expected in (
            ("в прошлую пятницу", "before", "2026-11-27"),
            ("В следующий понедельник", "after", "2026-12-07"),
            ("в следующее воскресенье", "after", "2026-12-06"),
            ("last Tuesday", "before", "2026-11-24"), ("on Monday", "before", "2026-11-30"),
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(resolve(phrase, anchor="2026-12-01", relation=relation), expected)

    def test_fails_closed_on_missing_invalid_and_contradictory_anchors(self) -> None:
        invalid: tuple[tuple[str, Any, Any], ...] = (
            ("вчера", None, None), ("сегодня", 12, None), ("вчера", "20260102", None),
            ("вчера", "03.12.2026", None), ("вчера", "2026-02-29", None),
            ("вчера", "0001-01-01", None), ("завтра", "9999-12-31", None),
            ("завтра", "2026-12-01", "before"), ("сегодня", "2026-12-01", "after"),
            ("в пятницу", "2026-12-01", None), ("в прошлую пятницу", "2026-12-01", "after"),
            ("в следующий вторник", "2026-12-01", "on"), ("next Friday", "2026-12-01", "before"),
            ("30.11.26", None, "on"), ("30.11.26", "2026-12-01", "on"),
            ("14.12", "2026-12-01", "later"), ("01.01", "2026-01-01", []),
        )
        for value, anchor, relation in invalid:
            with self.subTest(value=value, anchor=anchor, relation=relation), self.assertRaises(ValueError):
                resolve(value, anchor=anchor, relation=relation)
