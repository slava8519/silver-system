"""A report must not turn a private Inbox observation into shared evidence."""

from __future__ import annotations

from second_brain.core import storage
from second_brain.inbox import api as inbox
from second_brain.reports import reports

if __package__:
    from .reports_fixture import ReportsFixture
else:
    from reports_fixture import ReportsFixture


class ReportSourcePrivacyTests(ReportsFixture):
    def setUp(self) -> None:
        super().setUp()
        self.secret = "VioletPrivate"
        self.public = "Общий вывод встречи."
        self.raw = f"## {self.secret}\r\n{self.public}\r\n".encode("utf-8-sig")
        self.item = inbox.Capture(self.root).save_file("Заметка.md", self.raw)
        self.digest = self.item["revision"]
        self.original = f"Sources/Originals/{self.digest}.md"
        self.twin = "Sources/Originals/Import/Запись.md"
        (self.root / self.twin).parent.mkdir()
        (self.root / self.twin).write_bytes(self.raw)

    def review(self) -> None:
        direction = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        inbox.Inbox(self.root).process({
            "path": self.item["path"], "revision": self.digest, "person": dict(name="Ася", new=True),
            "facts": [dict(kind="observation", direction=direction, visibility="personal", line=1, text=self.secret)],
        })

    def test_shared_evidence_hides_private_context_and_blocks_private_quotes_and_receipts(self) -> None:
        self.review()
        for path in (self.original, self.twin, "Archive/Inbox/Заметка.md"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.issue(request_id="private-" + path, sources=[dict(path=path, line=1)])
                issue = self.issue(request_id="public-" + path, sources=[dict(path=path, line=2)])
                source = reports.read_issue_source(self.root, issue["id"], 0)
                self.assertTrue(source["available"])
                self.assertIn(self.public, str(source))
                self.assertNotIn(self.secret, str(source))
                self.assertNotIn(self.secret, str(issue))
        receipt = f"Sources/Processed/{self.digest}.md"
        with self.assertRaises(ValueError):
            self.issue(request_id="receipt", sources=[dict(path=receipt, line=2)])

    def test_later_private_decision_hides_stored_quote_in_source_response_without_rewriting_history(self) -> None:
        saved = self.issue(sources=[dict(path=self.twin, line=1)])
        path = self.root / saved["path"]
        before = path.read_bytes()
        self.review()
        proof = reports.read_issue_source(self.root, saved["id"], 0)
        self.assertFalse(proof["available"])
        self.assertEqual(proof["lines"], [])
        self.assertNotIn(self.secret, str(proof))
        self.assertNotIn(self.secret, str(reports.get_issue(self.root, saved["id"])["sources"]))
        self.assertEqual(path.read_bytes(), before)
        (self.root / self.twin).unlink()
        self.assertNotIn(self.secret, str(reports.read_issue_source(self.root, saved["id"], 0)))

    def test_removed_content_addressed_original_cannot_reveal_a_later_private_decision(self) -> None:
        (self.root / self.original).write_bytes(self.raw)
        saved = self.issue(sources=[dict(path=self.original, line=1)])
        self.review()
        (self.root / self.original).unlink()
        proof = reports.read_issue_source(self.root, saved["id"], 0)
        self.assertFalse(proof["available"])
        self.assertNotIn(self.secret, str(proof))
