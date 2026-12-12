"""Private offline delivery report, using only synthetic experiment files."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from lab.analyst import delivery_report


def fixture(directory: Path) -> None:
    def phase(start: int) -> dict:
        return dict(start=f"2026-01-03T11:{start:02}:00Z", end=f"2026-01-03T11:{start:02}:30Z",
                    submitted=128, accepted=128, rejected=0, delivered=128, queue=0,
                    product_calls=1, p95_ms=82.455)

    for index, case in enumerate(("backlog", "mismatch", "catalog")):
        folder = directory / f"private-{index}"
        folder.mkdir()
        phases = [phase(i + index * 3) for i in range(3)]
        if case == "catalog":
            phases[1].update(product_calls=8, p95_ms=272.75)
        elif case == "backlog":
            phases[1].update(queue=128, delivered=0, p95_ms=30980.34)
            phases[2].update(recovered=128)
        else:
            phases[1].update(rejected=64, accepted=64, delivered=64, product_calls=None)
        window = dict(start=phases[0]["start"], end=phases[-1]["end"])
        truth = dict(case=case, state="ready", phases=phases, **window)
        secret = "<script>privateData()</script>"
        packet = dict(question=dict(window, question=secret), logs=secret)
        (folder / "truth.json").write_text(json.dumps(truth))
        (folder / "evidence.json").write_text(json.dumps(packet))


class DeliveryReportTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fixture(self.root)

    def test_cli_separates_completion_from_queue_and_avoids_raw_packet_content(self) -> None:
        subprocess.run([sys.executable, delivery_report.__file__, str(self.root)], check=True, capture_output=True)
        target = self.root / "review.html"
        html = target.read_text(encoding="utf-8")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        for text in ("3 из 3", "50 %", "1 → 8 → 1", "272,75", "30 980,34", "128 из ранее",
                     "из них выдано 0", "03.01.2026", "Вызовы каталога", "<td>—</td>"):
            self.assertIn(text, html)
        self.assertEqual(html.count('<div class="bar hot">'), 3)
        for value in (str(self.root), "private-", "<script", "privateData", "http://", "https://", "Неполная серия"):
            self.assertNotIn(value, html)

    def test_window_mismatch_and_absent_evidence_cannot_back_a_chart(self) -> None:
        packet = self.root / "private-0/evidence.json"
        value = json.loads(packet.read_bytes())
        value["question"]["start"] = "2026-01-01T10:00:00Z"
        packet.write_text(json.dumps(value))
        (self.root / "private-1/evidence.json").unlink()
        html = delivery_report.generate(self.root).read_text(encoding="utf-8")
        self.assertIn("1 из 3", html)
        self.assertIn("Неполная серия", html)
        self.assertNotIn("30 980", html)
        self.assertNotIn("50 %", html)
        self.assertIn("272,75", html)

    def test_invalid_data_or_episode_failed_does_not_render(self) -> None:
        path = self.root / "private-2/truth.json"
        original = path.read_bytes()
        for change in (dict(accepted=129), dict(rejected=True), dict(queue=-2), dict(p95_ms=float("nan")),
                       dict(product_calls="<script>"), dict(start="2026-01-02T11:00:00Z")):
            with self.subTest(change=change):
                obj = json.loads(original)
                obj["phases"][1].update(change)
                path.write_text(json.dumps(obj))
                html = delivery_report.generate(self.root).read_text(encoding="utf-8")
                self.assertIn("2 из 3", html)
                self.assertNotIn("272,75", html)
                self.assertNotIn("<script>", html)
        path.write_text(json.dumps(dict(json.loads(original), state="failed")))
        html = delivery_report.generate(self.root).read_text(encoding="utf-8")
        self.assertIn("2 из 3", html)

    def test_symlinks_do_not_read_or_write_other_data(self) -> None:
        unrelated = self.root / "unrelated"
        unrelated.write_text("unchanged")
        (self.root / "review.html").symlink_to(unrelated)
        src = self.root / "private-0/truth.json"
        src.rename(self.root / "old")
        src.symlink_to(self.root / "old")
        html = delivery_report.generate(self.root).read_text(encoding="utf-8")
        self.assertIn("2 из 3", html)
        self.assertEqual(unrelated.read_text(), "unchanged")
