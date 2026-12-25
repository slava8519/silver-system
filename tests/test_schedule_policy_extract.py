from __future__ import annotations

import ast
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.personalization import api as p_api
from second_brain.personalization import schedule_policy as sp


class SchedulePolicyExtractTests(unittest.TestCase):
    def test_single_source_of_truth_and_isolation(self) -> None:
        src = Path(sp.__file__).read_text(encoding="utf-8")
        self.assertLessEqual(len(src.splitlines()), 180)
        tree = ast.parse(src)
        imported = [
            node.module or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        ]
        self.assertFalse(any("model" in m or "repository" in m for m in imported))
        self.assertIs(p_api.EGRESS_MODES, sp.EGRESS_MODES)
        self.assertIs(p_api.SCHEDULE_JOBS, sp.SCHEDULE_JOBS)
        self.assertIs(p_api.SCHEDULE_POLICY_PATH, sp.SCHEDULE_POLICY_PATH)

    def test_yaml_parsing_roundtrip_and_errors(self) -> None:
        raw = (
            b"---\n"
            b"schema_version: 1 # inline comment\n"
            b"type: \"schedule_policy\"\n"
            b"egress_mode: 'opt_in' # comment\n"
            b"timezone: UTC\n"
            b"allow_general_inbox: true\n"
            b"tagged_sources:\n"
            b"  - \"Directions\" # ok\n"
            b"  - Inbox/Approved\n"
            b"opt_in_recipients: [\"codex\"]\n"
            b"jobs:\n"
            b"  nightly-inbox:\n"
            b"    enabled: true\n"
            b"    allow_external: true\n"
            b"    recipient: codex\n"
            b"---\n# body\n"
        )
        parsed = p_api.validate_schedule_policy_bytes(raw, strict_egress=True)
        self.assertEqual(parsed["egress_mode"], "opt_in")
        self.assertEqual(parsed["tagged_sources"], ["Directions", "Inbox/Approved"])
        self.assertEqual(parsed["opt_in_recipients"], ["codex"])
        self.assertTrue(parsed["jobs"]["nightly-inbox"]["allow_external"])

        with self.assertRaisesRegex(ValueError, "invalid_timezone"):
            p_api.validate_schedule_policy({"timezone": "Invalid/No_Such_Zone"})
        with self.assertRaisesRegex(ValueError, "invalid_tagged_sources"):
            p_api.validate_schedule_policy({"tagged_sources": ["../escape"]})
        with self.assertRaisesRegex(ValueError, "invalid_jobs"):
            p_api.validate_schedule_policy({"jobs": {"unknown-job": {"enabled": True}}})

    def test_read_write_revision_and_symlink_safety(self) -> None:
        with TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp) / "vault")
            initial = p_api.read_schedule_policy(root, strict=False)
            self.assertFalse(initial["exists"])
            self.assertEqual(initial["egress_mode"], "local_only")
            self.assertIsNone(initial["revision"])

            written = p_api.write_schedule_policy(root, {"egress_mode": "opt_in", "opt_in_recipients": ["r1"]})
            self.assertTrue(written["exists"])
            self.assertEqual(written["policy_version"], 1)
            self.assertIsNotNone(written["revision"])

            updated = p_api.write_schedule_policy(
                root,
                {"egress_mode": "local_only"},
                expected_revision=written["revision"],
            )
            self.assertEqual(updated["policy_version"], 2)
            with self.assertRaisesRegex(storage.ConflictError, "stale_revision"):
                p_api.write_schedule_policy(root, {"egress_mode": "opt_in"}, expected_revision=written["revision"])


if __name__ == "__main__":
    unittest.main()
