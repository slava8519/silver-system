from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import storage
from second_brain.reports import api as reports
from second_brain.reports.report_defaults import BUILTIN_TEMPLATES


ADDITIONAL_FORMATS = ("meeting-summary", "decision-brief", "test-results", "project-status", "retrospective")


class ReportTemplateCleanup(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "Vault"

    def test_clean_install_exposes_all_starter_formats(self):
        storage.initialize(self.root)
        before = set(self.root.rglob("*.md"))
        starters = {key: reports.get_template(self.root, key) for key in BUILTIN_TEMPLATES}
        catalog = {item["id"] for item in reports.list_templates(self.root)["items"]}
        self.assertTrue(set(ADDITIONAL_FORMATS).issubset(catalog))
        self.assertEqual(set(self.root.rglob("*.md")), before)
        self.assertEqual(reports.list_issues(self.root)["total"], 0)
        self.assertEqual(reports.list_series(self.root)["total"], 0)
        for key, original in starters.items():
            self.assertEqual(reports.get_template(self.root, key), original)
