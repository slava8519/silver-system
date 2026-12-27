"""Attribution, replay and privacy on synthetic Inbox receipts and stream cards."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import state_store, storage
from second_brain.inbox import api as intake
from second_brain.people.api import People
from second_brain.projects.api import read_updates, write_update
from second_brain.reports import api as reports
from second_brain.search.api import ProjectEntrySources
from second_brain.vault import api as vault
from second_brain.interfaces.mcp.mcp_budgets import json_utf8_bytes
from second_brain.interfaces.mcp.mcp_people_tools import tool_people_read


class AuthorshipTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = storage.initialize(Path(temp.name) / "Mixed")
        self.batch = intake.Batch(self.root)
        self.rules = {}
        for topic in ("Внедрение ИТ", "Личные задачи", "Парфюмерия"):
            direction = storage.read_record(storage.create(self.root, "direction", topic))["id"]
            self.rules[direction] = self.batch.routing.set_rule(
                direction, topic, ["status", "event"], ["shared", "personal"], direction_fields=["event", "desk"],
            )["revision"]
        self.it, self.home, self.scent = tuple(self.rules)
        self.project = storage.read_record(storage.create(self.root, "project", "Маршруты", direction=self.it))

    def submit(self, name, text, *actions):
        rel = f"Inbox/{name}.txt"
        (self.root / rel).write_text(text, encoding="utf-8")
        item = next(i for i in self.batch.pending() if i["path"] == rel)
        return self.batch.apply({"path": rel, "revision": item["revision"], "actions": list(actions)})

    def stale_event(self):
        text = "Стенд готов."
        action = {"kind": "project_event", "project": self.project["id"], "direction": self.it,
                  "line": 1, "quote": text, "expected_revision": self.project["revision"],
                  "rule_revision": self.rules[self.it]}
        result = self.submit("Стенд", text, {**action, "expected_revision": "a" * 64})
        question, = result["triage"]
        self.assertEqual(question["reasonCode"], "revision_conflict")
        return question, action

    def test_retry_replays_without_fabricating_an_owner_answer(self):
        question, action = self.stale_event()
        identifier = question["id"]
        with self.assertRaises(ValueError):
            self.batch.retry(identifier, [{**action, "project": self.it}])
        with self.assertRaises(ValueError):
            self.batch.retry(identifier, [{**action, "fact_key": "allocation"}])
        with self.assertRaises(ValueError):
            self.batch.retry(identifier, [{**action, "targets": [{"id": self.home, "kind": "direction"}]}])
        result = self.batch.retry(identifier, [action])
        self.assertEqual((result["retry"], result["actor"]), ("revision_conflict", "ai"))
        self.assertEqual(result["job"], identifier)
        self.assertEqual(len(result["applied"]), 1)
        self.assertEqual(self.batch.retry(identifier, [action]), result)
        self.assertEqual(self.batch.triage(), [])
        self.assertEqual(intake.clarification_authors(self.root, result["revision"]), [])
        receipt = (self.root / result["processedPath"]).read_text(encoding="utf-8")
        self.assertIn("Технический повтор ИИ", receipt)
        self.assertNotIn("Уточнение владельца", receipt)
        with self.assertRaises(storage.ConflictError):
            self.batch.retry(identifier, [{**action, "text": "Иная формулировка"}])
        self.assertEqual(read_updates(self.root, self.project["id"])["total"], 1)

    def test_retry_cannot_bypass_owner_confirmation_or_use_a_forged_reason(self):
        text = "Статус проекта готов. А второй проект готов?"
        action = {"kind": "project", "field": "status", "value": "готов", "project": self.project["id"],
                  "direction": self.it, "line": 1, "quote": "готов", "rule_revision": self.rules[self.it],
                  "expected_revision": self.project["revision"], "clarification": "Подтверждаю, статус проекта готов."}
        stale = self.submit("Статус", text, {**action, "rule_revision": "a" * 64, "quote": "Статус проекта готов."})
        technical, = stale["triage"]
        self.assertEqual((technical["triageKind"], technical["reasonCode"], technical["retryable"]),
                         ("technical", "rule_conflict", True))
        # rule_conflict retry MUST NOT alter quote (strict per-reasonCode allowlist).
        with self.assertRaises(ValueError):
            self.batch.retry(technical["id"], [action])
        # Fixing only rule_revision succeeds without fabricating an owner confirmation.
        repeated = self.batch.retry(technical["id"], [{**action, "quote": "Статус проекта готов."}])
        self.assertEqual(len(repeated["applied"]), 1)
        self.assertEqual(repeated["triage"], [])
        # An explicit owner question with a forged technical reason remains owner_question and cannot be retried.
        case = self.submit("Вопрос", "Кто?", {"kind": "triage", "line": 1, "quote": "Кто?",
                                               "reason": technical["reason"]})
        owner_q, = case["triage"]
        self.assertEqual((owner_q["triageKind"], owner_q["reasonCode"], owner_q["retryable"]),
                         ("owner_question", None, False))
        with self.assertRaises(storage.ConflictError):
            self.batch.retry(owner_q["id"], [action])

    def test_bad_date_can_be_retried_without_claiming_a_date_or_an_owner_response(self):
        text = "Согласована витрина."
        action = {"kind": "project_event", "project": self.project["id"], "direction": self.it,
                  "line": 1, "quote": text, "expected_revision": self.project["revision"],
                  "rule_revision": self.rules[self.it]}
        failed = self.submit("Витрина", text, {**action, "date": "2026-01-03"})
        technical, = failed["triage"]
        self.assertEqual(technical["reasonCode"], "unconfirmed_date")
        result = self.batch.retry(technical["id"], [action])
        self.assertEqual(result["applied"][0]["dateReason"], "no_confirmed_date")
        self.assertEqual(intake.clarification_authors(self.root, result["revision"]), [])
        self.assertIsNone(read_updates(self.root, self.project["id"])["events"][0]["date"])

    def test_legacy_clarification_preserves_original_bytes_and_replay(self):
        question, action = self.stale_event()
        identifier = question["id"]
        resolved = self.batch.resolve(identifier, "Сверена актуальная ревизия проекта.")
        ready, = self.batch.pending()
        plan = {"path": ready["path"], "revision": ready["revision"], "actions": [action],
                "triage_id": identifier}
        result = self.batch.apply(plan)
        self.assertEqual(len(result["applied"]), 1)
        correction = {"reason": "Проверено по журналу вызовов тестового клиента."}
        # Explicit owner answers in new receipts are never automatically eligible.
        with self.assertRaises(storage.ConflictError):
            intake.correct_clarification_author(self.root, identifier, resolved["clarification_revision"], **correction)
        source = result["revision"]
        events = state_store.get_domain(self.root, "receipt", source, "events")[1]
        answer, = [e for e in events if e["op"] == "clarify"]
        del answer["author"]  # Simulate the legacy schema.
        state_store.write_domain(self.root, "receipt", source, "events", events)
        prior, = intake.clarification_authors(self.root, source)
        self.assertTrue(prior["eligible"])
        before = (self.root / result["processedPath"]).read_bytes()
        with self.assertRaises(storage.ConflictError):
            intake.correct_clarification_author(self.root, identifier, "a" * 64, **correction)
        revision = prior["clarification_revision"]
        changed = intake.correct_clarification_author(self.root, identifier, revision, **correction)
        self.assertTrue(changed["changed"])
        self.assertFalse(intake.correct_clarification_author(self.root, identifier, revision, **correction)["changed"])
        after = (self.root / result["processedPath"]).read_bytes()
        self.assertTrue(after.startswith(before))
        self.assertIn("Поправка авторства", after.decode())
        self.assertEqual(events, state_store.get_domain(self.root, "receipt", source, "events")[1])
        corrected, = intake.clarification_authors(self.root, source)
        self.assertEqual((corrected["author"], corrected["clarification_revision"]), ("ai", revision))
        self.assertEqual(self.batch.apply(plan), result)
        self.assertEqual(vault.check_vault(self.root)["issues"]["total"], 0)

    def promote(self, *, legacy=False):
        text = "Согласована пробная партия."
        note = storage.create(self.root, "note", "Согласование", text, direction=self.scent)
        self.ref = {"path": note.relative_to(self.root).as_posix(), "quote": text,
                    "line": note.read_text(encoding="utf-8").splitlines().index(text) + 1}
        direction = read_updates(self.root, self.scent)
        for field in ("desk", "event"):
            direction = write_update(self.root, self.scent, field=field, text=text,
                                     revision=direction["revision"], sources=[self.ref])
        ids = [direction[k][0]["entryId"] for k in ("desk", "events")]
        result = vault.promote_to_project(
            self.root, self.scent, direction["revision"], "Пробная партия", entry_ids=ids,
            summary="Нужно проверить образцы.", close_desk_items=False,
            **({"summary_author": "manual"} if legacy else {}),
        )
        self.assertEqual(result["closedDeskCount"], 0)
        project = result["project"]["id"]
        if legacy:
            for kind, card in (("project", project), ("direction", self.scent)):
                entries = state_store.get_domain(self.root, kind, card, "entries")[1]
                for item in entries.values():
                    item.pop("provenance", None)
                    item.pop("protected", None)
                    if item["author"] == "system":
                        item["author"] = "manual"
                state_store.write_domain(self.root, kind, card, "entries", entries)
            history = state_store.get_domain(self.root, "project", project, "briefHistory")[1]
            for item in history:
                item.pop("provenance", None)
            state_store.write_domain(self.root, "project", project, "briefHistory", history)
        return project, ids

    def assert_protected(self, project):
        saved = read_updates(self.root, project)
        self.assertTrue(saved["brief"]["protected"])
        self.assertFalse(saved["brief"]["manual"])
        self.assertEqual(saved["brief"]["author"], "ai")
        with self.assertRaises(storage.ConflictError):
            write_update(self.root, project, revision=saved["revision"], field="brief",
                         text="Новая сводка.", sources=[self.ref])
        self.assertEqual(read_updates(self.root, project)["brief"], saved["brief"])

    def test_promoted_brief_protected_and_system_event_keeps_verified_origins(self):
        with self.assertRaises(storage.ConflictError):
            vault.promote_to_project(self.root, self.scent, read_updates(self.root, self.scent)["revision"],
                                     "Без источников", summary="Нет оснований.")
        project, ids = self.promote()
        self.assert_protected(project)
        saved = read_updates(self.root, project)
        self.assertTrue(saved["brief"]["sources"][0]["available"])
        for section, entry_id in zip(("desk", "events"), ids):
            copy = saved[section][0]
            self.assertEqual(copy["author"], "ai")
            self.assertEqual(copy["provenance"]["copiedFrom"]["entryId"], entry_id)
        event = read_updates(self.root, self.scent)["events"][0]
        self.assertEqual((event["author"], event["provenance"]["projectId"]), ("system", project))
        self.assertEqual(vault.check_vault(self.root)["issues"]["total"], 0)

    def test_owner_summary_is_preserved_and_service_events_require_an_actual_promotion(self):
        snapshot = read_updates(self.root, self.home)
        created = vault.promote_to_project(self.root, self.home, snapshot["revision"], "Выходные",
                                           summary="Билеты куплены.", summary_author="manual")
        project = created["project"]["id"]
        brief = read_updates(self.root, project)["brief"]
        self.assertEqual((brief["manual"], brief["provenance"]["initiatedBy"]), (True, "owner"))
        with self.assertRaises(storage.ConflictError):
            vault.correct_promotion_author(self.root, project, brief["entryId"], reason="Проверено.")
        current = read_updates(self.root, self.home)
        event = current["events"][0]
        with self.assertRaises(ValueError):
            write_update(self.root, self.home, field="event", text="Произвольное сообщение.",
                         actor="system", promotion=event["provenance"], revision=current["revision"])
        self.assertEqual(read_updates(self.root, self.home), current)

    def test_legacy_promotion_keeps_history_ids_and_open_desk_items(self):
        project, ids = self.promote(legacy=True)
        old = read_updates(self.root, project)
        original = read_updates(self.root, self.scent)
        history = state_store.get_domain(self.root, "project", project, "briefHistory")
        kwargs = {"reason": "Сопоставлены исходная запись, журнал клиента и связь карточек."}
        for target, row, expected in ((project, old["brief"], "ai"), (self.scent, original["events"][0], "system")):
            saved = vault.correct_promotion_author(self.root, target, row["entryId"], **kwargs)
            self.assertEqual((saved["before"], saved["after"]), ("manual", expected))
            self.assertFalse(vault.correct_promotion_author(self.root, target, row["entryId"], **kwargs)["changed"])
        for section, entry_id in zip(("desk", "events"), ids):
            child = old[section][0]["entryId"]
            self.assertTrue(vault.link_promotion_copy(self.root, project, child, entry_id, **kwargs)["changed"])
            self.assertFalse(vault.link_promotion_copy(self.root, project, child, entry_id, **kwargs)["changed"])
            current = read_updates(self.root, project)[section][0]
            self.assertEqual(current["entryId"], child)
            self.assertEqual(current["provenance"]["copiedFrom"]["entryId"], entry_id)
            self.assertEqual(current["text"], old[section][0]["text"])
        self.assertEqual(read_updates(self.root, self.scent)["desk"], original["desk"])
        self.assertEqual(state_store.get_domain(self.root, "project", project, "briefHistory"), history)
        self.assert_protected(project)
        self.assertEqual(vault.check_vault(self.root)["issues"]["total"], 0)

    def test_legacy_promotion_respects_hand_edits(self):
        project, _ = self.promote(legacy=True)
        original = read_updates(self.root, project)
        note = self.root / original["path"]
        note.write_text(note.read_text(encoding="utf-8").replace(original["brief"]["text"], "Ручной текст."),
                        encoding="utf-8")
        with self.assertRaises(storage.ConflictError):
            vault.correct_promotion_author(self.root, project, original["brief"]["entryId"], reason="Проверено.")
        self.assertEqual(read_updates(self.root, project)["brief"]["text"], "Ручной текст.")

    def test_explicit_brief_sources_preserve_report_lines_and_require_copied_events(self):
        project, _ = self.promote(legacy=True)
        old = read_updates(self.root, project)
        entry = old["brief"]["entryId"]
        path = self.root / old["path"]
        before = path.read_bytes()
        other = "Другая запись."
        note = storage.create(self.root, "note", "Ещё одна заметка", other, direction=self.scent)
        unrelated = {"path": note.relative_to(self.root).as_posix(), "quote": other,
                     "line": note.read_text(encoding="utf-8").splitlines().index(other) + 1}
        with self.assertRaises(storage.ConflictError):
            vault.correct_promotion_author(self.root, project, entry, reason="Сверка.", sources=[unrelated])
        self.assertEqual(old["revision"], read_updates(self.root, project)["revision"])
        opts = {"reason": "Проверена связь копии с исходным событием.", "sources": [self.ref]}
        self.assertTrue(vault.correct_promotion_author(self.root, project, entry, **opts)["changed"])
        self.assertFalse(vault.correct_promotion_author(self.root, project, entry, **opts)["changed"])
        self.assertEqual(path.read_bytes(), before)
        self.assert_protected(project)
        current = read_updates(self.root, project)["brief"]
        for key in ("entryId", "line", "text", "updated"):
            self.assertEqual(current[key], old["brief"][key])
        self.assertTrue(current["sources"][0]["available"])
        self.assertEqual(current["provenance"]["verifiedCopies"][0]["entryId"], old["events"][0]["entryId"])
        check = ProjectEntrySources(self.root, require_originals=True)
        self.assertTrue(check.accepts_line(storage.read_record(path), current["line"]))
        self.assertEqual(vault.check_vault(self.root)["issues"]["total"], 0)
        (self.root / self.ref["path"]).unlink()
        check = ProjectEntrySources(self.root, require_originals=True)
        self.assertFalse(check.accepts_line(storage.read_record(path), current["line"]))

    def test_preview_blocks_loss_of_existing_draft_reference_and_undo_keeps_it_accessible(self):
        project, _ = self.promote(legacy=True)
        old = read_updates(self.root, project)
        brief = old["brief"]
        draft = reports.save_issue(
            self.root, title="Проверка образцов", body="На встрече нужно проверить образцы.",
            template_id="free-report", template_version=1, draft=True,
            sources=[{"path": old["path"], "line": brief["line"], "quote": brief["text"]}],
        )
        issue_id = draft["id"]
        original = reports.get_issue(self.root, issue_id)
        self.assertTrue(original["sources"][0]["available"])
        change = {"kind": "promotion", "card_id": project, "entry_id": brief["entryId"],
                  "reason": "Сопоставлены исходная запись, её копия и вызов выделения проекта."}
        blocked = vault.history_operation(self.root, {"action": "history_preview", "actions": [change]})
        self.assertFalse(blocked["applicable"])
        self.assertEqual(blocked["citations"]["lost"], [{"issueId": issue_id, "index": 0, "path": old["path"]}])
        with self.assertRaises(storage.ConflictError):
            vault.history_operation(self.root, {"action": "history_apply", "actions": [change],
                                                "revision": blocked["revision"], "request_id": "unverified"})
        self.assertEqual(read_updates(self.root, project)["revision"], old["revision"])
        actions = [{**change, "sources": [self.ref]}]
        preview = vault.history_operation(self.root, {"action": "history_preview", "actions": actions})
        self.assertTrue(preview["applicable"], preview)
        self.assertEqual((preview["citations"]["checked"], preview["citations"]["lost"]), (1, []))
        receipt = vault.history_operation(self.root, {"action": "history_apply", "actions": actions,
                                                     "request_id": "verified", "revision": preview["revision"]})
        self.assert_protected(project)
        self.assertTrue(reports.read_issue_source(self.root, issue_id, 0)["available"])
        self.assertEqual(reports.get_issue(self.root, issue_id)["revision"], original["revision"])
        undone = vault.history_operation(self.root, {"action": "history_undo", "request_id": "verified",
                                                    "revision": receipt["revision"]})
        self.assertEqual(undone["status"], "undone")
        self.assertEqual(read_updates(self.root, project)["revision"], old["revision"])
        self.assertTrue(reports.read_issue_source(self.root, issue_id, 0)["available"])
        self.assertEqual(reports.get_issue(self.root, issue_id), original)

    def test_closed_desk_links_only_verified_inbox_event_and_stays_closed(self):
        direction = read_updates(self.root, self.home)
        quote = "Выбрать рейс."
        result = self.submit("Поездка", quote, {
            "kind": "direction_desk", "direction": self.home, "rule_revision": self.rules[self.home],
            "expected_revision": direction["revision"], "line": 1, "quote": quote,
        })
        event_id = result["applied"][0]["eventId"]
        direction = read_updates(self.root, self.home)
        old_id = direction["desk"][0]["entryId"]
        promotion = vault.promote_to_project(self.root, self.home, direction["revision"], "Отпуск",
                                             entry_ids=[old_id], close_desk_items=True)
        project = promotion["project"]["id"]
        child = read_updates(self.root, project)["desk"][0]["entryId"]
        entries = state_store.get_domain(self.root, "project", project, "entries")[1]
        del entries[child]["provenance"]
        state_store.write_domain(self.root, "project", project, "entries", entries)
        direction = read_updates(self.root, self.home)
        self.assertEqual(direction["desk"], [])
        for invalid in ("a" * 64, old_id):
            with self.assertRaises(storage.ConflictError):
                vault.link_promotion_copy(self.root, project, child, invalid, reason="Сверка.")
        changed = vault.link_promotion_copy(self.root, project, child, event_id, reason="Сверка.")
        self.assertTrue(changed["changed"])
        self.assertFalse(vault.link_promotion_copy(self.root, project, child, event_id, reason="Сверка.")["changed"])
        self.assertEqual(read_updates(self.root, self.home), direction)
        current = read_updates(self.root, project)["desk"][0]
        self.assertEqual(current["entryId"], child)
        origin = current["provenance"]["copiedFrom"]
        self.assertEqual((origin["eventId"], origin["closed"]), (event_id, True))
        self.assertNotIn("entryId", origin)
        self.assertEqual(vault.check_vault(self.root)["issues"]["total"], 0)

    def test_preview_apply_and_undo_preserve_legacy_attribution_and_replay_byte_for_byte(self):
        project, ids = self.promote(legacy=True)
        old = read_updates(self.root, project)
        parent = read_updates(self.root, self.scent)
        question, action = self.stale_event()
        identifier = question["id"]
        self.batch.resolve(identifier, "Повтор после сверки ревизии.")
        ready, = self.batch.pending()
        plan = {"path": ready["path"], "revision": ready["revision"], "actions": [action],
                "triage_id": identifier}
        result = self.batch.apply(plan)
        source = result["revision"]
        events = state_store.get_domain(self.root, "receipt", source, "events")[1]
        for event in events:
            if event["op"] == "clarify":
                del event["author"]
        state_store.write_domain(self.root, "receipt", source, "events", events)
        answer, = intake.clarification_authors(self.root, source)
        actions = [
            {"kind": "clarification", "id": identifier, "clarification_revision": answer["clarification_revision"]},
            {"kind": "promotion", "card_id": project, "entry_id": old["brief"]["entryId"], "sources": [self.ref]},
            {"kind": "promotion", "card_id": self.scent, "entry_id": parent["events"][0]["entryId"]},
            {"kind": "copy", "card_id": project, "entry_id": old["events"][0]["entryId"], "source_entry_id": ids[1]},
        ]
        data = {"actions": [{**a, "reason": "Проверено по журналу клиента."} for a in actions]}
        paths = [state_store.state_path(self.root, kind, key) for kind, key in
                 (("project", project), ("direction", self.scent), ("receipt", source))]
        paths.extend(self.root / row["path"] for row in (old, parent, result["source"]))
        paths.append(self.root / result["processedPath"])
        originals = [p.read_bytes() for p in paths]
        preview = vault.history_operation(self.root, {"action": "history_preview", **data})
        self.assertTrue(preview["applicable"], preview)
        self.assertEqual([p.read_bytes() for p in paths], originals)
        command = {"action": "history_apply", "request_id": "attribution", "revision": preview["revision"], **data}
        receipt = vault.history_operation(self.root, command)
        self.assertEqual(vault.history_operation(self.root, command), receipt)
        self.assert_protected(project)
        self.assertEqual(intake.clarification_authors(self.root, source)[0]["author"], "ai")
        self.assertEqual(self.batch.apply(plan), result)
        undone = vault.history_operation(self.root, {"action": "history_undo", "request_id": "attribution",
                                                    "revision": receipt["revision"]})
        self.assertEqual(undone["status"], "undone")
        self.assertEqual([p.read_bytes() for p in paths], originals)
        self.assertEqual(intake.clarification_authors(self.root, source), [answer])

    def test_shared_summary_scoped_to_displayed_page_without_personal_or_stale_facts(self):
        person = {"name": "Ада", "new": True}
        for index, direction in enumerate((self.it, self.home, self.scent, self.it, self.home)):
            text = "Закрытая пометка" if index == 4 else f"Факт {index} " + "д" * 150
            result = self.submit(str(index), text, {
                "person": person, "kind": "person", "line": 1, "quote": text,
                "visibility": "personal" if index == 4 else "shared", "direction": direction,
                "rule_revision": self.rules[direction], "fact_kind": "role",
            })
            person = {"id": result["applied"][0]["person"]}
        people = People(self.root)
        card = people.detail(person["id"])
        self.assertEqual(len(card["facts"]), 4)
        self.assertEqual(len(card["sharedSummary"]), 3)
        self.assertTrue(all(len(item["text"]) <= 120 for item in card["sharedSummary"]))
        self.assertLess(json_utf8_bytes(card["sharedSummary"]), 1300)
        self.assertNotIn("Закрытая пометка", str(card))
        self.assertEqual(card["sharedSummary"], people.detail(person["id"], personal=True)["sharedSummary"])
        self.assertEqual(len(people.candidates()), 1)
        people.correct({"id": person["id"], "factId": card["sharedSummary"][0]["factId"],
                        "revision": card["revision"], "text": "Обновление."})
        self.assertEqual(people.detail(person["id"])["sharedSummary"][0]["text"], "Обновление.")
        for direction in self.rules:
            page = tool_people_read(self.root, {"action": "show", "id": person["id"],
                                                "direction": direction, "limit": 1})
            self.assertEqual(len(page["sharedSummary"]), 1)
            self.assertEqual(page["sharedSummary"][0]["factId"], page["facts"][0]["id"])
            self.assertEqual(page["sharedSummary"][0]["direction"], direction)
            self.assertNotIn("Закрытая пометка", str(page))
            self.assertLess(json_utf8_bytes(page), 3000)
