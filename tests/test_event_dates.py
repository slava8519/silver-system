"""Source-backed Inbox dates, diagnostic coverage and safe correction of live entries."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from second_brain.core import state_store, storage
from second_brain.inbox import api as inbox
from second_brain.interfaces.mcp.mcp_compact import compact_period_events, compact_project_updates
from second_brain.projects import api as projects
from second_brain.vault import api as vault


class EventDateTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name))
        self.batch = inbox.Batch(self.root)
        self.direction = storage.read_record(storage.create(self.root, "direction", "ИТ"))["id"]
        self.other = storage.read_record(storage.create(self.root, "direction", "Личное"))["id"]
        self.perfume = storage.read_record(storage.create(self.root, "direction", "Парфюмерия"))["id"]
        self.project_path = storage.create(self.root, "project", "Запуск", direction=self.direction)
        self.project = storage.read_record(self.project_path)["id"]
        self.day = "2026-04-15"
        self.header = "Синк 15 апреля 2026 г."
        self.fact = "Согласовали состав проверки"
        self.date_ref = {"line": 1, "quote": self.header}

    def action(self, *, number=2, quote=None, card=None, **options):
        record = projects.read_updates(self.root, card or self.project)
        kind = record["type"]
        return {"kind": kind + "_event", "line": number, "quote": quote or self.fact,
                "direction": self.direction if kind == "project" else card,
                **({"project": record["id"]} if kind == "project" else {}),
                "expected_revision": record["revision"], "rule_revision": None, **options}

    def apply_file(self, name, content, *actions):
        relative = f"Inbox/{name}.md"
        (self.root / relative).write_text(content, encoding="utf-8")
        item = next(i for i in self.batch.pending() if i["path"] == relative)
        return self.batch.apply({"path": relative, "revision": item["revision"],
                                 "default_context": True, "actions": list(actions)})

    def test_multi_line_source_for_both_intake_modes_and_two_facts_on_one_line(self):
        targets = [{"kind": "project", "id": self.project}]
        content = self.header + "\n" + self.fact
        result = self.apply_file(
            "Общий", content,
            self.action(date=self.day, sources=[self.date_ref], targets=targets, fact_key="scope"),
            self.action(date=self.day, sources=[self.date_ref], fact_key="check", text="Утвердили проверку"),
        )
        self.assertEqual(len(result["applied"]), 2, result)
        self.assertEqual(len({r["eventId"] for r in result["applied"]}), 2)
        for row in result["applied"]:
            self.assertEqual(row["dateSourceIndex"], 1)
            self.assertEqual(row["dateBasis"], "additional")
        self.assertEqual(projects.read_updates(self.root, self.project)["total"], 2)

        relative = "Inbox/Окна.md"
        next_fact = "Согласовали состав второй группы"
        text = "\n".join([self.header] + [f"Строка {n}" for n in range(2, 11)] + [next_fact])
        (self.root / relative).write_text(text, encoding="utf-8")
        first = inbox.prepare_chunk(self.root, path=relative, window_size=10, overlap=0)
        inbox.apply_chunk(self.root, chunk_id=first["chunkId"], actions=[], default_context=True)
        last = inbox.prepare_chunk(self.root, path=relative, window_size=10, overlap=0)
        self.assertGreater(last["file"]["window"]["start"], 1)
        result = inbox.apply_chunk(self.root, chunk_id=last["chunkId"], actions=[{
            "kind": "direction_event", "target": self.direction, "line": 11, "anchor": "Согласовали состав",
            "sources": [self.date_ref], "date": self.day, "fact_key": "scope", "targets": targets,
        }])
        self.assertEqual(result["appliedCount"], 1, result)
        event = projects.read_updates(self.root, self.direction)["events"][0]
        self.assertEqual(event["date"], self.day)
        self.assertEqual([s["line"] for s in event["sources"]], [11, 1])
        for _, jobs, _, _ in self.batch.receipts():
            actions = [a for job in jobs.values() for a in job["actions"] if a.get("fact_key") == "scope"]
            self.assertEqual([a["targets"] for a in actions], [targets])
        period = projects.period_events(self.root, direction=self.direction, start=self.day, end=self.day)
        # Two earlier decisions, then one new decision on the direction and its explicit project target.
        self.assertEqual(period["total"], 4)
        related = [i["recordId"] for i in period["items"] if i["text"] == next_fact]
        self.assertCountEqual(related, [self.project, self.direction])
        self.assertEqual(period["coverage"]["undatedEvents"], 0)

    def test_identical_observations_on_different_original_lines_keep_their_coordinates(self):
        quote = f"{self.day}. Выдан образец."
        first, second = [self.action(number=line, quote=quote, date=self.day) for line in (1, 2)]
        receipt = self.apply_file("Наблюдения", quote + "\n" + quote, first, second)
        self.assertEqual(receipt["sync"]["facts"], 2)
        self.assertEqual(receipt["sync"]["needsReview"], 0)
        events = projects.read_updates(self.root, self.project)["events"]
        self.assertCountEqual([event["sources"][0]["line"] for event in events], [1, 2])

    def test_partial_or_mismatched_date_is_not_inferred(self):
        for i, (heading, quote, day) in enumerate([
            ("Синк 15.04", "15.04", self.day),
            (self.header, "16 апреля 2026", self.day),
            (self.header, self.header, "2026-04-16"),
        ]):
            result = self.apply_file(f"Разбор {i}", f"{heading}\n{self.fact} {i}",
                                     self.action(date=day, sources=[{"line": 1, "quote": quote}]))
            self.assertEqual(result["applied"], [])
            self.assertEqual(len(result["triage"]), 1)
        self.assertEqual(projects.read_updates(self.root, self.project)["total"], 0)

    def test_secondary_material_restricted_to_card_scope_and_shared_quote(self):
        earlier = self.apply_file("Встреча", self.header, self.action(number=1, quote=self.header, date=self.day))
        ref = {**self.date_ref, "source_id": earlier["source"]["id"]}
        good = self.apply_file("Решение", self.fact, self.action(number=1, date=self.day, sources=[ref]))
        self.assertEqual(good["applied"][0]["date"], self.day)
        bad = self.apply_file("Другое", self.fact + " дома",
                              self.action(number=1, card=self.other, date=self.day, sources=[ref]))
        self.assertEqual(bad["applied"], [])
        self.assertEqual(projects.read_updates(self.root, self.other)["total"], 0)
        self.assertEqual(len(bad["triage"]), 1)

    def test_owner_note_and_shared_original_work_for_new_and_existing_events(self):
        def note(area, title):
            path = storage.create(self.root, "note", title, self.header, direction=area)
            data = storage.read_record(path)
            return {"path": path.relative_to(self.root).as_posix(), "id": data["id"],
                    "line": data["body_start"], "quote": self.header}

        supported = note(self.direction, "Уточнение встречи")
        other = note(self.other, "Другая встреча")
        original = self.apply_file("Новый протокол", self.header + "\n" + self.fact,
                                   self.action(date=self.day, sources=[self.date_ref, supported]))
        self.assertEqual(original["applied"][0]["dateBasis"], "additional")
        self.assertEqual(len(projects.read_updates(self.root, self.project)["events"][0]["sources"]), 3)
        partial = "Синк 15.04\nРешение принято"
        self.apply_file("Без года", partial, self.action(quote="Решение принято"))
        current = projects.read_updates(self.root, self.project)
        event = next(row for row in current["events"] if not row["date"])
        change = (self.root, self.project, event["entryId"], self.day)
        for invalid in [other, {**supported, "id": other["id"]}, {**supported, "line": 1},
                        {**self.date_ref, "source_id": "not-an-original"}]:
            with self.assertRaises(ValueError):
                projects.set_event_date(*change, [invalid], current["revision"])
        cited = {**self.date_ref, "source_id": original["source"]["id"]}
        projects.set_event_date(*change, [supported, cited], current["revision"])
        fixed = next(row for row in projects.read_updates(self.root, self.project)["events"]
                     if row["entryId"] == event["entryId"])
        self.assertEqual(fixed["date"], self.day)
        self.assertEqual(fixed["sources"][0], event["sources"][0])
        self.assertEqual([s["id"] for s in fixed["sources"][1:]], [supported["id"], cited["source_id"]])

    def test_primary_on_mixed_line_and_personal_evidence_in_the_live_batch(self):
        rule = self.batch.routing.set_rule(self.direction, "Проверять видимость.", ["event"], ["shared", "personal"])
        private = dict(kind="person", fact_kind="observation", visibility="personal", direction=self.direction,
                       rule_revision=rule["revision"], person={"name": "Ира", "new": True}, **self.date_ref)
        event = self.action(rule_revision=rule["revision"], date=self.day, sources=[self.date_ref])
        blocked = self.apply_file("До личной записи", self.header + "\n" + self.fact, event, private)
        self.assertEqual([item["kind"] for item in blocked["applied"]], ["person"])
        self.assertEqual(len(blocked["triage"]), 1)
        self.assertNotIn(self.header, blocked["triage"][0]["reason"])
        other = dict(private, person={"name": "Анна", "new": True})
        mixed = self.fact + ". " + self.header
        split = self.action(number=1, rule_revision=rule["revision"])
        result = self.apply_file("Общая фраза", mixed, other, split)
        self.assertEqual(result["triage"], [])
        row, = projects.read_updates(self.root, self.project)["events"]
        self.assertEqual(row["sources"][0]["quote"], self.fact)
        self.assertNotIn(self.header, str(row))
        copied = dict(split, quote=mixed, expected_revision=projects.read_updates(self.root, self.project)["revision"])
        rejected = self.apply_file("Наложение", mixed + "!", copied, dict(other, person={"name": "Оля", "new": True}))
        self.assertEqual([item["kind"] for item in rejected["applied"]], ["person"])
        self.assertEqual(projects.read_updates(self.root, self.project)["total"], 1)

    def test_personal_and_omitted_context_in_previous_chunk_cannot_date_an_event(self):
        for i, decision in enumerate((dict(line=1, personal=True), dict(lines=[1], visibility="personal"),
                                      dict(line=1, skip=True), dict(lines=[1], skip=True))):
            with self.subTest(decision=decision):
                relative = f"Inbox/Проверка {i}.md"
                lines = [self.header] + [f"Строка {i} {n}" for n in range(2, 11)] + [self.fact]
                (self.root / relative).write_text("\n".join(lines), encoding="utf-8")
                first = inbox.prepare_chunk(self.root, path=relative, window_size=10, overlap=0)
                inbox.apply_chunk(self.root, chunk_id=first["chunkId"], default_context=True,
                                  actions=[dict(kind="context", **decision)])
                last = inbox.prepare_chunk(self.root, path=relative, window_size=10, overlap=0)
                action = dict(kind="direction_event", target=self.direction, line=11, date=self.day,
                              anchor=self.fact, sources=[self.date_ref])
                blocked = inbox.apply_chunk(self.root, chunk_id=last["chunkId"], actions=[action])
                self.assertEqual((blocked["appliedCount"], blocked["triageCount"]), (0, 1))
                self.assertNotIn(self.header, str(blocked["triage"]))
        self.assertEqual(projects.read_updates(self.root, self.direction)["total"], 0)

    def test_correction_context_and_same_as_share_the_same_exclusion(self):
        hidden = dict(kind="context", skip=True, **self.date_ref)
        secondary = "Проверки начались."
        original = self.apply_file("С пропуском", "\n".join((self.header, self.fact, secondary)),
                                   hidden, self.action(), dict(kind="context", line=3, quote=secondary))
        card = projects.read_updates(self.root, self.project)
        entry = card["events"][0]["entryId"]
        source = original["source"]["id"]
        corrections = [
            dict(kind="date", card_id=self.project, entry_id=entry,
                 sources=[dict(self.date_ref, path=original["source"]["path"])]),
            dict(kind="context", line=3, quote=secondary, source_id=source, direction=self.direction,
                 targets=[dict(kind="direction", id=self.direction)], sources=[dict(self.date_ref, source_id=source)]),
        ]
        for item in corrections:
            preview = vault.history_operation(self.root, dict(action="history_preview",
                actions=[dict(item, date=self.day, reason="Сверяем основание.")]))
            self.assertFalse(preview["applicable"], preview)
            self.assertIn("пропущенную", preview["items"][0]["conflict"])
        corroborate = self.action(kind="context", sources=[self.date_ref], same_as={
            "source_id": source, "event_id": original["applied"][0]["eventId"]})
        attempted = self.apply_file("Подтверждение", self.header + "\n" + self.fact,
                                    dict(kind="context", personal=True, **self.date_ref), corroborate)
        self.assertEqual(attempted["sync"]["items"][0]["status"], "needs_review")
        self.assertIn("Личную", attempted["sync"]["items"][0]["reason"])
        self.assertEqual(projects.read_updates(self.root, self.project), card)

    def test_future_window_and_private_person_import_are_not_sources(self):
        relative = "Inbox/Будущее окно.md"
        lines = [self.fact] + [f"Строка {n}" for n in range(2, 11)] + [self.header]
        (self.root / relative).write_text("\n".join(lines), encoding="utf-8")
        first = inbox.prepare_chunk(self.root, path=relative, window_size=10, overlap=0)
        action = dict(kind="direction_event", target=self.direction, line=1, date=self.day,
                      anchor=self.fact, sources=[dict(self.date_ref, line=11)])
        blocked = inbox.apply_chunk(self.root, chunk_id=first["chunkId"], actions=[action], default_context=True)
        self.assertEqual((blocked["appliedCount"], blocked["triageCount"]), (0, 1))
        captured = inbox.Capture(self.root).save_text(self.header + "\n" + self.fact, "Отдельная запись")
        incoming = dict(path=captured["path"], revision=captured["revision"])
        self.batch.inbox.process(dict(incoming, remaining="queue", person={"name": "Ира", "new": True},
            facts=[dict(kind="observation", direction=self.direction, visibility="personal", line=1, text=self.header)]))
        result = self.batch.apply(dict(incoming, actions=[self.action(date=self.day, sources=[self.date_ref])]))
        self.assertEqual(result["applied"], [])
        self.assertEqual(len(result["triage"]), 1)
        self.assertNotIn(self.header, str(result["triage"]))

    def test_deferred_line_requires_completed_decision_before_date_recovery(self):
        original = self.apply_file("На сверку", self.header + "\n" + self.fact, self.action(),
                                   dict(kind="triage", reason="Что означает заголовок?", **self.date_ref))
        question, = original["triage"]
        card = projects.read_updates(self.root, self.project)
        inputs = (self.root, self.project, card["events"][0]["entryId"], self.day, [self.date_ref], card["revision"])
        with self.assertRaises(storage.ConflictError):
            projects.set_event_date(*inputs)
        owner = self.batch.resolve(question["id"], "Общий заголовок встречи.")
        with self.assertRaises(storage.ConflictError):
            projects.set_event_date(*inputs)
        self.batch.apply(dict(path=original["path"], revision=original["revision"], triage_id=question["id"],
                              clarification_revision=owner["clarification_revision"],
                              actions=[dict(kind="context", **self.date_ref)]))
        self.assertTrue(projects.set_event_date(*inputs)["changed"])

    def test_exact_citation_does_not_consume_the_rest_of_an_unclassified_line(self):
        source = inbox.Capture(self.root).save_text(self.header + " Другая тема.\n" + self.fact, "Заголовок")
        event = self.action(date=self.day, sources=[self.date_ref])
        result = self.batch.apply(dict(path=source["path"], revision=source["revision"], actions=[event]))
        self.assertEqual([s["line"] for s in result["triage"]], [1])
        self.assertEqual(result["applied"][0]["date"], self.day)
        row, = projects.read_updates(self.root, self.project)["events"]
        self.assertNotIn("Другая тема", str(row))

    def test_repair_keeps_id_text_sources_attribution_order_and_receipt(self):
        old = self.apply_file("Давняя встреча", self.header + "\n" + self.fact, self.action())
        self.assertEqual(old["applied"][0]["dateReason"], "no_confirmed_date")
        self.apply_file("Следующая", "Другое событие", self.action(number=1, quote="Другое событие"))
        first = projects.read_updates(self.root, self.project)
        before = first["events"][1]
        card = self.project_path.read_bytes()
        markers = state_store.read_state(self.root, "project", self.project)["appliedInboxEvents"]
        sources = [{**self.date_ref, "path": old["source"]["path"]}]
        fixed = projects.set_event_date(self.root, self.project, before["entryId"], self.day, sources, first["revision"])
        self.assertTrue(fixed["changed"])
        self.assertEqual(markers, state_store.read_state(self.root, "project", self.project)["appliedInboxEvents"])
        after = projects.read_updates(self.root, self.project)
        self.assertEqual(after["revision"], fixed["revision"])
        row = after["events"][0]
        self.assertEqual([row[k] for k in ("text", "entryId", "updated", "author", "line", "manual")],
                         [before[k] for k in ("text", "entryId", "updated", "author", "line", "manual")])
        self.assertEqual(row["sources"][0], before["sources"][0])
        self.assertTrue(all(s["available"] for s in row["sources"]))
        self.assertEqual(after["total"], 2)
        lines = self.project_path.read_bytes().splitlines()
        diff = [i for i, (a, b) in enumerate(zip(card.splitlines(), lines)) if a != b]
        self.assertEqual(diff, [before["line"]])
        self.assertEqual(len(lines), len(card.splitlines()))
        with self.assertRaises(storage.ConflictError):
            projects.set_event_date(self.root, self.project, before["entryId"], self.day, sources, first["revision"])
        repeated = projects.set_event_date(self.root, self.project, row["entryId"], self.day, sources, after["revision"])
        self.assertFalse(repeated["changed"])
        self.assertEqual(after["revision"], repeated["revision"])
        with storage.write_lock(self.root):
            for _ in range(2):
                refreshed = projects.refresh_projects(self.root)
                self.assertEqual(refreshed["issues"], [])
                self.assertEqual(refreshed["eventsAdded"], 0)
        rows = projects.read_updates(self.root, self.project)["events"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["entryId"], before["entryId"])
        self.assertEqual(rows[0]["date"], self.day)
        self.assertEqual(rows[0]["sources"], row["sources"])

    def test_protects_manual_edits_invalid_sources_and_conflicting_revisions(self):
        old = self.apply_file("Протокол", self.header + "\n" + self.fact, self.action())
        card = projects.read_updates(self.root, self.project)
        eid = card["events"][0]["entryId"]
        source = {**self.date_ref, "path": old["source"]["path"]}
        for ref in ({**source, "quote": "Вчера"}, {**source, "line": 2}):
            with self.assertRaises(ValueError):
                projects.set_event_date(self.root, self.project, eid, self.day, [ref], card["revision"])
        self.assertEqual(card["revision"], projects.read_updates(self.root, self.project)["revision"])
        self.project_path.write_text(self.project_path.read_text().replace(self.fact, self.fact + " вручную"))
        current = projects.read_updates(self.root, self.project)
        for revision in (card["revision"], current["revision"]):
            with self.assertRaises(storage.ConflictError):
                projects.set_event_date(self.root, self.project, eid, self.day, [source], revision)
        self.assertEqual(current, projects.read_updates(self.root, self.project))

    def test_diagnostics_scope_paging_and_arrivals_are_not_events(self):
        lines = [f"Наблюдение {n}" for n in range(7)]
        self.apply_file("Ожидания", "\n".join(lines), *[
            self.action(number=i, quote=line, card=self.perfume) for i, line in enumerate(lines, 1)])
        self.apply_file("Сосед", self.fact, self.action(number=1, card=self.other))
        for query in (
            lambda **kw: projects.period_events(self.root, direction=self.perfume, **kw),
            lambda **kw: projects.read_updates(self.root, self.perfume, **kw),
        ):
            page = query(start=self.day, end=self.day, limit=10)
            self.assertEqual(page["total"], 0)
            self.assertEqual(page["coverage"]["undatedEvents"], 7)
            self.assertEqual(page["coverage"]["dateBasis"], "event")
            self.assertEqual(page["undated"]["nextOffset"], 5)
            next_page = query(start=self.day, end=self.day, limit=10, offset=page["undated"]["nextOffset"])
            rows = page["undated"]["items"] + next_page["undated"]["items"]
            self.assertEqual(len({r["entryId"] for r in rows}), 7)
            self.assertTrue(all(r["recordId"] == self.perfume for r in rows))
        payload = compact_project_updates(projects.read_updates(self.root, self.perfume))
        self.assertIsNone(payload["events"][0]["date"])
        self.assertTrue(payload["events"][0]["updated"])
        self.assertEqual(payload["coverage"]["undatedEvents"], 7)

    def test_compact_attribution_and_period_preserve_date(self):
        row = {"field": "event", "date": self.day, "author": "ai", "manual": False, "protected": True,
               "acceptedByOwner": True, "provenance": {"executedBy": "ai"}}
        payload = compact_project_updates({"events": [row]})
        period = compact_period_events({"groups": [{"events": [row]}]})
        self.assertEqual(payload["events"][0], row)
        for key in ("date", "author", "manual", "protected", "provenance", "acceptedByOwner"):
            self.assertEqual(period["groups"][0]["events"][0][key], row[key])

    def test_archive_coverage_is_unknown_if_a_part_is_missing(self):
        for n in range(8):
            card = projects.read_updates(self.root, self.project)
            projects.write_update(self.root, self.project, field="event", text=f"Событие {n}",
                                  revision=card["revision"], actor="manual", date=f"2025-01-0{n + 1}")
        preview = vault.rotate(self.root, self.project, as_of="2026-04-15")
        rotated = vault.rotate(self.root, self.project, as_of="2026-04-15", apply=preview["revision"])
        (self.root / rotated["archives"][0]["path"]).unlink()
        for result in (projects.period_events(self.root, start="2025-01-01", end=self.day),
                       projects.read_updates(self.root, self.project, start="2025-01-01", end=self.day)):
            self.assertIsNone(result["coverage"]["undatedEvents"])
            self.assertFalse(result["coverage"]["undatedComplete"])
            self.assertEqual(result["coverage"]["unreadableEventStreams"], 1)
