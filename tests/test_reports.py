from concurrent.futures import ThreadPoolExecutor
import json
from hashlib import sha256
from unittest.mock import patch
from second_brain.core import storage
from second_brain.projects import api as project_updates
from second_brain.reports import reports

if __package__:
    from .reports_fixture import ReportsFixture
else:
    from reports_fixture import ReportsFixture


class Reports(ReportsFixture):
    def test_project_brief_in_report_rechecks_the_primary_source(self):
        fact = "Основной стенд принят."
        claim = "Принять основной стенд."
        note = storage.create(self.root, "note", "Протокол", fact)
        original = note.read_bytes()
        ref = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        for title in ("Работа", "Итог двух проектов"):
            project = storage.create(self.root, "project", title)
            record = storage.read_record(project)
            project_updates.write_update(self.root, record["id"], field="brief", text=claim,
                                         sources=[{**ref, "quote": fact if title == "Работа" else claim}],
                                         revision=record["revision"])
            current = project_updates.read_updates(self.root, record["id"])["brief"]
            ref = {"path": project.relative_to(self.root).as_posix(), "line": current["line"], "quote": claim}
        issue = self.issue(sources=[ref], draft=True)
        self.assertTrue(issue["sources"][0]["available"])
        note.write_bytes(original.replace(fact.encode(), "Приёмка отложена.".encode()))
        source = reports.read_issue_source(self.root, issue["id"], 0)
        self.assertEqual((source["available"], source["quote"], source["lines"]), (False, claim, []))
        with self.assertRaises(storage.ConflictError):
            reports.finalize_issue(self.root, issue["id"], revision=issue["revision"])
        with self.assertRaises(storage.ConflictError):
            self.issue(sources=[ref], request_id="direct-save")
        note.write_bytes(original)
        self.assertEqual(reports.finalize_issue(self.root, issue["id"], revision=issue["revision"])["editorialStatus"], "final")

    def test_hidden_report_quote_requires_review_but_safe_relocation_and_restoration_work(self):
        title, fact = "Основание.md", "Подтвердили решение."
        path = self.root / "Notes" / title
        path.write_text("# Итог\n" + fact + "\n")
        ref = {"path": "Notes/" + title, "line": 2, "quote": fact}
        issue = self.issue(sources=[ref], draft=True)
        for start, end in (("<!--", "-->"), ("~~~md", "~~~"), ("%%", "%%")):
            with self.subTest(start=start):
                path.write_text("# Итог\n"+ start +"\n"+ fact +"\n"+ end +"\n")
                self.assertFalse(reports.read_issue_source(self.root, issue["id"], 0)["available"])
                with self.assertRaises(storage.ConflictError):
                    self.issue(sources=[{**ref, "line": 3}], request_id="hidden-source")
                with self.assertRaises(storage.ConflictError):
                    reports.finalize_issue(self.root, issue["id"], revision=issue["revision"])
        path.write_text("# Итог\n\n"+fact+"\n")
        self.assertEqual(reports.read_issue_source(self.root, issue["id"], 0)["line"], 3)
        path.write_text("# Итог\n"+fact+" <!-- черновая правка -->\n")
        shown = self.issue(sources=[ref], request_id="visible-excerpt")
        self.assertTrue(shown["sources"][0]["available"])
        with self.assertRaises(storage.ConflictError):
            self.issue(sources=[{**ref, "quote":"черновая правка"}], request_id="hidden-excerpt")
        reports.finalize_issue(self.root, issue["id"], revision=issue["revision"], reviewed_unavailable=[1])

    def test_project_brief_backed_by_an_inbox_original_uses_its_contents_and_format(self):
        fact = "Ответ согласован."
        for ext, text, line, valid in (("md", "<!-- Черновик\n"+fact+"\n-->\n", 2, False),
                                      ("txt", "~~~\n"+fact+"\n~~~\n", 2, True)):
            with self.subTest(ext=ext):
                original = self.root/"Sources"/"Originals"/(sha256(text.encode()).hexdigest()+"."+ext)
                original.write_text(text)
                project = storage.create(self.root, "project", "Проверка оригинала "+ext)
                record = storage.read_record(project)
                project_updates.write_update(self.root, record["id"], field="brief", text=fact,
                                             sources=[{"path": original.relative_to(self.root).as_posix(),
                                                       "line": line, "quote": fact}], revision=record["revision"])
                brief = project_updates.read_updates(self.root, record["id"])["brief"]
                ref = {"path": project.relative_to(self.root).as_posix(), "line": brief["line"]}
                if valid:
                    issue = self.issue(sources=[ref], draft=True)
                    original.unlink()
                    self.assertFalse(reports.get_issue(self.root, issue["id"])["sources"][0]["available"])
                    original.write_text(text)
                    self.assertTrue(reports.get_issue(self.root, issue["id"])["sources"][0]["available"])
                else:
                    with self.assertRaises(storage.ConflictError):
                        self.issue(sources=[ref])

    def test_unrelated_duplicate_issue_leaves_catalog_series_and_unique_issues_available(self):
        series = self.series()
        original = self.period(series, "2026-11-02", "2026-11-08")
        independent = self.issue(request_id="another", title="Самостоятельный выпуск")
        copy = self.archive / "Вторая копия.md"
        copy.write_bytes((self.root / original["path"]).read_bytes())
        listing = reports.list_issues(self.root)
        self.assertEqual([row["id"] for row in listing["items"]], [independent["id"]])
        paths = [original["path"], copy.relative_to(self.root).as_posix()]
        self.assertEqual(listing["conflicts"], [{"id": original["id"], "paths": sorted(paths)}])
        self.assertEqual(reports.list_series(self.root)["items"][0]["nextStart"], "2026-11-09")
        self.assertEqual(reports.get_issue(self.root, independent["id"])["id"], independent["id"])
        with self.assertRaises(storage.ConflictError) as error:
            reports.get_issue(self.root, original["id"])
        for path in paths:
            self.assertIn(path, str(error.exception))

    def test_finalization_rejects_replacing_prose_with_the_issues_own_template_version(self):
        template = reports.get_template(self.root, "weekly-direction", 1)
        issue = self.issue(template_id=template["id"], draft=True)
        reports.save_template(self.root, **self.form, id=template["id"], revision=template["revision"])
        edit = reports.edit_issue(self.root, issue["id"], revision=issue["revision"], body=template["body"])
        with self.unchanged(), self.assertRaisesRegex(ValueError, "Заполните шаблон"):
            reports.finalize_issue(self.root, issue["id"], revision=edit["revision"])
        original = self.root / reports.get_template(self.root, template["id"], 1)["path"]
        previous_bytes = original.read_bytes()
        original.write_bytes(previous_bytes + b"\nManual edit.\n")
        with self.unchanged(), self.assertRaisesRegex(storage.ConflictError, "шаблона"):
            reports.finalize_issue(self.root, issue["id"], revision=edit["revision"])
        original.write_bytes(previous_bytes)
        self.assertEqual(reports.get_issue(self.root, issue["id"])["editorialStatus"], "draft")
        filled = reports.edit_issue(self.root, issue["id"], revision=edit["revision"], body=issue["body"])
        final = reports.finalize_issue(self.root, issue["id"], revision=filled["revision"])
        self.assertEqual(final["editorialStatus"], "final")
        with self.unchanged(), self.assertRaisesRegex(ValueError, "Заполните шаблон"):
            reports.edit_issue(self.root, issue["id"], revision=final["revision"], body=template["body"])

    def test_finalization_rechecks_sources_and_records_only_reviewed_unavailable_sources(self):
        path = storage.create(self.root, "note", "Замер отчёта", body="Получено 7 из 10.")
        line = storage.read_record(path)["body_start"]
        issue = self.issue(draft=True, sources=[{"path":path.relative_to(self.root).as_posix(), "line":line}])
        path.write_text(path.read_text().replace("7 из 10", "3 из 10"))
        with self.assertRaises(storage.ConflictError):
            reports.finalize_issue(self.root, issue["id"], revision=issue["revision"])
        saved = reports.get_issue(self.root, issue["id"])
        self.assertEqual((saved["revision"], saved["editorialStatus"], saved["sources"][0]["available"]),
                         (issue["revision"], "draft", False))
        reports.finalize_issue(self.root, issue["id"], revision=issue["revision"], reviewed_unavailable=[1])
        final = reports.get_issue(self.root, issue["id"])
        self.assertEqual(final["finalizedUnavailable"], "1")
        signed = (self.root / final["path"]).read_text().splitlines()
        content_hash = json.loads(next(line.split(": ", 1)[1] for line in signed if line.startswith("finalized_hash:")))
        no_op = reports.edit_issue(self.root, issue["id"], revision=final["revision"], body=final["body"])
        self.assertEqual(no_op["revision"], final["revision"])
        edited = reports.edit_issue(self.root, issue["id"], revision=final["revision"], body="Перепроверено ещё раз.")
        draft = reports.get_issue(self.root, issue["id"])
        self.assertEqual(draft["editorialStatus"], "draft")
        self.assertNotIn("finalizedAt", draft)
        self.assertNotIn("finalizedUnavailable", draft)
        previous = next(line for line in (self.root / draft["path"]).read_text().splitlines()
                        if line.startswith("# Предыдущее утверждение: "))
        self.assertEqual(json.loads(previous.split(": ", 1)[1]),
                         {"revision": final["revision"], "contentHash": content_hash,
                          "finalizedAt": final["finalizedAt"], "finalizedUnavailable": "1"})
        with self.assertRaises(storage.ConflictError):
            reports.finalize_issue(self.root, issue["id"], revision=edited["revision"])
        reports.finalize_issue(self.root, issue["id"], revision=edited["revision"], reviewed_unavailable=[1])

    def test_future_issue_isolated_in_issue_and_series_catalogs(self):
        broken = self.issue()
        path = self.root / broken["path"]
        raw = path.read_bytes()
        good = self.issue(title="Исправный выпуск", request_id="other-issue")
        series = reports.create_series(self.root, **self.calendar)
        path.write_bytes(raw.replace(b'schema_version: 1', b'schema_version: 2', 1))
        for page in (reports.list_series(self.root), reports.list_issues(self.root),
                     reports.list_issues(self.root, match="Исправный")):
            self.assertEqual(page["total"], 1)
            self.assertEqual(page["warnings"][0]["path"], broken["path"])
        self.assertEqual(reports.get_issue(self.root, good["id"])["id"], good["id"])
        self.assertEqual(reports.get_series(self.root, series["id"])["id"], series["id"])
        with self.assertRaises(storage.UnsupportedSchema):
            reports.get_issue(self.root, broken["id"])
        path.write_bytes(raw)
        self.assertNotIn("warnings", reports.list_series(self.root))
        self.assertEqual(reports.list_issues(self.root)["total"], 2)

    def test_discovery_is_read_only_and_pages_are_compact(self):
        with self.unchanged():
            page = reports.list_templates(self.root, limit=1)
            self.assertEqual((page["total"], page["nextOffset"], page["truncated"]),
                             (len(reports.BUILTIN_TEMPLATES), 1, True))
            self.assertNotIn("body", page["items"][0])
            self.assertNotIn("guidance", page["items"][0])
            template = reports.get_template(self.root, "team-digest")
            self.assertEqual(template["history"], [{"version": 1, "title": template["title"]}])
            self.assertIsNone(template["path"])
            self.assertFalse((self.root / reports.TEMPLATES).exists())
            self.assertEqual(reports.list_issues(self.root)["total"], 0)
            self.assertEqual(reports.list_series(self.root)["total"], 0)

    def test_unreadable_latest_template_does_not_hide_other_templates_or_replace_it_with_an_old_version(self):
        broken = reports.save_template(self.root, **self.form, request_id="broken")
        latest = reports.save_template(self.root, **{**self.form, "body": "Вторая версия"},
                                       id=broken["id"], revision=broken["revision"])
        good = reports.save_template(self.root, **self.form, request_id="good")
        path = self.root / latest["path"]
        path.write_bytes(path.read_bytes().replace(b"schema_version: 1", b"schema_version: 2", 1))
        with self.unchanged():
            page = reports.list_templates(self.root, origin="custom", limit=1)
            self.assertEqual([row["id"] for row in page["items"]], [good["id"]])
            self.assertEqual((page["total"], page["warningCount"], page["warnings"][0]["path"]),
                             (1, 1, latest["path"]))
            self.assertNotIn("warnings", reports.list_templates(self.root, origin="builtin"))
            older = reports.get_template(self.root, broken["id"], 1)
            self.assertEqual(older["history"], broken["history"])
            self.assertEqual(older["latestVersion"], 2)
            self.assertEqual(older["warnings"][0]["path"], latest["path"])
            with self.assertRaises(storage.UnsupportedSchema):
                reports.get_template(self.root, broken["id"])
            with self.assertRaises(storage.UnsupportedSchema):
                reports.save_template(self.root, **self.form, id=broken["id"], revision=broken["revision"])

    def test_unreadable_old_template_allows_reading_and_revising_the_current_version(self):
        first = reports.save_template(self.root, **self.form, request_id="history")
        current = reports.save_template(self.root, **{**self.form, "body": "Вторая версия"},
                                        id=first["id"], revision=first["revision"])
        path = self.root / first["path"]
        path.write_text("invalid template")
        read = reports.get_template(self.root, first["id"])
        self.assertEqual((read["revision"], read["warnings"][0]["path"]), (current["revision"], first["path"]))
        saved = reports.save_template(self.root, **self.form, id=first["id"], revision=read["revision"])
        self.assertEqual([row["version"] for row in saved["history"]], [3, 2])
        self.assertEqual(saved["warnings"][0]["path"], first["path"])
        self.assertEqual(path.read_text(), "invalid template")

    def test_builtin_version_is_frozen_across_program_updates(self):
        original = reports.get_template(self.root, "free-report")
        saved = self.issue(template_revision=original["revision"])
        previous = reports.get_template(self.root, "free-report", 1)
        path = self.root / previous["path"]
        self.assertEqual(original["revision"], previous["revision"])
        with patch.dict(reports.BUILTIN_TEMPLATES, {"free-report": {**self.form, "body": "## Новая структура"}}):
            self.assertEqual(reports.get_template(self.root, "free-report", 1), previous)
            self.assertFalse(reports.get_issue(self.root, saved["id"])["templateChanged"])
        path.write_text(path.read_text() + "\nРучная правка вне редактора.\n")
        reread = reports.get_issue(self.root, saved["id"])
        self.assertTrue(reread["templateChanged"])
        self.assertEqual(reread["templateRevision"], previous["revision"])
        with self.unchanged(), self.assertRaises(storage.ConflictError):
            self.issue(request_id="different", template_revision=previous["revision"])
        path.unlink()
        self.assertTrue(reports.get_issue(self.root, saved["id"])["templateChanged"])
        self.assertTrue(self.issue()["replayed"])

    def test_historical_issue_without_period_keeps_its_release_date_and_series_calendar(self):
        series = self.series()
        for token, day in (("newer", "2026-10-26"), ("older", "2026-10-19")):
            issue = self.issue(request_id=token, template_id=series["templateId"])
            path = self.root / issue["path"]
            original = path.read_text()
            path.write_text(original.replace("created_at:", 'release_date: "' + day + '"\n'
                                             + 'series_id: "' + series["id"] + '"\ncreated_at:', 1))
        rows = reports.list_issues(self.root, series_id=series["id"])["items"]
        self.assertEqual([r["releaseDate"] for r in rows], ["2026-10-26", "2026-10-19"])
        self.assertTrue(all(r["start"] is None and r["end"] is None for r in rows))
        self.assertEqual(reports.get_series(self.root, series["id"])["nextStart"], series["start"])

    def test_custom_template_history_retry_and_concurrent_changes(self):
        first = reports.save_template(self.root, **self.form, request_id="journal")
        self.assertEqual(reports.save_template(self.root, **self.form, request_id="journal"), first)
        with self.assertRaises(storage.ConflictError):
            reports.save_template(self.root, **{**self.form, "body": "Другое"}, request_id="journal")
        before = (self.root / first["path"]).read_bytes()
        def revise(number):
            try:
                return reports.save_template(self.root, **{**self.form, "body": "## Проба " + str(number)},
                                             id=first["id"], revision=first["revision"])
            except storage.ConflictError:
                return None
        with ThreadPoolExecutor(2) as pool:
            attempts = list(pool.map(revise, (1, 2)))
        current, = [item for item in attempts if item]
        self.assertEqual([v["version"] for v in current["history"]], [2, 1])
        self.assertEqual((self.root / first["path"]).read_bytes(), before)
        self.assertEqual(reports.get_template(self.root, first["id"], 1)["body"], self.form["body"])
        replay = reports.save_template(self.root, **{**self.form, "body": current["body"]}, id=first["id"],
                                       revision=first["revision"])
        self.assertEqual(replay, current)
        saved = self.issue(template_id=first["id"], template_version=1)
        self.assertEqual(saved["templateVersion"], 1)
        self.assertIn("v1.md", (self.root / saved["path"]).read_text())
