"""Private offline review, using synthetic suite files only."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from lab.analyst import report


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.private = self.root / "private"
        self.private.mkdir()
        self.manifest = self.private / "report.json"
        self.rows = []
        self.secret = '<script>alert("secret")</script> http://localhost/'
        for index, case in enumerate(("canary", "combined", "rejected", "duplicate")):
            name = f"{index:016x}"
            folder = self.private / name
            folder.mkdir()
            base = dict(control_p95_ms=24.321, p95_ms=25, control_calls=1, calls_per_order=1)
            if case == "canary":
                base.update(count=80, primary_count=61, peer_count=19, primary_p95_ms=23, peer_p95_ms=26)
            middle = dict(base)
            phases = [base, middle, base]
            if case == "canary":
                middle.update(peer_p95_ms=187, p95_ms=175, calls_per_order=2.6625)
            if case == "combined":
                middle.update(p95_ms=822, control_p95_ms=105, calls_per_order=8)
                phases.insert(2, dict(base, p95_ms=106, control_p95_ms=102))
            if case == "rejected":
                middle.update(failed_sha=self.secret)
            if case == "duplicate":
                middle.update(control_calls=2, calls_per_order=2, control_p95_ms=45, p95_ms=46)
            key = folder / "truth.json"
            key.write_text(json.dumps(dict(case=case, state="ready", phases=phases, raw=self.secret)))
            self.rows.append(dict(id=name, case=case, passed=True, quick=True, failure=self.secret,
                                  truthSha256=sha256(key.read_bytes()).hexdigest()))
        self.save()

    def save(self) -> None:
        self.manifest.write_text(json.dumps(dict(state="finished", episodes=self.rows)))

    def test_cli_charts_all_phases_and_omits_raw_text(self) -> None:
        subprocess.run([sys.executable, report.__file__, str(self.root)], check=True, capture_output=True)
        path = self.private / "review.html"
        html = path.read_text(encoding="utf-8")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(html.count('class="row one"'), 13)
        self.assertEqual(html.count('class="row eight"'), 13)
        for label in ("24,321", "76,25% · 23 мс", "23,75% · 187 мс", "HTTP 503", "0% заказов",
                      "0–830 мс", "0–180 мс", "После отката", "<b>46</b><span>2</span>", "4 из 4"):
            self.assertIn(label, html)
        for secret in ("secret", "localhost", "<script", "http://"):
            self.assertNotIn(secret, html)

    def test_incomplete_measurements_are_flagged_without_hiding_good_cases(self) -> None:
        self.rows[0]["passed"] = False
        self.rows[1]["truthSha256"] = "0" * 64
        (self.private / self.rows[2]["id"] / "truth.json").unlink()
        self.save()
        html = report.generate(self.root).read_text(encoding="utf-8")
        self.assertIn("1 из 4", html)
        self.assertEqual(html.count("Неполный опыт"), 3)
        self.assertNotIn("503", html)
        self.assertNotIn("secret", html)

    def test_malformed_number_cannot_become_markup(self) -> None:
        row = self.rows[0]
        key = self.private / row["id"] / "truth.json"
        value = json.loads(key.read_bytes())
        value["phases"][0]["control_calls"] = self.secret
        key.write_text(json.dumps(value))
        row.pop("truthSha256")
        self.save()
        html = report.generate(self.root).read_text(encoding="utf-8")
        self.assertIn("3 из 4", html)
        self.assertNotIn("secret", html)

    def test_paths_stay_private(self) -> None:
        target = self.root / "other"
        target.write_text("unchanged")
        (self.private / "review.html").symlink_to(target)
        report.generate(self.root)
        self.assertEqual(target.read_text(), "unchanged")
        self.rows[0]["id"] = "../other"
        self.save()
        with self.assertRaises(ValueError):
            report.generate(self.root)
        self.rows[0]["id"] = "a" * 16
        (self.private / self.rows[0]["id"]).symlink_to(self.root, target_is_directory=True)
        self.save()
        with self.assertRaises(ValueError):
            report.generate(self.root)
