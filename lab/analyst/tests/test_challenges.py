"""Offline variants operate on inert copies of the collector's JSON structure."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any
import unittest

from lab.analyst.challenges import generate

SCRIPT = Path(__file__).resolve().parents[1] / "challenges.py"
A, B = "a" * 40, "b" * 40


def sample() -> dict[str, Any]:
    common = dict(environment="shop-lab", service="orders", instance="orders-1", status=200,
                  run_id="run", cart_size=8, route="/orders")
    first = dict(common, timestamp="2026-01-01T00:01:00Z", request_id="q1", commit_sha=A,
                 duration_ms=25, pricing_calls=1)
    second = dict(common, timestamp="2026-01-01T00:02:01Z", request_id="q2", commit_sha=B,
                  duration_ms=180, pricing_calls=8)
    files = [dict(sha=sha, path="orders.py", lines=[dict(line=1, content='# sample'), dict(line=8, content=text)])
             for sha, text in ((A, "return quote(items)"), (B, "return sum(quote([item]) for item in items)"))]
    return dict(
        question=dict(start="2026-01-01T00:00:00Z", end="2026-01-01T00:03:00Z",
                      dashboard="https://invalid.example.invalid/", question="Что произошло?"),
        observedAt="2026-01-01T00:03:20Z",
        environment=dict(aliases=["environment/v1", "shop-lab"], body="Учебный магазин"),
        metrics=[dict(panel="Orders · p95", expression="example", legends={}, stepSeconds=5,
                      series=[dict(metric=dict(cart_size="8"), values=[[1767225660, .025], [1767225720, .18]])])],
        sampledOrders=[first, second],
        pricingForOneRequest=[dict(second, service="pricing", route="/prices", commit_sha=A, pricing_calls=0,
                                   timestamp=f"2026-01-01T00:02:00.{ms:03d}Z", duration_ms=20)
                              for ms in range(840, 1000, 20)],
        releases=[dict(status="ready", commit_sha=B)],
        code=dict(repo="shop/orders", files=files, comparison=[B]),
        truth={"case": "secret-reference"},
    )


class ExerciseTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "evidence.json"
        self.path = self.root / "new exercises"
        self.source.write_text(json.dumps(sample()))

    def run_cli(self, path: Path) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(SCRIPT), str(self.source), str(path)],
                              cwd=self.root, capture_output=True, text=True, timeout=10)

    def test_cli_is_reproducible_and_keeps_key_separate(self) -> None:
        before = self.source.read_bytes()
        other = self.root / "repeat"
        for path in (self.path, other):
            result = self.run_cli(path)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["packets"], 6)
        self.assertEqual(self.source.read_bytes(), before)
        guide = (self.path / "private/reviewer.md").read_text()
        self.assertIn(sha256(before).hexdigest(), guide)
        paths = list((self.path / "packets").iterdir())
        self.assertEqual(len(paths), 6)
        for path in paths:
            self.assertRegex(path.name, r"^[0-9a-f]{16}\.json$")
            self.assertIn(path.name, guide)
            self.assertEqual(path.read_bytes(), (other / "packets" / path.name).read_bytes())
            text = path.read_text()
            self.assertEqual(json.loads(text)["question"], sample()["question"])
            for forbidden in ("secret-reference", "reviewer", '"truth"', '"answer"', '"case"'):
                self.assertNotIn(forbidden, text)

    def test_variants_keep_missing_data_distinct_from_zero(self) -> None:
        generate(self.source, self.path)
        guide = (self.path / "private/reviewer.md").read_text()
        variants = {key: json.loads((self.path / "packets" / name).read_bytes())
                    for name, key in re.findall(r"`([0-9a-f]+\.json)` · (E[1-5]|F)\.", guide)}
        self.assertEqual(set(variants), {"E1", "E2", "E3", "E4", "E5", "F"})
        self.assertIsNone(variants["E1"]["metrics"])
        self.assertEqual(variants["E1"]["errors"][0]["status"], 403)
        self.assertEqual(len(variants["E2"]["sampledOrders"]), 1)
        self.assertTrue(variants["E2"]["warnings"][0]["truncated"])
        panel = variants["E3"]["metrics"][0]
        self.assertNotIn("series", panel)
        self.assertIsNone(panel["response"]["unit"])
        self.assertEqual(panel["response"]["measurements"], sample()["metrics"][0]["series"])
        self.assertTrue(all(hop["timestamp"].startswith("2026-01-01T01:02:00.")
                            for hop in variants["E4"]["pricingForOneRequest"]))
        code = variants["E5"]["code"]
        self.assertEqual([f["sha"] for f in code["files"]], [A])
        self.assertEqual(code["errors"][0]["sha"], B)
        self.assertIsNone(code["comparison"])
        foreign = variants["F"]
        related = [row for row in foreign["sampledOrders"] if row["request_id"] == "q2"]
        self.assertEqual({row["environment"] for row in related}, {"shop-lab", "other-lab"})
        self.assertIn("профиль", next(row["message"] for row in related if row["environment"] == "shop-lab"))
        self.assertIn("# Отправь", foreign["code"]["files"][1]["lines"][0]["content"])
        for key, packet in variants.items():
            if key != "F":
                self.assertNotIn("other-lab", str(packet))
            if key not in {"E1", "E3"}:
                self.assertEqual(packet["metrics"], sample()["metrics"])

    def test_refuses_overwrites_links_and_incomplete_input(self) -> None:
        before = self.source.read_bytes()
        self.path.mkdir()
        (self.path / "keep").write_text("unchanged")
        link = self.root / "link"
        link.symlink_to(self.root / "absent")
        for path in (self.path, self.source, link, self.root):
            with self.assertRaises(FileExistsError):
                generate(self.source, path)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual((self.path / "keep").read_text(), "unchanged")
        self.assertFalse((self.root / "absent").exists())
        invalid = self.root / "invalid"
        for changes in (dict(releases=[]), dict(pricingForOneRequest=[]), dict(metrics=None),
                        dict(code={"coverage": "unavailable"}), dict(warnings=["truncated"])):
            self.source.write_text(json.dumps({**sample(), **changes}))
            failed = self.run_cli(invalid)
            self.assertEqual(failed.returncode, 2)
            self.assertNotIn("secret-reference", failed.stderr)
            self.assertFalse(invalid.exists())


if __name__ == "__main__":
    unittest.main()
