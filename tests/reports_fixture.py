from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from second_brain.core import storage
from second_brain.reports import reports



class ReportsFixture(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Vault")
        self.archive = self.root / "Reports"
        self.form = {"title": "Итог пробы", "audience": "Парфюмер", "guidance": "Укажите условия.",
                     "body": "## Наблюдение"}
        self.payload = {"title": "Ольховая проба", "template_id": "free-report", "template_version": 1,
                        "body": "На блоттере различим запах ольхи.", "request_id": "alder"}
        self.calendar = {"title": "Совет дома", "template_id": "meeting-agenda", "cadence": "weekly",
                         "start": "2026-11-02", "request_id": "home"}

    def issue(self, **kwargs):
        return reports.save_issue(self.root, **{**self.payload, **kwargs})

    def series(self, **kwargs):
        return reports.create_series(self.root, **{**self.calendar, **kwargs})

    def period(self, series, start, end, **kwargs):
        return self.issue(series_id=series["id"], template_id=series["templateId"], start=start, end=end, **kwargs)

    @contextmanager
    def unchanged(self):
        def snapshot():
            return {p: p.read_bytes() for p in self.root.rglob("*.md") if not p.is_symlink()}
        before = snapshot()
        yield
        self.assertEqual(snapshot(), before)
