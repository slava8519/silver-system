from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import re
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import unquote

from second_brain import storage
from second_brain.citations import line_ref, state_sources
from second_brain.projects import api as project_updates
from second_brain.search.api import WorkspaceQuery
from second_brain.vault_check import check_vault
from second_brain.cycles import Cycles
from second_brain.planning import Planning
from second_brain.reports import reports
from second_brain.reports.api import weekly_review


class Reports(unittest.TestCase):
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

    @contextmanager
    def unchanged(self):
        def snapshot():
            return {p: p.read_bytes() for p in self.root.rglob("*.md") if not p.is_symlink()}
        before = snapshot()
        yield
        self.assertEqual(snapshot(), before)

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

    def test_original_draft_and_separate_evidence_with_rename_line_move_and_change(self):
        sentence = "Ольха раскрылась через час."
        note = storage.create(self.root, "note", "Наблюдение [1]", sentence)
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"],
                  "claim": "Время раскрытия", "quote": "через час"}
        issue = self.issue(sources=[source])
        self.assertEqual(issue["body"], self.payload["body"])
        self.assertEqual(issue["sources"][0]["claim"], source["claim"])
        self.assertTrue(issue["sources"][0]["available"])
        markdown = unquote((self.root / issue["path"]).read_text())
        self.assertIn("../" + source["path"], markdown)
        self.assertIn("Время раскрытия", markdown)
        moved = note.rename(note.with_name("Новое имя.md"))
        moved.write_text(moved.read_text().replace(sentence, "\n" + sentence))
        proof = reports.read_issue_source(self.root, issue["id"], 0)
        self.assertTrue(proof["available"])
        self.assertEqual(proof["line"], source["line"] + 1)
        self.assertEqual(proof["path"], moved.relative_to(self.root).as_posix())
        self.assertTrue(any(line["text"] == sentence and line["n"] == proof["line"] for line in proof["lines"]))
        moved.write_text(moved.read_text().replace("через час", "через два часа"))
        proof = reports.read_issue_source(self.root, issue["id"], 0)
        self.assertFalse(proof["available"])
        self.assertEqual((proof["quote"], proof["lines"]), ("через час", []))

    def test_unmanaged_markdown_with_duplicates_uses_only_unambiguous_moves(self):
        folder = self.root / "Sources/Processed"
        proof = folder / "Наблюдения.md"
        proof.write_text("Контроль\nПроверено\n")
        issue = self.issue(sources=[{"path": proof.relative_to(self.root).as_posix(), "line": 2}])
        proof.write_text("Контроль\n\nПроверено\nПроверено\n")
        self.assertFalse(reports.read_issue_source(self.root, issue["id"], 0)["available"])
        proof.write_text("Контроль\n\nПроверено\n")
        self.assertEqual(reports.read_issue_source(self.root, issue["id"], 0)["line"], 3)

    def test_external_edit_requires_fresh_approval_and_legacy_final_is_identified(self):
        saved = self.issue()
        path = self.root / saved["path"]
        text = "Добавлен результат второго замера."
        path.write_text(path.read_text().replace(saved["body"], text))
        changed = reports.get_issue(self.root, saved["id"])
        self.assertEqual((changed["editorialStatus"], changed["approvalState"]), ("draft", "changed"))
        self.assertNotIn("finalizedAt", changed)
        self.assertEqual(changed["previousFinalizedAt"], saved["finalizedAt"])
        self.assertEqual(reports.list_issues(self.root, status="final")["total"], 0)
        self.assertEqual(reports.list_issues(self.root, status="draft")["items"][0]["id"], saved["id"])
        renewed = reports.finalize_issue(self.root, saved["id"], revision=changed["revision"])
        self.assertNotEqual(renewed["finalizedAt"], saved["finalizedAt"])
        self.assertEqual(renewed, reports.finalize_issue(self.root, saved["id"], revision=renewed["revision"]))
        self.assertIn(saved["finalizedAt"], path.read_text())
        path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                                if not line.startswith("finalized_hash:")))
        old = reports.get_issue(self.root, saved["id"])
        self.assertEqual((old["editorialStatus"], old["approvalState"]), ("final", "legacy"))
        reviewed = reports.finalize_issue(self.root, saved["id"], revision=old["revision"])
        self.assertNotEqual(reviewed["finalizedAt"], old["finalizedAt"])
        self.assertNotIn("approvalState", reports.get_issue(self.root, saved["id"]))

    def test_series_evidence_list_preserves_order_identity_and_unavailable_kept_refs(self):
        series = self.series()
        path = self.root / "Notes/Результаты.md"
        path.write_text("Старт через час.\nФиниш через два часа.\n")
        first = {"path": "Notes/Результаты.md", "line": 1}
        second = {**first, "line": 2}
        issue = self.period(series, "2026-11-02", "2026-11-08", draft=True, sources=[first])
        path.write_text(path.read_text().replace("Старт через час.", "Старт не подтверждён."))
        keep = {"keep": issue["sources"][0]["keep"]}
        with self.assertRaises(ValueError):
            reports.edit_issue(self.root, issue["id"], body="Два замера.", revision=issue["revision"],
                               sources=[keep, {**second, "quote": "другой результат"}])
        self.assertEqual(reports.get_issue(self.root, issue["id"])["revision"], issue["revision"])
        edited = reports.edit_issue(self.root, issue["id"], body="Два замера.", revision=issue["revision"],
                                    sources=[second, keep])
        shown = reports.get_issue(self.root, issue["id"])
        self.assertEqual([s["available"] for s in shown["sources"]], [True, False])
        self.assertEqual([s["line"] for s in shown["sources"]], [2, 1])
        self.assertEqual((shown["id"], shown["seriesId"], shown["end"]), (issue["id"], series["id"], issue["end"]))
        with self.assertRaises(storage.ConflictError):
            reports.edit_issue(self.root, issue["id"], body="Устарело.", revision=issue["revision"], sources=[])
        reports.edit_issue(self.root, issue["id"], body=shown["body"], revision=edited["revision"], sources=[])
        self.assertEqual(reports.get_issue(self.root, issue["id"])["sources"], [])
        self.assertEqual(reports.list_issues(self.root, series_id=series["id"])["total"], 1)

    def test_report_citation_stays_in_the_recorded_section_after_retraction(self):
        path = self.root / "Notes/Sites.md"
        original = "# Trial\n\n## Main\nAccepted.\n\n## Backup\nAccepted.\n"
        path.write_text(original)
        issue = self.issue(draft=True, sources=[{"path": "Notes/Sites.md", "line": 4}])
        def source():
            return reports.read_issue_source(self.root, issue["id"], 0)
        path.write_text(original.replace("Accepted.", "Pending.", 1))
        self.assertFalse(source()["available"])
        self.assertEqual((source()["quote"], source()["sectionTitle"]), ("Accepted.", "Trial › Main"))
        with self.assertRaises(storage.ConflictError):
            reports.finalize_issue(self.root, issue["id"], revision=issue["revision"])
        path.write_text("\n\n" + original)
        self.assertEqual((source()["available"], source()["line"]), (True, 6))
        path.write_text(original.replace("## Main", "## Third"))
        self.assertFalse(source()["available"])

    def test_report_source_does_not_switch_between_sibling_sections_with_the_same_title(self):
        path = self.root / "Notes/Sites.md"
        original = "# Испытания\n\n## Проверка\nПринято.\n\n## Проверка\nПринято.\n"
        path.write_text(original)
        issue = self.issue(draft=True, sources=[{"path": "Notes/Sites.md", "line": 4}])
        source = reports.read_issue_source(self.root, issue["id"], 0)
        self.assertTrue(source["available"])
        path.write_text(original.replace("Принято.", "Ожидаем.", 1))
        self.assertFalse(reports.read_issue_source(self.root, issue["id"], 0)["available"])
        legacy = {k: v for k, v in source.items() if not k.startswith("section")}
        self.assertFalse(reports.report_sources.resolve(self.root, legacy, "")["available"])
        path.write_text("\n" + original)
        self.assertEqual(reports.read_issue_source(self.root, issue["id"], 0)["line"], 5)

    def test_published_issue_keeps_original_and_identifies_the_local_manuscript(self):
        before, after = "Проба выдержана 10 дней.", "Проба выдержана 12 дней."
        original = self.root / "Sources/Originals/Согласованный выпуск.md"
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(("---\r\npublication_status: posted\r\n---\r\n" + before + "\r\n").encode())
        issue = self.issue(body=before)
        path = self.root / issue["path"]
        local = path.read_text().replace('editorial_status: "final"', 'publication_status: posted\npublished_source: "Sources/Originals/Согласованный выпуск.md"')
        path.write_text(local)
        def check(state):
            detail = reports.get_issue(self.root, issue["id"])
            listed = reports.list_issues(self.root, status="posted")["items"][0]
            self.assertEqual((detail["publicationState"], listed["publicationState"]), (state, state))
            self.assertEqual(detail["editorialStatus"], "posted")
            self.assertNotIn("publishedBody", listed)
            return detail
        self.assertNotIn("publishedBody", check("current"))
        path.write_text(local.replace(before, after))
        changed = check("changed")
        self.assertEqual((changed["body"], changed["publishedBody"]), (after, before))
        original.rename(original.with_suffix(".old"))
        self.assertNotIn("publishedPath", check("unknown"))
        path.write_text(local.replace("Sources/Originals/Согласованный выпуск.md", "../Согласованный выпуск.md"))
        self.assertNotIn("publishedBody", check("unknown"))

    def test_publication_cannot_use_another_issues_source_as_its_original(self):
        article = "Подтверждённый текст выпуска."
        prior_path = "Exports/Недельная сводка.md"
        prefix = sha256(prior_path.encode()).hexdigest()
        relative = f"Sources/Originals/Import/{prefix[:2]}/{prefix[:12]} · Недельная сводка.md"
        original = self.root / relative
        original.parent.mkdir(parents=True)
        original.write_text("---\npublication_status: posted\n---\n" + article)
        issue = self.issue(body=article, sources=[{"path": relative, "line": 2, "quote": "publication_status: posted"}])
        path = self.root / issue["path"]
        local = path.read_text().replace('editorial_status: "final"', 'publication_status: posted\nsource_path: "' + prior_path + '"')
        path.write_text(local)
        self.assertEqual(reports.get_issue(self.root, issue["id"])["publicationState"], "current")
        path.write_text(local.replace(prior_path, "Exports/Другой выпуск.md"))
        self.assertEqual(reports.list_issues(self.root, status="posted")["items"][0]["publicationState"], "unknown")

    def test_archived_text_and_markdown_are_bound_to_the_hash_of_the_whole_original(self):
        for ext in ("txt", "md"):
            with self.subTest(ext=ext):
                raw = ("---\nid: original-card\n---\nИтог подтверждён.\nПротокол " + ext + "\n").encode()
                digest = sha256(raw).hexdigest()
                relative = f"Sources/Originals/{digest}.{ext}"
                path = self.root / relative
                path.write_bytes(raw)
                source = {"path": relative, "line": 4, "claim": "Итог"}
                if ext == "md":
                    source["id"] = "original-card"
                issue = self.issue(sources=[source], request_id=ext)
                proof = reports.read_issue_source(self.root, issue["id"], 0)
                self.assertEqual((proof["available"], proof["id"], proof["quote"], proof["claim"]),
                                 (True, digest, "Итог подтверждён.", "Итог"))
                if ext == "md":
                    # Old reports used the ID in the original Markdown frontmatter.
                    issue_path = self.root / issue["path"]
                    issue_path.write_text(issue_path.read_text().replace('"id":"' + digest + '"', '"id":"original-card"'))
                    self.assertTrue(reports.read_issue_source(self.root, issue["id"], 0)["available"])
                # Even an unchanged cited line cannot authenticate a changed original.
                path.write_bytes(raw + b"extra\n")
                proof = reports.read_issue_source(self.root, issue["id"], 0)
                self.assertEqual((proof["available"], proof["lines"], proof["quote"]), (False, [], "Итог подтверждён."))
                with self.assertRaises(storage.ConflictError):
                    self.issue(sources=[source], request_id="changed-" + ext)
                path.write_bytes(raw)
                self.assertTrue(reports.read_issue_source(self.root, issue["id"], 0)["available"])

    def test_report_source_follows_card_across_record_folders_and_rejects_ambiguous_move(self):
        note = storage.create(self.root, "note", "Основание", "Получено три образца.")
        source = {"path": note.relative_to(self.root).as_posix(), "line": storage.read_record(note)["body_start"]}
        issue = self.issue(sources=[source])
        moved = note.rename(self.root / "Projects/Протокол.md")
        moved.write_text(moved.read_text().replace("Получено", "\nПолучено"))
        proof = reports.read_issue_source(self.root, issue["id"], 0)
        self.assertTrue(proof["available"])
        self.assertEqual((proof["path"], proof["line"]), ("Projects/Протокол.md", source["line"] + 1))
        (self.root / "Directions/Копия.md").write_bytes(moved.read_bytes())
        self.assertFalse(reports.read_issue_source(self.root, issue["id"], 0)["available"])

    def test_project_field_citations_follow_the_field_and_never_old_values_in_prose(self):
        project = storage.create(self.root, "project", "Переезд", status="Готов",
                                 due="2026-11-30", next_step="Подписать", body="Журнал\n")
        project.write_text(project.read_text().replace("status:", 'owner: "Ирина"\nstatus:'))
        record = storage.read_record(project, include_raw=True)
        fields = [{"path": s["path"], "line": s["start"], "quote": s["lines"][0]["text"], "ref": s["ref"]}
                  for _, s in state_sources(self.root, project, record)]
        issue = self.issue(sources=fields)
        self.assertEqual([s["ref"] for s in issue["sources"]], [s["ref"] for s in fields])
        owner_source = dict(state_sources(self.root, project, record))["owner"]
        self.assertEqual(record["owner"], "Ирина")
        self.assertIn(owner_source["ref"], [s["ref"] for s in issue["sources"] if s["scope"] == "field"])
        old = self.issue(sources=fields, request_id="legacy")
        old_path = self.root / old["path"]
        old_lines = old_path.read_text().splitlines()
        for n, text in enumerate(old_lines):
            if text.startswith(reports._SOURCE):
                stored = json.loads(text[len(reports._SOURCE):-4])
                stored.pop("scope")
                stored["ref"] = line_ref(stored["quote"])
                old_lines[n] = reports._SOURCE + storage.comment_json(stored) + " -->"
        old_path.write_text("\n".join(old_lines) + "\n")
        project = project.rename(project.with_name("Переезд базы.md"))
        raw = project.read_text().replace("---\n", "---\n\n", 1)
        project.write_text(raw)
        for edition in (issue, old):
            shown = reports.get_issue(self.root, edition["id"])["sources"]
            self.assertTrue(all(s["available"] for s in shown))
            self.assertEqual([s["line"] for s in shown], [s["line"] + 1 for s in fields])
        archive = "\n".join(s["quote"] for s in fields)
        for s in fields:
            raw = raw.replace(s["quote"], s["quote"].partition(":")[0] + ': "Изменено"')
        project.write_text(raw + archive + "\n")
        for edition in (issue, old):
            for n, source in enumerate(fields):
                shown = reports.read_issue_source(self.root, edition["id"], n)
                self.assertEqual((shown["available"], shown["quote"], shown["lines"]), (False, source["quote"], []))
        # A separately cited history line still works, even with field-like Markdown.
        historical = {"path": project.relative_to(self.root).as_posix(), "line": len(raw.splitlines()) + 1}
        prose = self.issue(sources=[historical], request_id="history-line")
        project.write_text(raw + "\n" + archive + "\n")
        shown = reports.read_issue_source(self.root, prose["id"], 0)
        self.assertEqual((shown["available"], shown["line"]), (True, historical["line"] + 1))

        # Legacy evidence did not distinguish a field from matching Markdown prose.
        # A renamed or damaged type must not let that old citation bind to archived state.
        for changed_type in ('type: "note"', 'type: "unknown"'):
            project.write_text((raw + "\n" + archive + "\n").replace('type: "project"', changed_type))
            for edition in (issue, old):
                for n in range(len(fields)):
                    self.assertFalse(reports.read_issue_source(self.root, edition["id"], n)["available"])
            self.assertTrue(reports.read_issue_source(self.root, prose["id"], 0)["available"])

    def test_fenced_report_markers_are_authored_text_and_only_actual_appendix_is_parsed(self):
        proof = {"path": "Home.md", "line": 1}
        sample = "\n".join((reports._FOOTER, "", "Шаблон выпуска — [Демо](v1.md)",
                            reports._SOURCE + "пример -->", reports._END))
        for fence in ("````md", "~~~md"):
            for close in ("", "\n" + fence.rstrip("md")):
                body = "Формат записи\n\n" + fence + "\n" + sample + close
                with self.subTest(fence=fence, closed=bool(close)):
                    saved = self.issue(body=body, sources=[proof], request_id=None)
                    shown = reports.get_issue(self.root, saved["id"])
                    self.assertEqual(shown["body"], body)
                    self.assertEqual([s["path"] for s in shown["sources"]], ["Home.md"])
                    self.assertEqual(check_vault(self.root)["status"], "ok")
        with self.assertRaisesRegex(ValueError, "служебная разметка"):
            self.issue(body="Раздел вне примера\n" + reports._END, request_id=None)

    def test_lost_draft_response_supports_one_conditional_correction(self):
        self.assertEqual(reports.issue_request(self.root, "alder"), {"found": False})
        first = self.issue(draft=True, draft_attempt="original")
        receipt = reports.issue_request(self.root, "alder")
        self.assertEqual((receipt["id"], receipt["revision"], receipt["attempt"], receipt["canRevise"]),
                         (first["id"], first["revision"], "original", True))
        correction = dict(draft=True, draft_attempt="corrected", retry_revision=receipt["revision"],
                          title="Исправленный заголовок", body="Добавлен подтверждённый результат.", as_of="2026-11-29")
        with ThreadPoolExecutor(2) as pool:
            writes = list(pool.map(lambda _: self.issue(**correction), range(2)))
        self.assertEqual([r["id"] for r in writes], [first["id"], first["id"]])
        self.assertEqual(sorted(r["replayed"] for r in writes), [False, True])
        current = reports.get_issue(self.root, first["id"])
        self.assertEqual((current["body"], current["title"], current["createdAt"], current["asOf"], current["path"]),
                         (correction["body"], correction["title"], first["createdAt"], "2026-11-29", first["path"]))
        with self.assertRaises(storage.ConflictError):
            self.issue(**{**correction, "body":"Другая вкладка."})
        path = self.root / current["path"]
        altered = path.read_bytes().replace(b"schema_version:", "# Ручная пометка владельца\nschema_version:".encode(), 1)
        path.write_bytes(altered)
        external = reports.issue_request(self.root, "alder")
        self.assertFalse(external["canRevise"])
        with self.assertRaises(storage.ConflictError):
            self.issue(**{**correction, "retry_revision":external["revision"], "body":"Попытка перезаписи."})
        self.assertEqual(path.read_bytes(), altered)

    def test_replay_after_manual_issue_edit_title_collision_and_source_loss(self):
        (self.archive / "Ольховая проба.md").write_text("Свободная заметка\n")
        proof = self.root / "Home.md"
        sources = [{"path": "Home.md", "line": 1}]
        def publish(_):
            return self.issue(sources=sources)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(publish, (1, 2)))
        self.assertEqual(sorted(r["replayed"] for r in results), [False, True])
        self.assertEqual(results[0]["id"], results[1]["id"])
        path = self.root / results[0]["path"]
        self.assertNotEqual(path.name, "Ольховая проба.md")
        path = path.rename(self.archive / "Обсудить.md")
        with path.open("a") as stream:
            stream.write("\nПроверено владельцем.\n")
        proof.unlink()
        with self.unchanged():
            issue = self.issue(sources=sources)
            self.assertIn("Проверено владельцем.", issue["body"])
            self.assertTrue(issue["replayed"])
            self.assertEqual(issue["path"], "Reports/Обсудить.md")
            with self.assertRaises(storage.ConflictError):
                self.issue(body="Другая проба.", sources=sources)

    def test_calendar_anchor_on_the_last_day_and_leap_date(self):
        cases = (("monthly", "2024-01-31", "2024-02-28", "2024-02-29", "2024-03-30"),
                 ("quarterly", "2024-01-31", "2024-04-29", "2024-04-30", "2024-07-30"),
                 ("yearly", "2024-02-29", "2025-02-27", "2025-02-28", "2026-02-27"),
                 ("biweekly", "2026-11-02", "2026-11-15", "2026-11-16", "2026-11-29"),
                 ("daily", "2026-11-02", "2026-11-02", "2026-11-03", "2026-11-03"))
        for cadence, start, end, later, next_end in cases:
            with self.subTest(cadence=cadence):
                card = self.series(cadence=cadence, start=start, request_id=cadence)
                self.assertEqual((card["nextStart"], card["nextEnd"]), (start, end))
                self.period(card, start, end)
                again = reports.get_series(self.root, card["id"])
                self.assertEqual((again["nextStart"], again["nextEnd"]), (later, next_end))

    def test_evidence_cutoff_is_independent_from_period_and_creation_time(self):
        series = self.series(start="2026-11-16")
        issue = self.period(series, "2026-11-16", "2026-11-22", as_of="2026-11-23")
        self.assertEqual((issue["start"], issue["end"], issue["asOf"]), ("2026-11-16", "2026-11-22", "2026-11-23"))
        self.assertTrue(self.period(series, "2026-11-16", "2026-11-22", as_of="2026-11-23")["replayed"])
        with self.assertRaises(storage.ConflictError):
            self.period(series, "2026-11-16", "2026-11-22", as_of="2026-11-24")
        older = self.issue(start="2026-11-16", end="2026-11-22", as_of="2026-11-15")
        undated = self.issue(request_id="undated")
        self.assertIsNone(undated["asOf"])
        self.assertNotIn("as_of:", (self.root / undated["path"]).read_text())
        # The fingerprint must still match issues written before as_of was available.
        original_hash = reports._hash([self.payload["title"], self.payload["body"], "free-report", 1, [], None, None, None])
        self.assertIn(original_hash, (self.root / undated["path"]).read_text())
        self.assertTrue(self.issue(request_id="undated")["replayed"])
        with self.assertRaises(ValueError):
            self.issue(as_of="2026-02-29")
        cutoffs = {r["id"]: r["asOf"] for r in reports.list_issues(self.root)["items"]}
        self.assertEqual(cutoffs, {issue["id"]: "2026-11-23", older["id"]: "2026-11-15", undated["id"]: None})

    def test_catchup_keeps_first_gap_and_due_filter_precedes_paging(self):
        self.series(title="А. Позже", start="2027-01-01", request_id="late")
        card = self.series(title="Б. Раньше")
        self.period(card, "2026-11-09", "2026-11-15")
        self.assertEqual(reports.get_series(self.root, card["id"])["nextStart"], "2026-11-02")
        due = reports.list_series(self.root, due_on="2026-11-08", limit=1)
        self.assertEqual([item["id"] for item in due["items"]], [card["id"]])
        self.period(card, "2026-11-02", "2026-11-08")
        self.assertEqual(reports.get_series(self.root, card["id"])["nextStart"], "2026-11-16")
        self.assertEqual(reports.list_series(self.root, due_on="2026-11-15")["total"], 0)
        self.assertEqual(reports.list_issues(self.root, series_id=card["id"])["total"], 2)
        with self.unchanged():
            with self.assertRaises(storage.ConflictError):
                self.period(card, "2026-11-02", "2026-11-08", body="Другой итог.")
            with self.assertRaises(ValueError):
                self.period(card, "2026-11-17", "2026-11-23")
            with self.assertRaises(ValueError):
                self.period(card, "2026-11-16", "2026-11-16")
            with self.assertRaises(ValueError):
                self.issue(series_id=card["id"], start="2026-11-16", end="2026-11-22")
            with self.assertRaises(storage.ConflictError):
                self.series(title="Другое название")

    def test_sources_and_templates_checked_before_writing(self):
        (self.root / "Notes" / "link.md").symlink_to(self.root.parent / "outside.md")
        with self.unchanged():
            for path in ("../outside.md", str(self.root / "Home.md"), "Notes/../Home.md", ".obsidian/demo.md",
                         "C:/demo.md", "Notes/link.md"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    self.issue(sources=[{"path": path, "line": 1}])
            for source in ({"path": "Home.md", "line": 0}, {"path": "Home.md", "line": 1, "quote": "Вымысел"}):
                with self.assertRaises(ValueError):
                    self.issue(sources=[source])
            for body in ("## Итог\n\n### Детали", reports.get_template(self.root, "free-report")["body"]):
                with self.assertRaises(ValueError):
                    self.issue(body=body)
            with self.assertRaises(FileNotFoundError):
                self.issue(template_version=20)
            with self.assertRaises(ValueError):
                self.issue(start="2026-13-01", end="2027-01-01")
            with self.assertRaises(ValueError):
                reports.get_template(self.root, "../../elsewhere")

    def test_legacy_weekly_issue_keeps_its_own_text_and_closure_metadata(self):
        planning = Planning(self.root)
        plan = planning.create_plan("Контрольная неделя")
        cycles = Cycles(self.root)
        cycles.close(plan["id"], cycles.preview(plan["id"])["revision"])
        legacy = weekly_review(self.root, plan["id"], save=True)
        self.issue()
        with self.unchanged():
            items = reports.list_issues(self.root)["items"]
            self.assertEqual({r["kind"] for r in items}, {"report_issue", "weekly_review"})
            issue = reports.get_issue(self.root, legacy["id"])
            self.assertEqual(issue["closedAt"], legacy["closedAt"])
            self.assertEqual(issue["path"], legacy["path"])
            self.assertIn("События с", issue["body"])
            self.assertIsNone(issue["templateVersion"])

    def test_earlier_weekly_links_find_their_sealed_row_without_modifying_the_issue(self):
        planning = Planning(self.root)
        plan = planning.create_plan("Снимок недели")
        tasks = [planning.create_task(title) for title in ("Сверить дом", "Сверить пробу")]
        for task in tasks:
            planning.add_task(plan["id"], task["id"])
        cycles = Cycles(self.root)
        cycles.close(plan["id"], cycles.preview(plan["id"])["revision"])
        issued = weekly_review(self.root, plan["id"], save=True)
        path = self.root / issued["path"]
        body = path.read_text()
        old = re.sub(r"\[Снимок · строка (\d+)\]\(obsidian:[^)]+\) · \[Файл плана · Итог цикла\]",
                     r"[Снимок недели · строка \1]", body)
        self.assertNotEqual(old, body)
        path.write_text(old)
        plan_file = self.root / plan["path"]
        plan_file.write_text(plan_file.read_text().replace("## Итог цикла", "\n## Итог цикла"))
        with self.unchanged():
            found = reports.get_issue(self.root, issued["id"])["legacySnapshotLinks"][plan["path"]]
            self.assertEqual({link["task"] for link in found.values()}, {task["id"] for task in tasks})
            self.assertEqual({link["plan"] for link in found.values()}, {plan["id"]})

    def test_title_search_pages_both_report_kinds_and_intersects_series(self):
        planning = Planning(self.root)
        plan = planning.create_plan("Неделя переезда")
        cycles = Cycles(self.root)
        cycles.close(plan["id"], cycles.preview(plan["id"])["revision"])
        (self.root / "Settings/Formats/Weekly.md").write_text("---\ntitle: Обзор переезда\n---\n")
        weekly = weekly_review(self.root, plan["id"], save=True)
        series = self.series()
        issue = self.period(series, "2026-11-02", "2026-11-08", title="План переезда семьи")
        self.issue(title="Осмотр квартиры")
        args = {"match": " ПЕРЕЕЗД ", "limit": 1}
        first = reports.list_issues(self.root, **args)
        second = reports.list_issues(self.root, offset=first["nextOffset"], **args)
        self.assertEqual((first["total"], second["total"], second["nextOffset"]), (2, 2, None))
        self.assertEqual({first["items"][0]["id"], second["items"][0]["id"]}, {weekly["id"], issue["id"]})
        scoped = reports.list_issues(self.root, match="переезд", series_id=series["id"])
        self.assertEqual([row["id"] for row in scoped["items"]], [issue["id"]])
        self.assertEqual(reports.list_issues(self.root, match="Парфюмерия")["total"], 0)
