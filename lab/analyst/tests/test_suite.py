"""Dry-run the batch controller, including interrupted and unsuccessful episodes."""
from __future__ import annotations

from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from lab.analyst import runtime, suite


class SuiteTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.output = self.root / "collection"
        self.instances = self.root / "instances"
        self.instances.mkdir()
        self.fail: set[str] = set()
        self.downed: list[str] = []
        for mock in (patch.object(runtime, "BASE", self.instances),
                     patch.object(suite, "invoke", side_effect=self.invoke)):
            mock.start()
            self.addCleanup(mock.stop)

    def invoke(self, name: str, action: str, *args: str) -> None:
        self.assertRegex(name, r"^test-[a-f0-9]{16}$")
        path = self.instances / name
        if action == "up":
            path.mkdir()
            for source in ("verified", "instance"):
                runtime.write(path / f"{source}.json", {"private": True})
        if action in self.fail:
            raise RuntimeError("interrupted")
        if action == "run":
            self.assertEqual(args[0], "--case")
            self.assertIn("--quick", args)
            times = dict(start="1", end="2")
            runtime.write(path / "truth.json", dict(**times, case=args[1], state="ready"))
            runtime.write(path / "evidence.json", dict(question=times))
        if action == "down":
            self.assertEqual(args, ("--purge",))
            self.downed.append(name)
            shutil.rmtree(path)

    def test_blind_packets_are_separate_and_ephemeral_labs_are_removed(self) -> None:
        sentinel = self.instances / "demo"
        sentinel.mkdir()
        summary = suite.run_suite(self.output, "extended", True, 2)
        self.assertTrue(summary["passed"])
        self.assertEqual(summary["verified"], 4)
        self.assertTrue(summary["requires_analyst_review"])
        manifest = runtime.read(Path(summary["report"]))
        self.assertEqual({row["case"] for row in manifest["episodes"]}, set(suite.EXTENDED))
        self.assertEqual(len(set(self.downed)), 4)
        self.assertEqual(list(self.instances.iterdir()), [sentinel])
        for item in manifest["episodes"]:
            key = self.output / "private" / item["id"] / "truth.json"
            packet = self.output / "packets" / (item["id"] + ".json")
            self.assertEqual(item["case"], runtime.read(key)["case"])
            self.assertEqual(set(runtime.read(packet)), {"question"})
            self.assertEqual(item["bytes"], packet.stat().st_size)
        with self.assertRaises(FileExistsError):
            suite.run_suite(self.output, "basic", True, 1)

    def test_failed_checks_are_counted_and_removed(self) -> None:
        self.fail.add("run")
        summary = suite.run_suite(self.output, "all", True, 1)
        self.assertFalse(summary["passed"])
        self.assertEqual(summary["verified"], 0)
        self.assertEqual(summary["cleaned"], 8)
        self.assertEqual(list((self.output / "packets").iterdir()), [])

    def test_cleanup_error_keeps_explicit_recovery_instructions(self) -> None:
        self.fail.add("down")
        summary = suite.run_suite(self.output, "basic", True, 1)
        self.assertFalse(summary["passed"])
        self.assertEqual(summary["cleaned"], 0)
        for item in runtime.read(Path(summary["report"]))["episodes"]:
            self.assertIn("--run " + item["name"] + " --purge", item["cleanupCommand"])
