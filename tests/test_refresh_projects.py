import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import state_store, storage
from second_brain.vault import api as history_archive
from second_brain.inbox.api import Batch
from second_brain.projects import api as project_updates
from second_brain.projects.api import refresh_projects
from second_brain.vault.api import Workspace

if __package__:
    from .state_test_helpers import delete_state
else:
    from state_test_helpers import delete_state


class RefreshProjectsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = storage.initialize(Path(temporary.name))
        self.area = storage.read_record(storage.create(self.root, "direction", "Печать"))["id"]
        self.batch = Batch(self.root)

    def card(self, title, body="", **fields):
        path = storage.create(self.root, "project", title, body, direction=self.area, **fields)
        return storage.read_record(path)["id"], path

    def run_refresh(self):
        with storage.write_lock(self.root):
            return refresh_projects(self.root)

    def test_refresh_follows_project_and_evidence_note_into_other_card_folders(self):
        key, original = self.card("Перенесённый проект", "Решили провести замер.")
        moved = original.rename(self.root / "Notes" / original.name)
        note = storage.create(self.root, "note", "Протокол", "Решили обсудить [[Notes/Перенесённый проект]] на встрече.")
        note.rename(self.root / "Directions" / note.name)
        first = self.run_refresh()
        self.assertEqual((first["examined"], first["eventsAdded"], first["issues"]), (1, 2, []))
        saved = project_updates.read_updates(self.root, key)
        self.assertEqual({e["sources"][0]["path"] for e in saved["events"]},
                         {"Directions/Протокол.md", moved.relative_to(self.root).as_posix()})
        self.assertTrue(all(e["sources"][0]["available"] for e in saved["events"]))
        self.assertEqual(self.run_refresh()["eventsAdded"], 0)

    def test_a_fresh_decision_after_rotation_cites_the_current_project(self):
        decision = "Решили печатать карты на матовой бумаге."
        key, path = self.card("Тираж", f"## История статусов\n### 2024-01-10 — образцы\n{decision}\n\n"
                                       f"## Сегодня\n{decision}\n")
        options = dict(as_of="2026-11-28", min_kept=0)
        plan = history_archive.rotate(self.root, key, **options)
        history_archive.rotate(self.root, key, apply=plan["revision"], **options)
        self.assertEqual(self.run_refresh()["eventsAdded"], 1)
        event = project_updates.read_updates(self.root, key)["events"][0]
        self.assertEqual(event["sources"][0]["path"], path.relative_to(self.root).as_posix())
        self.assertEqual(event["sources"][0]["archivePlan"], plan["revision"])

    def test_canonical_state_and_project_decisions_are_citable_and_repeatable(self):
        key, path = self.card("Тираж", "Решили печатать карты на матовой бумаге.\n\nУтвердили обложку.\n", status="Готов")
        storage.create(self.root, "note", "Посторонний протокол", "Утвердили другое решение.", direction=self.area)
        result = self.run_refresh()
        self.assertEqual((result["changed"], result["eventsAdded"], result["summariesUpdated"], result["issues"]),
                         (1, 2, 1, []))
        shown = project_updates.read_updates(self.root, key)
        self.assertEqual(shown["total"], 2)
        self.assertEqual(shown["brief"]["text"], "Статус — Готов")
        self.assertTrue(all(e["sources"][0]["available"] for e in [*shown["events"], shown["brief"]]))
        before = path.read_bytes()
        self.assertEqual(self.run_refresh()["changed"], 0)
        self.assertEqual(path.read_bytes(), before)
        Workspace(self.root).edit_record({"id": key, "revision": shown["revision"], "status": "Отправлен"})
        self.assertEqual(self.run_refresh()["summariesUpdated"], 1)
        self.assertIn("Отправлен", project_updates.read_updates(self.root, key)["brief"]["text"])

    def test_processed_field_only_publishes_approved_value_and_respects_permission(self):
        key, path = self.card("Набор")
        rule = self.batch.routing.set_rule(self.area, "Веди сроки.", ["next_step"], [])
        original = self.root / "Inbox" / "Встреча.md"
        quote = "Следующий шаг — собрать образцы. Личное слово из переписки."
        original.write_text(quote)
        item, = self.batch.pending()
        action = {"kind": "project", "project": key, "direction": self.area, "field": "next_step",
                  "value": "собрать образцы", "line": 1, "quote": quote, "expected_revision": storage.read_record(path)["revision"],
                  "rule_revision": rule["revision"]}
        self.batch.apply({"path": item["path"], "revision": item["revision"], "actions": [action]})
        before = path.read_bytes()
        self.assertEqual(self.run_refresh()["changed"], 0)
        self.assertEqual(path.read_bytes(), before)
        self.batch.routing.set_rule(self.area, "Веди историю.", ["event", "summary"], [], rule["revision"])
        result = self.run_refresh()
        self.assertEqual((result["eventsAdded"], result["summariesUpdated"], result["issues"]), (1, 1, []))
        updates = project_updates.read_updates(self.root, key)
        source = updates["events"][0]["sources"][0]
        self.assertEqual((source["quote"], source["available"]), ("собрать образцы", True))
        self.assertNotIn("Личное слово", path.read_text())
        self.assertEqual(self.run_refresh()["changed"], 0)

    def test_owner_text_and_independent_note_are_preserved(self):
        key, path = self.card("Принтер", "## Коротко\n\nЖдём решения владельца.\n", status="Доставлен")
        storage.create(self.root, "note", "Принтер", "Решили установить красный лоток.", direction=self.area)
        self.card("Пустой")
        before = path.read_bytes()
        result = self.run_refresh()
        self.assertEqual((result["examined"], result["changed"], result["manualPreserved"], result["issues"]),
                         (2, 0, 1, []))
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(project_updates.read_updates(self.root, key)["total"], 0)

    def test_hidden_decision_cannot_become_project_brief_or_event(self):
        hidden = "<!-- Черновик\nРешили заказать черновой тираж.\n-->\n"
        key, path = self.card("Оформление", hidden)
        self.assertEqual(self.run_refresh()["changed"], 0)
        shown = project_updates.read_updates(self.root, key)
        self.assertIsNone(shown["brief"])
        self.assertEqual(shown["events"], [])
        visible = "Решили заказать утверждённый тираж."
        record = storage.read_record(path)
        storage.update(self.root, key, record["body"] + "\nСинтаксис комментария начинается с `<!--`.\n" + visible, record["revision"])
        self.assertEqual(self.run_refresh()["eventsAdded"], 1)
        event, = project_updates.read_updates(self.root, key)["events"]
        self.assertEqual(event["sources"][0]["quote"], visible)
        self.assertTrue(event["sources"][0]["available"])
        self.assertEqual(self.run_refresh()["changed"], 0)

    def test_tentative_examples_and_duplicates_do_not_block_an_independent_project(self):
        _, first = self.card("Дубль", "Решили заказать тираж.")
        copy = first.with_name("Копия.md")
        original = first.read_bytes()
        copy.write_bytes(original)
        key, path = self.card("Настоящий", "Решили бы перенести тираж.\n\n## Предложения\n"
                              "Утвердили бюджет.\n### Смета\nСогласовали цены.\n"
                              "## Пример\nРешили нанять курьера.\n## Итоги\n"
                              "Решили заказать пробный тираж.\n```md\nРешили изменить макет.\n```\n")
        result = self.run_refresh()
        self.assertEqual((result["examined"], result["changed"], result["eventsAdded"]), (3, 1, 1))
        self.assertEqual({i["path"] for i in result["issues"]}, {p.relative_to(self.root).as_posix() for p in [first, copy]})
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(copy.read_bytes(), original)
        changed = path.rename(path.with_name("Тираж мастерской.md"))
        changed.write_text(changed.read_text().replace("## Итоги", "## Решения команды\n\nПредисловие."))
        event, = project_updates.read_updates(self.root, key)["events"]
        self.assertEqual(event["sources"][0]["quote"], "Решили заказать пробный тираж.")
        self.assertTrue(event["sources"][0]["available"])
        self.assertEqual(event["sources"][0]["path"], changed.relative_to(self.root).as_posix())
        # Reordering the generated sections is independent of the original decision.
        text = changed.read_text()
        self.assertNotIn("## История сводки проекта", text)
        brief = text.index("## Коротко")
        events = text.index("## Последнее")
        left, right = sorted((brief, events))
        changed.write_text(text[:left] + text[right:] + text[left:right])
        for _ in range(2):
            self.assertEqual(self.run_refresh()["changed"], 0)
            source = project_updates.read_updates(self.root, key)["events"][0]["sources"][0]
            self.assertTrue(source["available"])
            self.assertEqual(changed.read_text().splitlines()[source["line"] - 1], source["quote"])

    def test_refresh_protects_manual_deletion_and_advances_unambiguous_dated_ai_summary(self):
        key, path = self.card("Палитра", status="Согласован план")
        rule = self.batch.routing.rules()[0]
        def incoming(date, fact, **extra):
            quote = date + ". " + fact
            (self.root / "Inbox" / (date + ".md")).write_text(quote)
            item, = self.batch.pending()
            action = {"kind": "project_event", "direction": self.area, "project": key, "quote": quote, "line": 1,
                      "rule_revision": rule["revision"],
                      "expected_revision": state_store.apply_revision(self.root, storage.read_record(path))["revision"],
                      "date": date, "text": fact, **extra}
            self.batch.apply({"path": item["path"], "revision": item["revision"], "actions": [action]})
        incoming("2026-11-20", "Заказан пробный оттиск.", summary="Ожидаем пробный оттиск.")
        incoming("2026-11-22", "Пробный оттиск получен.")
        result = self.run_refresh()
        self.assertEqual((result["eventsAdded"], result["summariesUpdated"], result["issues"]), (0, 1, []))
        current = project_updates.read_updates(self.root, key)
        self.assertEqual(current["brief"]["text"], "Пробный оттиск получен.")
        self.assertTrue(current["brief"]["sources"][0]["available"])
        self.assertEqual(self.run_refresh()["changed"], 0)

        manual = project_updates.write_update(self.root, key, field="brief", text="Принято. Ждём сверки.",
                                             actor="manual", revision=current["revision"])
        source = current["brief"]["sources"][0]
        agreed = project_updates.write_update(self.root, key, field="brief", text="Согласованная ручная сводка.",
                                             sources=[source], revision=manual["revision"],
                                             accepted_manual_revision=manual["revision"])
        self.assertTrue(agreed["brief"]["acceptedByOwner"])
        incoming("2026-11-23", "Краски доставлены.")
        self.assertEqual(self.run_refresh()["manualPreserved"], 1)
        self.assertEqual(project_updates.read_updates(self.root, key)["brief"]["text"], "Согласованная ручная сводка.")

        raw = path.read_text()
        start = raw.index("## Коротко\n")
        next_h = raw.find("\n## ", start + 1)
        end = next_h + 1 if next_h != -1 else len(raw)
        path.write_text(raw[:start] + raw[end:])
        before = path.read_bytes()
        result = self.run_refresh()
        self.assertEqual((result["manualPreserved"], result["issues"], result["changed"]), (1, [], 0))
        self.assertEqual(path.read_bytes(), before)

    def test_recorded_agreement_and_explicit_project_link_but_not_a_name_or_two_recipients(self):
        key, path = self.card("Кабинет", "Для первого запуска согласован вход по одноразовой ссылке.\n"
                              "Для следующего запуска не согласован срок.\n"
                              "Для повторного запуска будет согласован другой порядок.\n"
                              "> Для примера согласован новый цвет.\n")
        other_key, other = self.card("Поддержка")
        note = storage.create(self.root, "note", "Совместная встреча",
                              "Решили проверить [Кабинет](../Projects/Кабинет.md) на стенде.\n"
                              "Решили проверить проект Поддержка с консультантом.\n"
                              "Решили созвониться по [Кабинету](../Projects/Кабинет.md) и "
                              "[Поддержке](../Projects/Поддержка.md).\n", direction=self.area)
        result = self.run_refresh()
        self.assertEqual((result["eventsAdded"], result["changed"]), (2, 1))
        self.assertEqual(result["example"], {"id": key, "path": path.relative_to(self.root).as_posix()})
        self.assertEqual(len(result["issues"]), 1)
        self.assertEqual(project_updates.read_updates(self.root, other_key)["total"], 0)
        rows = project_updates.read_updates(self.root, key)["events"]
        self.assertEqual({e["text"] for e in rows}, {"«Решили проверить Кабинет на стенде.»",
                         "«Для первого запуска согласован вход по одноразовой ссылке.»"})
        self.assertTrue(all(e["sources"][0]["available"] for e in rows))
        renamed = note.rename(note.with_name("Протокол.md"))
        before = path.read_bytes()
        self.assertEqual(self.run_refresh()["changed"], 0)
        self.assertEqual(path.read_bytes(), before)
        rows = project_updates.read_updates(self.root, key)["events"]
        self.assertTrue(any(e["sources"][0]["available"] and e["sources"][0]["path"]
                            == renamed.relative_to(self.root).as_posix() for e in rows))
        moved = path.rename(path.with_name("Кабинет поддержки.md"))
        renamed.write_text(renamed.read_text().replace("Кабинет.md", "Кабинет%20поддержки.md"))
        self.assertEqual(self.run_refresh()["eventsAdded"], 0)
        self.assertEqual(project_updates.read_updates(self.root, key)["total"], 2)

    def test_unique_wikilink_targets_and_confirmed_negative_decision(self):
        key, _ = self.card("Тираж", "Решение: пока не принято.\nРешение: возможно сменим шрифт.\nРешили не переносить выпуск.")
        other, _ = self.card("Архив")
        storage.create(self.root, "note", "Архив", "Решили изучить смету.", direction=self.area)
        storage.create(self.root, "note", "Совет", "Решили проверить [[Projects/Тираж|журнал]] в пятницу.\n"
                       "Утвердили цену для [[Тираж]].\nРешили изменить [[Архив]].", direction=self.area)
        result = self.run_refresh()
        self.assertEqual((result["changed"], result["eventsAdded"]), (1, 3))
        self.assertEqual(len(result["issues"]), 1)
        self.assertEqual(project_updates.read_updates(self.root, other)["total"], 0)
        result = project_updates.read_updates(self.root, key)
        self.assertEqual({e["text"] for e in result["events"]}, {"«Решили проверить журнал в пятницу.»",
                         "«Утвердили цену для Тираж.»", "«Решили не переносить выпуск.»"})
        self.assertEqual(self.run_refresh()["changed"], 0)

    def test_first_refresh_keeps_markdown_source_labels_on_the_original_line(self):
        _, path = self.card("Поставка", "Цель — выпустить карту.\n\nДля первого запуска согласован вход по ссылке.")
        original = path.read_bytes().replace(b"schema_version: 1", b"schema_version: 1 # owner setting")
        path.write_bytes(original.replace(b"\n", b"\r\n"))
        fact = "Для первого запуска согласован вход по ссылке."
        number = path.read_text().splitlines().index(fact) + 1
        result = self.run_refresh()
        self.assertEqual((result["eventsAdded"], result["summariesUpdated"], result["issues"]), (1, 1, []))
        current = path.read_bytes()
        lines = current.decode().splitlines()
        self.assertEqual(lines[number - 1], fact)
        footers = [line for line in lines if line.startswith("[Источник, строка ")]
        self.assertEqual(len(footers), 2)
        self.assertTrue(all(line.startswith(f"[Источник, строка {number}]") for line in footers))
        self.assertIn(b"schema_version: 1 # owner setting", current)
        self.assertNotIn(b"\n", current.replace(b"\r\n", b""))
        self.assertEqual(self.run_refresh()["changed"], 0)
        self.assertEqual(path.read_bytes(), current)

    def test_processed_sources_and_summary_survive_properties_rewrites_and_event_edits(self):
        edited = "Решили сохранить макет."
        removed = "Решили заказать тираж."
        for legacy in ("", "standalone", "inline"):
            with self.subTest(legacy=legacy):
                key, path = self.card("Макет " + (legacy or "новый"), edited + "\n" + removed, status="Готов")
                self.assertEqual(self.run_refresh()["eventsAdded"], 2)
                raw = path.read_text()
                self.assertNotIn("<!-- brain-project-refresh:", raw)
                if legacy:
                    from second_brain.core import state_store
                    saved_state = state_store.read_state(self.root, "project", key)
                    state = saved_state["refreshState"]
                    delete_state(self.root, "project", key)
                    if "entries" in saved_state:
                        state_store.write_domains(self.root, "project", key, {"entries": saved_state["entries"]})
                    marks = ["# project-refresh-event " + k for k in state["events"]]
                    marks.append("# project-refresh-brief " + state["brief"])
                    raw = raw.replace("schema_version: 1", "schema_version: 1"
                        + (("\n" + "\n".join(marks)) if legacy == "standalone" else ("  " + "  ".join(marks))))
                    path.write_text(raw)
                    result = self.run_refresh()
                    self.assertEqual((result["changed"], result["eventsAdded"], result["summariesUpdated"]), (1, 0, 0))
                rows = path.read_text().splitlines(keepends=True)
                index = next(i for i, line in enumerate(rows) if line.strip() == "«" + removed + "»")
                stop = index + 2 if index + 1 < len(rows) and rows[index + 1].strip() else index + 1
                del rows[index - 1:stop]
                raw = "".join(rows).replace("«" + edited + "»\n", "Владелец уточнил решение.\n")
                raw = re.sub(r"^# project-refresh-.*\n|  # project-refresh-(?:event|brief) [a-f0-9]{64}", "", raw, flags=re.M)
                path.write_text(raw)
                current = storage.read_record(path)
                storage.edit(self.root, key, current["revision"], {"status": "Отправлен"})
                result = self.run_refresh()
                self.assertEqual((result["eventsAdded"], result["summariesUpdated"], result["issues"]), (0, 1, []))
                page = project_updates.read_updates(self.root, key)
                self.assertEqual(page["brief"]["text"], "Статус — Отправлен")
                self.assertEqual([(e["text"], e["manual"]) for e in page["events"]], [("Владелец уточнил решение.", True)])
                before = path.read_bytes()
                self.assertEqual(self.run_refresh()["changed"], 0)
                self.assertEqual(path.read_bytes(), before)

    def test_later_local_decisions_keep_source_labels_and_refresh_in_one_pass(self):
        from second_brain.core import state_store
        key, path = self.card("Палитра", "Решили заказать обложку.", status="Готов")
        self.run_refresh()
        decisions = ["2026-11-19. Решили заказать оттиск.", "2026-11-20. Решили заказать переплёт."]
        path.write_text(path.read_text() + "\n## Заметки\n" + "\n".join(decisions) + "\n")
        report = self.run_refresh()
        self.assertEqual((report["eventsAdded"], report["issues"]), (2, []))
        lines = path.read_text().splitlines()
        page = project_updates.read_updates(self.root, key)
        entries_state = state_store.read_state(self.root, "project", key)["entries"]
        for event in page["events"]:
            source, = event["sources"]
            original = lines.index(source["quote"]) + 1
            meta = entries_state[event["entryId"]]
            self.assertTrue(source["available"])
            self.assertEqual((source["line"], meta["sources"][0]["line"]), (original, original))
            self.assertIn(f"[Источник, строка {original}]", lines[event["line"]])
        before = path.read_bytes()
        self.assertEqual(self.run_refresh()["changed"], 0)
        self.assertEqual(path.read_bytes(), before)

    def test_migration_corrects_old_source_labels_when_no_new_decision_is_needed(self):
        key, path = self.card("Переплёт", "## Журнал\nРешили утвердить макет.", status="Готов")
        self.run_refresh()
        from second_brain.core import state_store
        raw = path.read_text()
        self.assertNotIn("<!-- brain-project-refresh:", raw)
        saved_state = state_store.read_state(self.root, "project", key)
        state = saved_state["refreshState"]
        delete_state(self.root, "project", key)
        if "entries" in saved_state:
            state_store.write_domains(self.root, "project", key, {"entries": saved_state["entries"]})
        marks = ["# project-refresh-event " + k for k in state["events"]] + ["# project-refresh-brief " + state["brief"]]
        # A previous release wrote its marker in YAML and an edit moved the cited passage.
        path.write_text(raw.replace("schema_version: 1", "schema_version: 1  " + "  ".join(marks))
                        .replace("## Журнал\n", "## Журнал\nПояснение владельца.\n"))
        result = self.run_refresh()
        self.assertEqual((result["changed"], result["eventsAdded"], result["summariesUpdated"]), (1, 0, 0))
        lines = path.read_text().splitlines()
        row, = project_updates.read_updates(self.root, key)["events"]
        number = lines.index("Решили утвердить макет.") + 1
        meta = state_store.read_state(self.root, "project", key)["entries"][row["entryId"]]
        self.assertEqual(meta["sources"][0]["line"], number)
        self.assertIn(f"[Источник, строка {number}]", lines[row["line"]])

    def test_self_citation_after_rotation_and_rename_uses_the_retained_line_and_current_archive_plan(self):
        from second_brain.core import state_store
        quote = "Согласование получено."
        key, path = self.card("Обложка", "## Журнал\n- 2024-01-10 — обсудили макет\n  Подробности встречи.\n"
            "  Решение зафиксировано.\n\n## Последнее\n<!-- /brain-project-section -->\n\n## Решения\n" + quote)
        source = {"path": path.relative_to(self.root).as_posix(), "line": path.read_text().splitlines().index(quote) + 1,
                  "quote": quote}
        project_updates.write_update(self.root, key, field="event", text="Подготовка завершена.", sources=[source],
                                     revision=project_updates.read_updates(self.root, key)["revision"])
        options = dict(as_of="2026-11-28", min_kept=0)
        plan = history_archive.rotate(self.root, key, **options)
        self.assertEqual(plan["moved"], 1)
        history_archive.rotate(self.root, key, apply=plan["revision"], **options)
        path = path.rename(path.with_name("Готовая обложка.md"))
        page = project_updates.write_update(self.root, key, field="event", text="Проверено владельцем.", actor="manual",
                                            revision=project_updates.read_updates(self.root, key)["revision"])
        event = next(e for e in page["events"] if e["text"] == "Подготовка завершена.")
        lines = path.read_text().splitlines()
        stored, = state_store.read_state(self.root, "project", key)["entries"][event["entryId"]]["sources"]
        number = lines.index(quote) + 1
        self.assertEqual((stored["archivePlan"], stored["path"], stored["line"]),
                         (plan["revision"], path.relative_to(self.root).as_posix(), number))
        self.assertIn(storage.markdown_link(f"Источник, строка {number}", path, path.parent), lines[event["line"]])
        current, = event["sources"]
        self.assertEqual((current["available"], current["line"], current["quote"]), (True, number, quote))

    def test_edit_does_not_relabel_a_revoked_source_with_the_same_words_in_another_section(self):
        from second_brain.core import state_store
        quote = "Согласование получено."
        key, path = self.card("Обложка", "## Последнее\n<!-- /brain-project-section -->\n\n"
                              "## Первый этап\n" + quote + "\n## Другой этап\n" + quote)
        source = {"path": path.relative_to(self.root).as_posix(), "line": path.read_text().splitlines().index(quote) + 1,
                  "quote": quote}
        page = project_updates.write_update(self.root, key, field="event", text="Первый этап завершён.", sources=[source],
                                            revision=project_updates.read_updates(self.root, key)["revision"])
        original, = page["events"]
        saved_meta = dict(state_store.read_state(self.root, "project", key)["entries"][original["entryId"]])
        path.write_text(path.read_text().replace("## Первый этап", "## Третий этап"))
        page = project_updates.write_update(self.root, key, field="event", text="Новая запись.", actor="manual",
                                            revision=project_updates.read_updates(self.root, key)["revision"])
        updated = next(e for e in page["events"] if e["text"] == original["text"])
        self.assertFalse(updated["sources"][0]["available"])
        self.assertEqual(state_store.read_state(self.root, "project", key)["entries"][updated["entryId"]], saved_meta)

    def test_bad_date_in_linked_note_leaves_other_decisions_and_summary_available(self):
        key, path = self.card("Поставка", status="Готов")
        note = storage.create(self.root, "note", "Протокол",
            "2026-02-30. Решили заказать [[Поставка]].\n2026-11-20. Решили согласовать [[Поставка]].")
        result = self.run_refresh()
        self.assertEqual((result["eventsAdded"], result["summariesUpdated"]), (1, 1))
        issue, = result["issues"]
        self.assertEqual(issue["path"], note.relative_to(self.root).as_posix())
        self.assertIn(f"Строка {storage.read_record(note)['body_start']}", issue["reason"])
        self.assertEqual(project_updates.read_updates(self.root, key)["events"][0]["date"], "2026-11-20")
        self.assertEqual(self.run_refresh()["changed"], 0)

    def test_inbox_field_changes_stay_outside_handwritten_project_sections(self):
        rule = self.batch.routing.set_rule(self.area, "Веди статус и срок.", ["status", "due"], [])
        for section in ("Коротко", "Последнее"):
            with self.subTest(section=section):
                key, path = self.card(section, "## " + section + "\n\nГотовим зал.")
                quote = f"{section}. Статус — готов. Срок — 2026-12-11."
                (self.root / "Inbox" / "Встреча.md").write_text(quote)
                item, = self.batch.pending()
                common = dict(kind="project", project=key, direction=self.area, rule_revision=rule["revision"],
                              expected_revision=storage.read_record(path)["revision"], line=1, quote=quote)
                result = self.batch.apply({"path": item["path"], "revision": item["revision"],
                    "actions": [dict(common, field="status", value="готов"), dict(common, field="due", value="2026-12-11")]})
                self.assertEqual(len(result["applied"]), 2)
                page = project_updates.read_updates(self.root, key)
                entries = [page["brief"]] if section == "Коротко" else page["events"]
                self.assertEqual([(e["text"], e["manual"]) for e in entries], [("Готовим зал.", True)])
                self.assertIn("Срок — 2026-12-11.", path.read_text())
