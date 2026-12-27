"""Lossless decomposition of reviewed Inbox decisions at the MCP boundary."""

from __future__ import annotations

from typing import Any, Callable

from second_brain.core import storage
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Planning

if __package__:
    from .mcp_server_fixture import MCPServerFixture
else:
    from mcp_server_fixture import MCPServerFixture


Row = dict[str, Any]


class EventSplitTests(MCPServerFixture):
    header = "Встреча 01.01.27"
    first = "Вчера согласовали объём."
    second = "Подготовили стенд."
    extra = "Последняя проверка 30.12.26."
    summary = "Согласовали объём и подготовили стенд."
    day = "2026-12-31"
    basis = dict(expression="вчера", source=0, anchor="01.01.27", anchor_source=1, relation="before")

    def setUp(self) -> None:
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call: Callable[..., Row] = self._call_helper(server)
        self.directions = [storage.read_record(storage.create(self.root, "direction", title))["id"]
                           for title in ("ИТ-проекты", "Личная жизнь", "Парфюмерия")]
        self.origin = self.direction = self.directions[0]
        self.serial = 0

    def card(self) -> Row:
        return self.call("project_updates", dict(action="read", id=self.origin, compact=False, limit=100))

    def events(self) -> dict[str, Row]:
        return {r["entryId"]: r for r in self.card()["events"]}

    def incoming(
        self, *, quote: str | None = None, excerpt: str | None = None, text: str | None = None,
        extra: Row | None = None, mixed: list[Row] | None = None, **fields: Any,
    ) -> str:
        self.serial += 1
        full = quote or f"{self.first} {self.second}"
        unique = f"Материал {self.serial}"
        item = self.call("inbox_manage", dict(action="capture_text", title=unique,
                                              text=f"{self.header}\n{full}\n{self.extra}\n{unique}"))
        if fields.get("reported_on") == "2027-01-01" and "reported_basis" not in fields:
            fields["reported_basis"] = dict(expression="01.01.27", source=1)
        action = dict(kind="direction_event", line=2, quote=excerpt or full, direction=self.direction,
                      rule_revision=None, expected_revision=self.card()["revision"], text=text or self.summary, **fields)
        if self.origin != self.direction:
            action.update(kind="project_event", project=self.origin)
        actions = [dict(kind="context", line=1, quote=self.header), action, *(mixed or []),
                   dict(dict(kind="context", line=3, quote=self.extra), **(extra or {})),
                   dict(kind="context", line=4, quote=unique)]
        result = self.call("inbox_manage", dict(action="apply", path=item["path"], revision=item["revision"],
                                                actions=actions))
        self.assertTrue(result["applied"], result)
        return str(result["source"]["id"])

    def split(self) -> Row:
        parent, = [e for e in self.events().values() if e["text"] == self.summary]
        parts = [
            dict(fact_key="scope", quote=self.first, text="Согласовали объём.", date=self.day, date_basis=self.basis,
                 sources=[dict(line=1, quote=self.header)]),
            dict(fact_key="stand", quote=self.second, text=self.second),
        ]
        return dict(kind="split", card_id=self.origin, entry_id=parent["entryId"], parts=parts,
                    reason="Разные факты в одной записи.")

    def preview(self, *actions: Row) -> Row:
        return self.call("inbox_read", dict(action="history_preview", actions=list(actions)))

    def apply(self, key: str, *actions: Row) -> Row:
        pre = self.preview(*actions)
        self.assertTrue(pre["applicable"], pre)
        payload = dict(action="history_apply", revision=pre["revision"], actions=list(actions), request_id=key)
        result = self.call("inbox_manage", payload)
        self.assertEqual(self.call("inbox_manage", payload), result)
        return result

    def test_split_three_directions_preserves_original_links_reported_date_and_undo(self) -> None:
        for i, direction in enumerate(self.directions):
            self.direction = self.origin = direction
            if i == 0:
                project = storage.create(self.root, "project", "Запуск", direction=direction)
                self.origin = storage.read_record(project)["id"]
            self.incoming(excerpt=self.first, reported_on="2027-01-01", sources=[dict(line=1, quote=self.header)])
            before = self.card()
            parent, = before["events"]
            split = self.split()
            pre = self.preview(split)
            self.assertTrue(pre["applicable"], pre)
            self.assertEqual(self.card(), before)
            ids = [p["entryId"] for p in pre["items"][0]["parts"]]
            request = f"split-{i}"
            saved = self.apply(request, split)
            events = self.events()
            self.assertEqual(len(events), 3)
            original = events[parent["entryId"]]
            self.assertEqual(original["splitParts"], ids)
            for key in ("entryId", "text", "author", "sources", "reportedOn", "reportedEvidence", "date"):
                self.assertEqual(original[key], parent[key])
            first, second = [events[key] for key in ids]
            self.assertEqual((first["date"], first["dateEvidence"], second["date"]), (self.day, self.basis, None))
            for part, key, quote in ((first, "scope", self.first), (second, "stand", self.second)):
                self.assertEqual((part["splitFrom"], part["splitKey"]), (parent["entryId"], key))
                self.assertEqual(part["author"], parent["author"])
                self.assertEqual(part["reportedOn"], "2027-01-01")
                self.assertEqual(part["reportedEvidence"], dict(expression="01.01.27", source=1))
                self.assertEqual([r["quote"] for r in part["sources"]], [quote, self.header])
            self.assertFalse(self.preview(split)["changed"])
            self.call("inbox_manage", dict(action="history_undo", request_id=request, revision=saved["revision"]))
            self.assertEqual(self.card(), before)

    def test_reuse_verified_entry_from_another_material_without_copying_or_redating(self) -> None:
        original = "Согласовали объём 31.12.26."
        source = self.incoming(quote=original, text="Объём согласован.", date=self.day,
                               date_basis=dict(expression="31.12.26", source=0))
        existing, = self.events().values()
        self.incoming(reported_on="2027-01-01", sources=[dict(line=1, quote=self.header)])
        split = self.split()
        ref = dict(source_id=source, line=2, quote=original)
        join = dict(fact_key="scope", quote=self.first, existing_entry_id=existing["entryId"])
        split["parts"][0] = join
        self.assertFalse(self.preview(split)["applicable"])
        join.update(sources=[dict(ref, quote="Согласовали объём")])
        self.assertFalse(self.preview(split)["applicable"])
        join.update(sources=[ref])
        before = self.card()
        saved = self.apply("already-recorded", split)
        events = self.events()
        self.assertEqual(len(events), 3)
        prior = events[existing["entryId"]]
        for field in ("entryId", "text", "author", "sources", "date", "dateEvidence", "reportedOn"):
            self.assertEqual(prior.get(field), existing.get(field))
        self.assertEqual(prior["splitFrom"], split["entry_id"])
        again = self.preview(split)
        self.assertTrue(again["applicable"], again)
        self.assertFalse(again["changed"])
        self.call("inbox_manage", dict(action="history_undo", request_id="already-recorded", revision=saved["revision"]))
        self.assertEqual(self.card(), before)

    def test_later_proof_updates_single_linked_child_and_replay_stays_safe(self) -> None:
        self.incoming(reported_on="2027-01-01", sources=[dict(line=1, quote=self.header)])
        task = Planning(self.root).create_task("Последняя проверка", direction=self.direction)["id"]
        target = dict(kind="task", id=task, summary="Проверить стенд.")

        def view() -> Row:
            return self.call("plan_read", dict(action="task_show", id=task, compact=False))

        split = self.split()
        part = split["parts"][1]
        part.update(targets=[target])
        self.apply("first-split", split)
        original = self.events()[split["entry_id"]]
        child_id = original["splitParts"][1]
        row, = view()["latest"]
        self.assertEqual((row["date"], row["reportedOn"]), (None, "2027-01-01"))
        self.assertEqual(view()["brief"]["text"], target["summary"])
        day = "2026-12-30"
        correction = dict(kind="date", card_id=self.origin, entry_id=child_id, date=day,
                          date_basis=dict(source=2, expression="30.12.26"),
                          sources=[dict(line=3, quote=self.extra)], reason="Позднее подтверждение датировки.")
        self.apply("date-after-split", correction, split)
        changed, = view()["latest"]
        self.assertEqual((changed["id"], changed["date"], changed["reportedOn"]), (row["id"], day, "2027-01-01"))
        self.assertEqual(self.events()[child_id]["date"], day)
        self.assertEqual(self.events()[split["entry_id"]], original)
        pre = self.preview(split)
        self.assertTrue(pre["applicable"], pre)
        self.assertFalse(pre["changed"], pre)
        self.assertEqual(pre["items"][0]["parts"][1]["date"], day)
        self.assertEqual(len(self.events()), 3)

    def test_reviewed_context_date_preserved_in_scoped_reports(self) -> None:
        self.incoming(date=self.day, date_basis=self.basis, sources=[dict(line=1, quote=self.header)])
        split = self.split()
        first, second = split["parts"]
        second.update(line=3, quote=self.extra, text="Провели проверку.", date="2026-12-30",
                      date_basis=dict(expression="30.12.26", source=0))
        invalid = dict(fact_key="scope", quote=self.first, text=first["text"])
        self.assertFalse(self.preview(dict(split, parts=[invalid, second]))["applicable"])
        self.apply("with-context", split)
        recent = self.call("project_updates", dict(action="read", id=self.origin, compact=False,
                                                   start="2026-12-30", end=self.day))
        self.assertEqual({e["text"] for e in recent["events"]}, {first["text"], second["text"]})
        report = self.call("report_read", dict(action="period_events", start="2026-12-30", end=self.day))
        self.assertEqual(sum(len(g["events"]) for g in report["groups"]), 2)
        self.assertNotIn(self.summary, str(report))

    def test_protected_neighboring_context_cannot_supply_a_new_part(self) -> None:
        decisions: list[Row] = [dict(personal=True), dict(skip=True), dict(kind="triage", reason="Что это?")]
        for i, decision in enumerate(decisions):
            self.direction = self.origin = self.directions[i]
            self.incoming(extra=decision)
            before = self.card()
            split = self.split()
            split["parts"][1].update(line=3, quote=self.extra)
            self.assertFalse(self.preview(split)["applicable"])
            self.assertEqual(self.card(), before)

    def test_other_decision_on_the_same_line_is_never_reclassified(self) -> None:
        other = self.directions[1]
        decision = dict(kind="direction_event", line=2, quote=self.second, direction=other,
                        rule_revision=None, expected_revision=self.call(
                            "project_updates", dict(action="read", id=other))["revision"])
        self.incoming(excerpt=self.first, mixed=[decision])
        split = self.split()
        before = self.card()
        pre = self.preview(split)
        self.assertFalse(pre["applicable"])
        self.assertIn("другим решением", pre["items"][0]["conflict"])
        self.assertEqual(self.card(), before)

    def test_bad_evidence_duplicate_parts_conflicting_targets_and_permissions(self) -> None:
        self.incoming(reported_on="2027-01-01", sources=[dict(line=1, quote=self.header)])
        split = self.split()
        first, second = split["parts"]
        before = self.card()
        change: Row
        for change in (
            dict(quote="Чужой факт."), dict(quote=first["quote"]), dict(text=first["text"]),
            dict(fact_key=first["fact_key"]), dict(fact_key=[]), dict(line=True),
            dict(date="2027-01-01"), dict(reported_on=self.day, sources=[dict(line=1, quote=self.header)]),
            dict(targets=[False]), dict(targets=[dict(id="missing", kind="task")]),
        ):
            action = dict(split, parts=[first, dict(second, **change)])
            pre = self.preview(action)
            self.assertFalse(pre["applicable"], change)
            self.assertTrue(pre["items"][0]["conflict"])
            self.call("inbox_manage", dict(action="history_apply", revision=pre["revision"],
                                           actions=[action], request_id="invalid"), expect_error=True)
        self.assertEqual(self.card(), before)
        self.call("inbox_manage", dict(action="save_rule", direction=self.direction,
                                       instructions="Не записывать.", direction_fields=[]))
        self.assertFalse(self.preview(split)["applicable"])
        self.assertEqual(self.card(), before)

    def test_stale_preview_and_replacement_of_existing_split_are_rejected(self) -> None:
        self.incoming()
        split = self.split()
        self.call("inbox_manage", dict(action="history_apply", revision="obsolete",
                                       actions=[split], request_id="stale"), expect_error=True)
        self.apply("correct", split)
        before = self.card()
        first, second = split["parts"]
        self.assertFalse(self.preview(dict(split, parts=[first, dict(second, text="Заменили решение.")]))["applicable"])
        child = self.events()[split["entry_id"]]["splitParts"][0]
        self.assertFalse(self.preview(dict(split, entry_id=child))["applicable"])
        self.assertEqual(self.card(), before)
        path = storage.find_record(self.root, self.origin)
        path.write_text(path.read_text().replace(second["text"], "Ручное уточнение."))
        edited = self.card()
        self.assertFalse(self.preview(split)["applicable"])
        self.assertEqual(self.card(), edited)

    def test_context_and_split_cannot_reclaim_the_same_passage_in_either_order(self) -> None:
        source = self.incoming()
        split = self.split()
        split["parts"][1].update(line=3, quote=self.extra, text="Провели проверку.")
        context = dict(kind="context", source_id=source, direction=self.direction, line=3,
                       quote="Последняя проверка", text="Завершили последнюю проверку.",
                       targets=[dict(kind="direction", id=self.direction)], reason="Отдельная запись.")
        self.assertTrue(self.preview(context)["applicable"])
        for group in ((split, context), (context, split)):
            preview = self.preview(*group)
            self.assertFalse(preview["applicable"], preview)
            self.assertIn("conflict", preview["items"][1])
            self.assertEqual(len(self.events()), 1)
        self.apply("context-protected", split)
        self.assertFalse(self.preview(context)["applicable"])
        self.assertFalse(self.preview(split)["changed"])

    def test_fragment_cannot_claim_a_split_excerpt_or_be_claimed_by_a_later_split(self) -> None:
        source = self.incoming(excerpt=self.first)
        split = self.split()
        other = dict(kind="fragment", source_id=source, direction=self.direction,
                     line=2, quote=self.second, text="Подготовка стенда.", reason="Дополнительный материал.",
                     targets=[dict(kind="direction", id=self.direction)])
        self.assertTrue(self.preview(other)["applicable"])
        for group in ((split, other), (other, split)):
            self.assertFalse(self.preview(*group)["applicable"])
        self.assertEqual(len(self.events()), 1)
        self.apply("split-only", split)
        self.assertFalse(self.preview(other)["applicable"])
        repeated = self.preview(split)
        self.assertTrue(repeated["applicable"], repeated)
        self.assertFalse(repeated["changed"])

    def test_split_cannot_reuse_one_entry_twice_or_claim_overlapping_quotes(self) -> None:
        old = "Подготовили стенд 30.12.26."
        source = self.incoming(quote=old, text="Стенд готов.")
        prior, = self.events().values()
        self.incoming()
        split = self.split()
        one, two = split["parts"]
        overlapping = [one, dict(two, quote="объём. Подготовили стенд.")]
        self.assertFalse(self.preview(dict(split, parts=overlapping))["applicable"])
        existing = dict(existing_entry_id=prior["entryId"], sources=[dict(source_id=source, line=2, quote=old)])
        reused = [dict(existing, quote=p["quote"], fact_key=p["fact_key"]) for p in (one, two)]
        self.assertFalse(self.preview(dict(split, parts=reused))["applicable"])
        self.assertEqual(len(self.events()), 2)
        joined = dict(split, parts=[one, reused[1]])
        self.apply("first-parent", joined)
        self.incoming(text="Другое сообщение о готовности стенда.")
        new_parent, = [e for e in self.events().values() if e["text"].startswith("Другое сообщение")]
        before = self.card()
        self.assertFalse(self.preview(dict(joined, entry_id=new_parent["entryId"]))["applicable"])
        self.assertEqual(self.card(), before)

    def test_denied_linked_project_aborts_all_staged_changes(self) -> None:
        self.incoming()
        project = storage.read_record(storage.create(self.root, "project", "Запуск", direction=self.direction))
        target = dict(kind="project", id=project["id"])
        split = self.split()
        split["parts"][0].update(targets=[target])
        self.assertTrue(self.preview(split)["applicable"])
        self.call("inbox_manage", dict(action="save_rule", direction=self.direction,
                                       instructions="Не записывать в проекты.", project_fields=[]))
        before = self.card()
        blocked = self.preview(split)
        self.assertFalse(blocked["applicable"])
        self.assertIn("разрешения", blocked["items"][0]["conflict"])
        self.assertEqual(self.card(), before)

    def test_archive_roundtrip_keeps_cross_references_and_period_counts(self) -> None:
        self.incoming(date=self.day, date_basis=self.basis, sources=[dict(line=1, quote=self.header)],
                      reported_on="2027-01-01")
        split = self.split()
        split["parts"][1].update(line=3, quote=self.extra, text="Проверили стенд.", date="2026-12-30",
                                 date_basis=dict(expression="30.12.26", source=0))
        self.apply("split-before-archive", split)
        initial = self.events()
        for i in range(1, 6):
            text = f"Проверка 0{i}.02.27."
            self.incoming(quote=text, text=text, date=f"2027-02-0{i}",
                          date_basis=dict(expression=f"0{i}.02.27", source=0))
        params = dict(action="archive_history", id=self.origin, as_of="2027-04-15")
        plan = self.call("project_updates", params)
        result = self.call("project_updates", dict(params, apply=plan["revision"]))
        self.assertEqual(result["moved"], len(initial), result)
        all_events = self.events()
        for entry_id, expected in initial.items():
            archived = all_events[entry_id]
            self.assertIn("archiveId", archived)
            for key in ("text", "date", "dateEvidence", "author", "reportedOn", "reportedEvidence",
                        "splitParts", "splitFrom", "splitKey"):
                self.assertEqual(archived.get(key), expected.get(key), key)
        report = self.call("report_read", dict(action="period_events", start="2026-12-30", end=self.day))
        self.assertEqual(sum(len(g["events"]) for g in report["groups"]), 2)
        self.assertNotIn(self.summary, str(report))
