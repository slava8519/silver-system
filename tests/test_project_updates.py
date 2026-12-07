from pathlib import Path
import json
import tempfile
import unittest

from second_brain.core import evidence, state_store, storage
from second_brain.projects import project_updates as updates
from second_brain.__main__ import command_line, run
from second_brain.reports import api as reports
from second_brain.search.api import WorkspaceQuery


class ProjectUpdatesTests(unittest.TestCase):
    def setUp(self):
        vault = tempfile.TemporaryDirectory()
        self.addCleanup(vault.cleanup)
        self.root = storage.initialize(Path(vault.name))
        self.path = storage.create(self.root, "project", "Переезд", "Решение владельца.")
        self.record = storage.read_record(self.path)
        self.id = self.record["id"]
        self.quote = "2026-11-26 Закончена проверка."
        self.note = storage.create(self.root, "note", "Протокол", "Начало.\n" + self.quote)
        self.source = {"path": self.note.relative_to(self.root).as_posix(), "quote": self.quote}
        self.source["line"] = self.note.read_text().splitlines().index(self.quote) + 1

    def save(self, field, text, **kwargs):
        current = state_store.apply_revision(self.root, storage.read_record(self.path))
        fields = {"sources": [self.source], "revision": current["revision"]}
        return updates.write_update(self.root, self.id, field=field, text=text, **{**fields, **kwargs})

    def test_project_sources_keep_their_heading_when_the_same_quote_occurs_twice(self):
        initial = self.note.read_text().replace(self.quote, "## Чтение\n" + self.quote + "\n## Чтение\n" + self.quote)
        self.note.write_text(initial)
        first = initial.splitlines().index(self.quote) + 1
        source = {**self.source, "line": first}
        record = self.save("brief", "Первая площадка готова.", sources=[source])
        stored = record["brief"]["sources"][0]
        legacy = {key: stored[key] for key in ("id", "path", "line", "quote", "ref")}
        self.assertIn("section=", stored["href"])
        self.note.write_text(initial.replace(self.quote, "Ожидаем подтверждения.", 1))
        for item in (legacy, stored):
            with self.assertRaises(storage.ConflictError):
                evidence.resolve_source(self.root, item)
        self.note.write_text(initial.replace(self.quote, "\n\n" + self.quote, 1))
        for item in (legacy, stored):
            self.assertEqual(evidence.resolve_source(self.root, item)["line"], first + 2)
        # The owner can explicitly choose the other heading even with unchanged prose.
        self.note.write_text(initial)
        replaced = self.save("brief", "Первая площадка готова.", sources=[{**source, "line": first + 2}])
        self.assertNotEqual(record["revision"], replaced["revision"])
        self.assertNotEqual(stored["section"], replaced["brief"]["sources"][0]["section"])

    def test_section_rename_requires_a_unique_quote_before_and_after(self):
        duplicated = "## Один\n" + self.quote + "\n## Два\n" + self.quote
        original = self.note.read_text()
        self.note.write_text(original.replace(self.quote, duplicated))
        source = {**self.source, "line": self.source["line"] + 1}
        ref, _ = evidence.verify_source_line(self.root, source, bind_section=True)
        # The first (revoked) quote disappears; the other section is also renamed.
        self.note.write_text(original.replace(self.quote, "## Один\nОтозвано.\n## Новый\n" + self.quote))
        with self.assertRaises(storage.ConflictError):
            evidence.resolve_source(self.root, ref)
        unique = original.replace(self.quote, "## Один\n" + self.quote + "\n## Два\nОжидаем проверку.")
        self.note.write_text(unique)
        ref, _ = evidence.verify_source_line(self.root, source, bind_section=True)
        self.note.write_text(unique.replace("## Один", "## Новый\n").replace("Ожидаем проверку.", self.quote))
        with self.assertRaises(storage.ConflictError):
            evidence.resolve_source(self.root, ref)

    def test_only_heading_rename_keeps_answer_event_report_and_saved_source(self):
        raw = self.note.read_text().replace("Начало.", "Протокол\n--------\nОсмотр пройден.")
        self.note.write_text(raw)
        line = raw.splitlines().index(self.quote) + 1
        source = {**self.source, "line": line}
        claim = "Решили принять результаты осмотра."
        self.save("event", claim, sources=[source])
        page = self.save("brief", claim, sources=[source])
        saved = page["brief"]["sources"][0]
        issue = reports.save_issue(self.root, title="Итог осмотра", body=claim,
                                   template_id="free-report", template_version=1, draft=True,
                                   sources=[{"path": page["path"], "line": page["brief"]["line"], "quote": claim}])
        reader = WorkspaceQuery(self.root)
        renamed = self.note.rename(self.note.with_name("Проверка.md"))
        corrected = raw.replace("Протокол\n--------", "Новый протокол\n--------\n")
        renamed.write_text(corrected)
        page = updates.read_updates(self.root, self.id)
        for entry in (page["brief"], page["events"][0]):
            new = entry["sources"][0]
            self.assertEqual((new["available"], new["path"], new["line"]), (True, "Notes/Проверка.md", line + 1))
        self.assertEqual(reader.open_citation(saved)[1]["start"], line + 1)
        from second_brain.search import api as search
        self.assertEqual(search.search(self.root, "Переезд")[0]["text"], claim)
        self.assertTrue(reports.read_issue_source(self.root, issue["id"], 0)["available"])
        before = self.path.read_bytes()
        self.save("brief", claim, sources=[{"path": new["path"], "line": new["line"], "quote": self.quote}])
        self.assertEqual(self.path.read_bytes(), before)
        for changed in (corrected.replace("Осмотр пройден.", "Другая площадка."),
                        corrected + "\n" + self.quote,
                        corrected.replace(self.quote, "## Резервная площадка\n" + self.quote),
                        corrected.replace(self.quote, "<!-- " + self.quote + " -->")):
            renamed.write_text(changed)
            with self.assertRaises(storage.ConflictError):
                reader.open_citation(saved)
            self.assertFalse(updates.read_updates(self.root, self.id)["brief"]["sources"][0]["available"])
            self.assertFalse(reports.read_issue_source(self.root, issue["id"], 0)["available"])

    def test_older_heading_hash_requires_explicit_rebinding_and_preserves_history(self):
        self.note.write_text(self.note.read_text().replace("Начало.", "## Осмотр"))
        claim = "Осмотр принят."
        confirmation = "Второй участник согласовал результат."
        other = storage.create(self.root, "note", "Вторая проверка", confirmation)
        other_ref = {"path": other.relative_to(self.root).as_posix(), "line": storage.read_record(other)["body_start"],
                     "quote": confirmation}
        page = self.save("brief", claim, sources=[self.source, other_ref])
        saved = page["brief"]["sources"][0]
        previous = saved["section"].split(".")[0]
        self.assertNotEqual(previous, saved["section"])
        s_path = state_store.state_path(self.root, "project", self.id)
        s_path.write_text(s_path.read_text().replace(saved["section"], previous))
        self.note.write_text(self.note.read_text().replace("## Осмотр", "## Решение"))
        current = updates.read_updates(self.root, self.id)
        old = current["brief"]["sources"][0]
        self.assertFalse(old["available"])
        self.assertEqual(old["reviewRecordId"], saved["id"])
        parser = command_line()
        args = ["--vault", str(self.root), "project-update", self.id, "--field", "brief", "--revision", current["revision"],
                "--text", claim, "--source", old["path"], "--line", str(old["line"]), "--quote", old["quote"],
                "--source", other_ref["path"], "--line", str(other_ref["line"])]
        before = self.path.read_bytes()
        for missing_or_stale in ([], ["--quote", "Несогласованное изменение."]):
            with self.assertRaises(ValueError):
                run(parser.parse_args(args + missing_or_stale))
            self.assertEqual(self.path.read_bytes(), before)
        new_brief = run(parser.parse_args(args + ["--quote", confirmation]))["brief"]
        renewed, retained = new_brief["sources"]
        self.assertEqual(new_brief["author"], current["brief"]["author"])
        self.assertEqual(retained, current["brief"]["sources"][1])
        self.assertTrue(renewed["available"])
        self.assertEqual(renewed["quote"], self.quote)
        changes = updates.brief_history(self.root, storage.read_record(self.path))
        self.assertNotIn(updates.HISTORY_MARKER, self.path.read_text())
        self.assertEqual(changes[-1]["before"]["sources"][0]["section"], previous)
        self.assertEqual(changes[-1]["before"]["sources"][1]["id"], retained["id"])
        self.assertEqual(changes[-1]["before"]["author"], current["brief"]["author"])
        with self.assertRaises(storage.ConflictError):
            WorkspaceQuery(self.root).open_citation({**saved, "section": previous})

    def test_summary_event_original_dates_and_history(self):
        self.assertIsNone(updates.read_updates(self.root, self.id)["brief"])
        self.save("brief", "Проверка готова.")
        detail = self.save("event", "Закончена проверка.", date="2026-11-26")
        same = self.save("event", "Закончена проверка.", date="2026-11-26")
        self.assertEqual(same, detail)
        self.assertEqual(same["events"][0]["date"], "2026-11-26")
        self.assertEqual(self.path.read_text().splitlines()[detail["brief"]["line"]-1], "Проверка готова.")
        self.save("brief", "Готово к сдаче.")
        rows, hidden = updates.projection(storage.read_record(self.path), root=self.root)
        self.assertEqual({r["text"] for r in rows}, {"Готово к сдаче.", "Закончена проверка."})
        lines = self.path.read_text().splitlines()
        self.assertNotIn(updates.HISTORY_TITLE, lines)
        history_rows = updates.brief_history(self.root, storage.read_record(self.path))
        self.assertTrue(any((item.get("before") or {}).get("text") == "Проверка готова." for item in history_rows))
        self.assertIn("Решение владельца.", lines)
        with self.assertRaises(ValueError):
            self.save("event", "Неверная дата", date="2026-11-25")
        with self.assertRaises(ValueError):
            self.save("brief", "Нет ссылки", sources=[])

    def test_reviewed_inbox_pair_preserves_owner_and_blocks_stale_updates(self):
        def apply_inbox(quote, date, summary):
            source = dict(self.source, quote=quote)
            record = storage.read_record(self.path)
            body, state, brief_change, entries_state = updates.prepare_inbox_update(
                self.root, self.path, record, source=source, date=date, text=quote, summary=summary
            )
            state_updates = {}
            if entries_state is not None:
                state_updates["entries"] = entries_state
            if brief_change is not None:
                state_updates["briefHistory"] = updates.next_brief_history(self.root, record, brief_change)
            if state_updates:
                state_store.write_domains(self.root, "project", self.id, state_updates)
            storage.edit(self.root, self.id, record["revision"], {"body": body})
            return state

        self.assertEqual(apply_inbox(self.quote, "2026-11-26", "Первая версия."), "updated")
        self.assertEqual(apply_inbox("Закончена проверка.", None, "Более старый контекст."), "older_event")
        self.assertEqual(updates.read_updates(self.root, self.id)["brief"]["text"], "Первая версия.")
        self.path.write_text(self.path.read_text().replace("\nПервая версия.\n", "\nРешение участников.\n"))
        revised = updates.read_updates(self.root, self.id)["brief"]
        self.assertTrue(revised["manual"])
        self.assertEqual(revised["sources"], [])
        self.assertEqual(apply_inbox(self.quote, "2026-11-26", "Новое предложение."), "manual_preserved")
        with self.assertRaises(storage.ConflictError):
            self.save("brief", "Новое предложение.")
        page = updates.read_updates(self.root, self.id, limit=1)
        self.assertEqual((page["total"], page["truncated"], page["brief"]["text"]), (2, True, "Решение участников."))
        self.assertIsNone(updates.read_updates(self.root, self.id, limit=1, offset=1)["events"][0]["date"])
        self.save("brief", "Исправил владелец.", actor="manual", sources=[])
        with self.assertRaises(storage.ConflictError):
            self.save("brief", "Устаревшая версия", actor="manual", sources=[], revision=self.record["revision"])

    def test_original_selected_quote_and_source_rename(self):
        from hashlib import sha256
        data = "Личная информация\n2026-11-26 Подписан акт. Ещё один частный комментарий.\n".encode()
        identifier = sha256(data).hexdigest()
        original = self.root / "Sources" / "Originals" / (identifier + ".txt")
        original.write_bytes(data)
        selected = {"path": original.relative_to(self.root).as_posix(), "line": 2, "quote": "Подписан акт."}
        result = self.save("event", "Акт подписан.", sources=[selected])
        ref = result["events"][0]["sources"][0]
        self.assertEqual(ref["href"], "/original/" + identifier + "?start=2")
        self.assertNotIn("частный", str(result))
        original.write_bytes(b"other contents")
        self.assertFalse(updates.read_updates(self.root, self.id)["events"][0]["sources"][0]["available"])
        with self.assertRaises(ValueError):
            self.save("brief", "Акт подписан.", sources=[selected])
        with self.assertRaises(ValueError):
            self.save("brief", "Нельзя.", sources=[{**selected, "path": "Sources/Originals/../../README.md"}])
        self.save("brief", "Проверка готова.")
        new = self.note.rename(self.note.with_name("Перенесённый протокол.md"))
        new.write_text(new.read_text().replace("\nНачало.", "\nНовая строка.\nНачало."))
        ref = updates.read_updates(self.root, self.id)["brief"]["sources"][0]
        self.assertEqual((ref["path"], ref["line"]), (new.relative_to(self.root).as_posix(), self.source["line"] + 1))

    def test_handwritten_summary_and_cli(self):
        self.path.write_text(self.path.read_text() + "\n## Коротко\n\nВладелец проверил.\n")
        with self.assertRaises(storage.ConflictError):
            self.save("brief", "Перепишем.")
        parser = command_line()
        prefix = ["--vault", str(self.root)]
        read = run(parser.parse_args(prefix + ["project-updates", self.id]))
        self.assertTrue(read["brief"]["manual"])
        args = ["project-update", self.id, "--revision", read["revision"], "--field", "event",
                "--text", self.quote, "--date", "2026-11-26", "--source", self.source["path"],
                "--line", str(self.source["line"]), "--quote", self.quote]
        result = run(parser.parse_args(prefix + args))
        self.assertEqual(result["events"][0]["sources"][0]["quote"], self.quote)
        self.assertTrue(result["brief"]["manual"])

    def test_example_fences_and_ambiguous_old_headings_remain_free_text(self):
        old = "Введение\n```markdown\n## Коротко\nПример.\n```\n\n## Коротко\nОдин.\n## Коротко\nДва.\n"
        self.path.write_text(self.path.read_text().replace("Решение владельца.", old))
        record = storage.read_record(self.path)
        self.assertEqual(updates.projection(record), ([], set()))
        self.assertIsNone(updates.read_updates(self.root, self.id)["brief"])
        with self.assertRaises(storage.ConflictError):
            self.save("brief", "Неоднозначная правка", actor="manual", sources=[])
        new_body, status = updates.inbox_update(self.root, self.path, record, source=self.source,
                                                text="Подтверждённое событие.", summary="Сводка.")
        self.assertEqual(status, "manual_preserved")
        self.assertIn(old, new_body)
        self.assertIn("Подтверждённое событие.", new_body)

    def test_unclosed_fenced_example_remains_at_the_end_when_writing_history(self):
        tail = "   ~~~~md\n## Коротко\nТекст примера\n~~~\n<!-- brain-project-brief-change: пример -->"
        self.path.write_text(self.path.read_text() + "\n" + tail)
        detail = self.save("brief", "Итог по источнику.")
        self.assertEqual(detail["brief"]["text"], "Итог по источнику.")
        self.assertTrue(self.path.read_text().endswith(tail))
        self.assertNotIn("## История сводки проекта", self.path.read_text().split(tail)[0])
        self.assertEqual(updates.brief_history(self.root, storage.read_record(self.path))[-1]["after"], "Итог по источнику.")

    def test_explicit_acceptance_and_no_self_reference(self):
        manual = self.save("brief", "Вариант владельца.", actor="manual", sources=[])
        self.assertTrue(manual["brief"]["manual"])
        with self.assertRaises(storage.ConflictError):
            self.save("brief", "Иной вариант", accepted_manual_revision=self.record["revision"])
        accepted = self.save("brief", "Принято владельцем.", accepted_manual_revision=manual["revision"])
        self.assertTrue(accepted["brief"]["acceptedByOwner"])
        self.assertTrue(accepted["brief"]["manual"])
        with self.assertRaises(ValueError):
            self.save("brief", "Самоцитата", accepted_manual_revision=accepted["revision"],
                      sources=[{"path": accepted["path"], "line": accepted["brief"]["line"],
                                "quote": "Принято владельцем."}])
        self.assertEqual(accepted, updates.read_updates(self.root, self.id))
        brief_state = state_store.read_state(self.root, "project", self.id)["briefHistory"]
        self.assertEqual(brief_state[-1]["acceptedManualRevision"], manual["revision"])

    def test_stale_identical_event_retry_and_short_cli(self):
        event = self.save("event", self.quote, date="2026-11-26")
        self.assertEqual(event, self.save("event", self.quote, date="2026-11-26", revision=self.record["revision"]))
        self.path.write_text(self.path.read_text() + "\n## Коротко\n" + "а" * 20000 + "\n")
        result = run(command_line().parse_args(["--vault", str(self.root), "project-updates", self.id]))
        self.assertEqual(len(result["brief"]["text"]), 600)
        self.assertIn("text", result["brief"]["truncatedFields"])

    def test_one_damaged_block_is_excluded_from_search_and_never_overwritten(self):
        from second_brain.search import api as search
        self.save("event", "Опубликованный фрагмент.")
        self.save("brief", "Тайная фраза, оказавшаяся в повреждённом блоке.")
        lines = self.path.read_text().splitlines(keepends=True)
        heading = next(n for n, line in enumerate(lines) if line.strip() == "## Коротко")
        text_idx = next(n for n in range(heading + 1, len(lines)) if lines[n].strip())
        # Simulate a legacy card with a damaged compact entry marker.
        lines.insert(text_idx, updates.COMPACT_ENTRY_MARKER + "broken_id -->\n")
        self.path.write_text("".join(lines))
        read = updates.read_updates(self.root, self.id)
        self.assertIsNone(read["brief"])
        self.assertTrue(read["warnings"])
        self.assertEqual(read["events"][0]["text"], "Опубликованный фрагмент.")
        self.assertTrue(search.search(self.root, "Опубликованный", history=True))
        self.assertEqual(search.search(self.root, "Тайная"), [])
        self.assertEqual(search.search(self.root, "Тайная", history=True), [])
        with self.assertRaises(storage.ConflictError):
            self.save("brief", "Перезапись", actor="manual", sources=[])
