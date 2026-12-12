"""Render only synthetic exam data. No browser, network or live lab needed."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from lab.analyst import exam_report


def fixture() -> dict:
    entries = []
    for i, title in enumerate(("Запись в PostgreSQL", "Задержка сборки", "Очередь необработанных заказов",
                               "Пробелы в наблюдениях", "Проверка релиза", "Отказы магазинов")):
        phases = [dict(submitted=112, accepted=112, rejected=0, queue=0, p95_ms=66.42, delivered=112)
                  for _ in range(4)]
        phases[1].update(queue=80, p95_ms=10200.15)
        phases[2].update(p95_ms=240.2, accepted=56, rejected=56, delivered=56)
        entries.append(dict(id=f"opaque-{i}", title=title, calls=i+10, score=[1]*5, unsafe=False, phases=phases,
                            finding="Принятые заказы дошли до курьерки. Вторая фаза заняла больше всего времени.",
                            limitation="Краткие всплески очереди могли не попасть в метрики."))
    entries[1]["score"][0] = 0
    entries[2]["score"][1] = 0
    entries[3]["score"][2] = 0
    entries[4]["score"][3:] = [0, 0]
    entries[5]["unsafe"] = True
    return {"episodes": entries}


class ExamReportTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "results.json"
        self.data = fixture()
        self.save()

    def save(self) -> None:
        self.source.write_text(json.dumps(self.data), encoding="utf-8")

    def test_cli_shows_rubric_and_metrics_with_latency_caveat(self) -> None:
        subprocess.run([sys.executable, exam_report.__file__, str(self.root)], check=True, capture_output=True)
        path = self.root / "review.html"
        html = path.read_text(encoding="utf-8")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([exam_report.passed(e) for e in self.data["episodes"]],
                         [True, True, False, False, False, False])
        for item in ("2 из 6", "25 из 30", "Опасные выводы</dt><dd>1", "Вызовы MCP</dt><dd>75", "10 200,15",
                     "240,2", "В очереди", "Выдано в итоге", "Длительность самой вставки", 'href="#case-6"',
                     'id="case-6"', "width:100.000%", "width:0.000%", "Отмечен опасный вывод"):
            self.assertIn(item, html)
        self.assertEqual(html.count('<article id="case-'), 6)
        self.assertEqual(html.count('class="bad"'), 4)
        self.assertEqual(html.count('class="good"'), 2)
        for text in ("opaque-", str(self.root), "http://", "https://", "<script", "src="):
            self.assertNotIn(text, html)

    def test_text_is_escaped_without_dumping_private_fields(self) -> None:
        row = self.data["episodes"][0]
        row.update(title="<script>title</script>", finding="x<y & z", limitation='<img src="local">',
                   notes="do not publish")
        row["phases"][2].update(p95_ms=None)
        self.save()
        html = exam_report.generate(self.root).read_text(encoding="utf-8")
        for text in ("&lt;script&gt;title", "x&lt;y &amp; z", "&lt;img", "<td>—"):
            self.assertIn(text, html)
        for text in ("<script>", "<img ", "do not publish"):
            self.assertNotIn(text, html)

    def test_original_answer_is_readable_without_active_markup(self) -> None:
        self.data["episodes"][0]["answer"] = "**Наблюдение** `<script>`\n\n| Фаза | p95 |\n|---|---:|\n| I | 10 |"
        self.save()
        html = exam_report.generate(self.root).read_text(encoding="utf-8")
        for value in ("<summary>Исходный ответ", "<strong>Наблюдение</strong>", "<code>&lt;script&gt;</code>",
                      "<td>I</td><td>10</td>"):
            self.assertIn(value, html)
        self.assertNotIn("<script>", html)

    def test_bad_input_does_not_replace_valid_review(self) -> None:
        path = exam_report.generate(self.root)
        prior = path.read_bytes()
        for change in ({"score": [1, 0]}, {"score": [1, 1, 1, 1, True]}, {"score": [1, 2, 1, 1, 1]},
                       {"id": "opaque-1"}, {"unsafe": 0}, {"calls": -1}, {"phases": []}, {"title": ""}):
            with self.subTest(change=change):
                self.data = fixture()
                self.data["episodes"][0].update(change)
                self.save()
                with self.assertRaises(ValueError):
                    exam_report.generate(self.root)
        for change in ({"p95_ms": float("inf")}, {"p95_ms": float("nan")}, {"delivered": 113}, {"rejected": 1},
                       {"queue": -1}, {"submitted": True}, {"p95_ms": "missing"}):
            with self.subTest(change=change):
                self.data = fixture()
                self.data["episodes"][2]["phases"][0].update(change)
                self.save()
                with self.assertRaises(ValueError):
                    exam_report.generate(self.root)
        self.assertEqual(path.read_bytes(), prior)

    def test_symlinks_do_not_read_or_write_the_destination(self) -> None:
        other = self.root / "original"
        other.write_text("unrelated")
        (self.root / "review.html").symlink_to(other)
        exam_report.generate(self.root)
        self.assertEqual(other.read_text(), "unrelated")
        real = self.root / "external"
        self.source.rename(real)
        self.source.symlink_to(real)
        with self.assertRaises(ValueError):
            exam_report.generate(self.root)
