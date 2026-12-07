"""Language choices for the built-in report editions, their references and user-authored text."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from second_brain.interfaces.web import report_web
from second_brain.core import storage
from second_brain.reports import api as reports
from second_brain.reports.report_defaults import BUILTIN_TEMPLATES, BUILTIN_TEMPLATES_EN


class ReportLanguageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        storage.initialize(self.root, language="en")

    def test_all_english_formats_and_search_in_an_empty_vault(self):
        self.assertEqual(list(BUILTIN_TEMPLATES), list(BUILTIN_TEMPLATES_EN))
        self.assertEqual(len(BUILTIN_TEMPLATES_EN), 11)
        page = report_web.read(self.root, "templates", {})
        self.assertEqual(page["total"], 11)
        for identifier, expected in BUILTIN_TEMPLATES_EN.items():
            with self.subTest(identifier=identifier):
                record = report_web.read(self.root, "template", {"id": identifier})
                alternative = report_web.read(self.root, "template", {"id": identifier}, language="ru")
                self.assertEqual(record["id"], alternative["id"])
                self.assertNotEqual(record["revision"], alternative["revision"])
                for key in ("title", "audience", "guidance", "body"):
                    self.assertTrue(record[key].strip())
                    self.assertEqual(record[key], expected[key])
                    self.assertNotRegex(record[key], "[А-Яа-яЁё]")
                hits = report_web.read(self.root, "templates", {"match": expected["title"].swapcase()})
                self.assertIn(identifier, [item["id"] for item in hits["items"]])
                self.assertEqual(record["history"], [{"title": record["title"], "version": 1}])
        self.assertFalse((self.root / reports.TEMPLATES).exists())

    def test_read_in_english_save_via_russian_vault_and_edit_citations(self):
        russian = self.root / "russian"
        storage.initialize(russian)
        shown = report_web.read(russian, "template", {"id": "test-results"}, language="en")
        russian_revision = reports.get_template(russian, shown["id"])["revision"]
        fact = "Restoration took five minutes."
        evidence = storage.create(russian, "note", "Restore log", fact)
        ref = {"path": evidence.relative_to(russian).as_posix(), "line": storage.read_record(evidence)["body_start"],
               "quote": fact}
        payload = {"title": "Restore test", "body": "Restoration finished within the agreed window.",
                   "templateId": shown["id"], "templateVersion": 1, "templateRevision": shown["revision"],
                   "sources": [ref], "requestId": "restore"}
        issue = report_web.write(russian, "issue", payload, language="en")
        self.assertEqual(issue["templateRevision"], shown["revision"])
        path = russian / reports.get_template(russian, shown["id"])["path"]
        original = path.read_bytes()
        self.assertEqual(sha256(original).hexdigest(), shown["revision"])
        for language in ("ru", "en"):
            reread = report_web.read(russian, "template", {"id": shown["id"]}, language=language)
            self.assertEqual((reread["revision"], reread["body"]), (shown["revision"], shown["body"]))
        raw_issue = (russian / issue["path"]).read_text()
        self.assertIn("## Supporting evidence", raw_issue)
        self.assertIn("Report template —", raw_issue)
        self.assertNotRegex(raw_issue, "[А-Яа-яЁё]")
        self.assertTrue(report_web.write(russian, "issue", payload, language="ru")["replayed"])
        with self.assertRaises(storage.ConflictError):
            report_web.write(russian, "issue", {**payload, "requestId": "second", "templateRevision": russian_revision})
        # Change the evidence list using the other interface language. The Markdown keeps its original labels.
        edited = report_web.write(russian, "edit", {"id": issue["id"], "revision": issue["revision"],
                                                    "body": payload["body"], "sources": []}, language="ru")
        again = report_web.write(russian, "edit", {"id": issue["id"], "revision": edited["revision"],
                                                  "body": payload["body"], "sources": [ref]}, language="ru")
        self.assertEqual(reports.get_issue(russian, again["id"])["sources"][0]["quote"], fact)
        self.assertIn("## Supporting evidence", (russian / again["path"]).read_text())
        self.assertEqual(path.read_bytes(), original)

    def test_template_edit_in_other_language_preserves_parent_and_custom_editions(self):
        shown = reports.get_template(self.root, "decision-brief", language="ru")
        fields = {key: shown[key] for key in ("title", "audience", "guidance", "body")}
        unchanged = report_web.write(self.root, "template", {**fields, "id": shown["id"], "revision": shown["revision"]})
        self.assertEqual(unchanged, shown)
        edited = reports.save_template(self.root, **{**fields, "title": "Mixed: заметки"}, id=shown["id"],
                                       revision=shown["revision"])
        self.assertEqual(edited["version"], 2)
        previous = reports.get_template(self.root, shown["id"], 1)
        self.assertEqual((previous["title"], previous["revision"]), (shown["title"], shown["revision"]))
        custom = reports.save_template(self.root, **fields, request_id="notes")
        for record in (edited, custom):
            for language in ("ru", "en"):
                self.assertEqual(reports.get_template(self.root, record["id"], language=language), record)

    def test_first_use_freezes_one_reviewed_edition_across_concurrent_languages(self):
        identifier = "free-report"
        selected = {lang: reports.get_template(self.root, identifier, language=lang) for lang in ("ru", "en")}

        def write(lang):
            try:
                return reports.save_issue(self.root, title=lang, body="Results are available.",
                                          template_id=identifier, template_version=1,
                                          template_revision=selected[lang]["revision"], language=lang)
            except storage.ConflictError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            successes = [issue for issue in pool.map(write, ("ru", "en")) if issue]
        self.assertEqual(len(successes), 1)
        saved = reports.get_template(self.root, identifier, 1)
        self.assertEqual(successes[0]["templateRevision"], saved["revision"])
        self.assertEqual(saved["body"], selected[successes[0]["title"]]["body"])

    def test_first_series_in_english_and_existing_russian_editions(self):
        for lang, identifier in (("ru", "meeting-agenda"), ("en", "project-status")):
            before = reports.get_template(self.root, identifier, language=lang)
            series = report_web.write(self.root, "series", {"title": "Schedule", "templateId": identifier,
                                                            "cadence": "weekly", "start": "2026-11-02"}, language=lang)
            saved = reports.get_template(self.root, series["templateId"], language="en")
            self.assertEqual(saved["revision"], before["revision"])
            self.assertEqual(saved["title"], before["title"])
