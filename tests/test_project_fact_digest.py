"""One reviewed occurrence can have distinct effects on multiple project cards."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from second_brain.core import state_store, storage
from second_brain.okr.api import KeyResults
from second_brain.people.api import People
from second_brain.planning.api import Cycles, Planning
from second_brain.projects.api import period_events, read_updates, write_update
from second_brain.reports.weekly_evidence import build_weekly_evidence

if __package__:
    from .stage3_analytics_fixture import Stage3AnalyticsFixture
else:
    from stage3_analytics_fixture import Stage3AnalyticsFixture


class ProjectFactDigestTests(Stage3AnalyticsFixture):
    day = "2026-01-01"
    reported = "2026-01-02"
    texts = ("Обновить план выпуска.", "Перенести повторную проверку.")

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(self.mcp.close)

    def projects(self, direction: str) -> list[str]:
        area = storage.read_record(storage.find_record(self.root, direction))["title"]
        return [storage.read_record(storage.create(self.root, "project", f"{title} {area}", direction=direction))["id"]
                for title in ("Проверки", "Выпуск")]

    def project_fragment(self, direction: str, *, reverse: bool = False) -> tuple[list[str], str, str]:
        projects = self.projects(direction)
        names = [storage.read_record(storage.find_record(self.root, pid))["title"] for pid in projects]
        header, other = "Протокол 02.01.2026", "Обсудили риски."
        quote = f"{self.day}. Выбран новый срок для «{names[0]}» и «{names[1]}»."
        raw = f"{header}\n{other} {quote}"
        saved = self._mcp("inbox_manage", dict(action="capture_text", title="Протокол", text=raw))
        actions = [
            dict(kind="context", line=1, quote=header),
            dict(kind="direction_event", direction=direction, line=2, quote=other, rule_revision=None,
                 expected_revision=read_updates(self.root, direction)["revision"]),
        ]
        receipt = self._mcp("inbox_manage", dict(action="apply", path=saved["path"], revision=saved["revision"],
                                                  actions=actions))
        targets = [dict(kind="project", id=pid, text=text, project_quote=name,
                        revision=read_updates(self.root, pid)["revision"]) for pid, text, name in zip(projects, self.texts, names)]
        source_id = receipt["source"]["id"]
        correction = [dict(kind="fragment", direction=direction, source_id=source_id, line=2, quote=quote,
                           reported_on=self.reported, sources=[dict(line=1, quote=header)], date=self.day,
                           reason="Решение касается обеих работ.", targets=targets[::-1] if reverse else targets)]
        preview = self._mcp("inbox_read", dict(action="history_preview", actions=correction))
        self.assertTrue(preview["applicable"], preview)
        args = dict(action="history_apply", revision=preview["revision"], request_id=source_id, actions=correction)
        result = self._mcp("inbox_manage", args)
        self.assertEqual(self._mcp("inbox_manage", args), result)
        return projects, result["items"][0]["factId"], source_id

    def period(self, day: str, **filters: Any) -> dict[str, Any]:
        return self._mcp("report_read", dict(action="period_events", start=day, end=day,
                                             include_directions=False, **filters))

    def test_inbox_origin_and_linked_project_across_directions_respect_the_read_filter(self) -> None:
        origin = storage.create(self.root, "project", "Alpha", direction=self.dir_it)
        destination = storage.create(self.root, "project", "Beta", direction=self.dir_perfume)
        with destination.open("a", encoding="utf-8") as file:
            file.write("\n## Related projects\n\n- [Alpha](Alpha.md)\n")
        first, second = [storage.read_record(path)["id"] for path in (origin, destination)]
        quote = f"{self.day}. Alpha и Beta согласовали дату."
        item = self._mcp("inbox_manage", dict(action="capture_text", title="Протокол", text=quote))
        target = dict(kind="project", id=second, text=self.texts[1], project_quote="Beta",
                      revision=read_updates(self.root, second)["revision"])
        event = dict(kind="project_event", direction=self.dir_it, project=first, line=1, date=self.day, quote=quote,
                     text=self.texts[0], rule_revision=None, expected_revision=read_updates(self.root, first)["revision"],
                     targets=[target])
        receipt = self._mcp("inbox_manage", dict(action="apply", path=item["path"], revision=item["revision"],
                                                  actions=[event]))
        self.assertEqual(receipt["sync"]["needsReview"], 0)
        page = self.period(self.day)
        self.assertEqual(page["total"], 1)
        event = page["groups"][0]["events"][0]
        self.assertEqual(event["factId"], receipt["sync"]["items"][0]["factId"])
        self.assertEqual({e["directionId"]: e["recordId"] for e in event["effects"]},
                         {self.dir_it: first, self.dir_perfume: second})
        for direction, project, other in ((self.dir_it, first, second), (self.dir_perfume, second, first)):
            scoped = self.period(self.day, direction=direction)
            self.assertEqual(scoped["groups"][0]["events"][0]["recordId"], project)
            self.assertNotIn(other, str(scoped))
        self.assertEqual(self.period(self.day, direction=self.dir_personal)["total"], 0)

    def test_scoped_paging_and_both_calendars_retain_the_two_effects(self) -> None:
        ids = set()
        for i, direction in enumerate((self.dir_it, self.dir_personal, self.dir_perfume)):
            projects, fact_id, source_id = self.project_fragment(direction, reverse=bool(i % 2))
            ids.add(fact_id)
            before = {p: read_updates(self.root, p) for p in projects}
            expected = {p: before[p]["events"][0]["entryId"] for p in projects}
            for day, basis, compact in ((self.day, "event", True), (self.reported, "reported", False)):
                page = self.period(day, direction=direction, date_field=basis, compact=compact, limit=1)
                self.assertEqual(page["total"], 1)
                self.assertFalse(page["truncated"])
                self.assertEqual(page["summary"]["projectEvents"], 1)
                self.assertEqual(page["coverage"]["datedEntries"], 2)
                self.assertEqual(page["coverage"]["datedMatches"], 1)
                row, = page["groups"][0]["events"]
                self.assertEqual(row["factId"], fact_id)
                self.assertEqual([e["recordId"] for e in row["effects"]], sorted(projects))
                self.assertEqual({e["recordId"]: e["text"] for e in row["effects"]}, dict(zip(projects, self.texts)))
                for effect in row["effects"]:
                    self.assertEqual(effect["entryId"], expected[effect["recordId"]])
                    self.assertEqual((effect["date"], effect["reportedOn"]), (self.day, self.reported))
                    self.assertEqual([ref["line"] for ref in effect["sources"]], [2, 1])
                    proof = effect["sources"][0]
                    self.assertEqual(proof["sourceId" if compact else "id"], source_id)
                    self.assertEqual("quote" in proof, not compact)
            self.assertEqual(self.period(self.day, date_field="reported", direction=direction)["total"], 0)
            self.assertEqual({p: read_updates(self.root, p) for p in projects}, before)
        returned = set()
        for offset in range(3):
            page = self.period(self.day, limit=1, offset=offset)
            self.assertEqual(page["summary"]["totalEvents"], 3)
            returned.add(page["groups"][0]["events"][0]["factId"])
            self.assertEqual(page.get("nextOffset"), offset + 1 if offset < 2 else None)
        self.assertEqual(returned, ids)

    def test_reversed_card_scan_is_identical_and_packaged_filter_excludes_other_project(self) -> None:
        projects, _, _ = self.project_fragment(self.dir_it)
        args = dict(start=self.day, end=self.day, direction=self.dir_it)
        normal = period_events(self.root, **args)
        iterator = storage.iter_records

        def reversed_records(*args: Any, **kwargs: Any) -> Any:
            return reversed(list(iterator(*args, **kwargs)))

        with patch.object(storage, "iter_records", reversed_records):
            self.assertEqual(period_events(self.root, **args), normal)
        query = dict(action="unpackaged_activity", compact=True, **args)
        for tool in ("okr_read", "plan_read"):
            activity = self._mcp(tool, query)
            self.assertEqual(activity["summary"]["unlinkedProjectEvents"], 1)
            self.assertEqual({e["recordId"] for e in activity["items"][0]["effects"]}, set(projects))
            self.assertNotIn("quote", str(activity["items"]))
        planning = Planning(self.root)
        plan = planning.create_plan("План")["id"]
        task = planning.create_task("Подготовить", project=projects[0])
        okr = KeyResults(self.root)
        goal = okr.create_objective("Цель", plan_id=plan, direction=self.dir_it)
        okr.create("Ориентир", objective_id=goal["id"], task_ids=[task["id"]])
        view = self._mcp("plan_read", {**query, "plan_id": plan})
        self.assertEqual(view["items"][0]["recordId"], projects[1])
        self.assertNotIn(projects[0], str(view["items"]))
        self.assertNotIn(self.texts[0], str(view["items"]))

    def test_equal_day_text_and_source_without_identity_are_two_independent_events(self) -> None:
        projects = self.projects(self.dir_it)
        names = [storage.read_record(storage.find_record(self.root, pid))["title"] for pid in projects]
        quote = f"{self.day}. В проектах «{names[0]}» и «{names[1]}» прошли отдельные проверки."
        note = storage.create(self.root, "note", "Основание", quote)
        for pid in projects:
            write_update(self.root, pid, field="event", text="Проверка завершена.", date=self.day,
                         sources=[self._source(note, quote)], revision=read_updates(self.root, pid)["revision"])
        page = self.period(self.day)
        self.assertEqual(page["total"], 2)
        self.assertFalse(any("factId" in row or "effects" in row for row in page["groups"][0]["events"]))
        planning = Planning(self.root)
        plan = planning.create_plan("Закрытая неделя")
        task = planning.create_task("Сверить", direction=self.dir_it)
        planning.add_task(plan["id"], task["id"])
        cycles = Cycles(self.root)
        cycles.close(plan["id"], cycles.preview(plan["id"])["revision"])
        weekly = build_weekly_evidence(self.root, plan["id"], start=self.day, end=self.day)
        self.assertCountEqual([row["recordId"] for row in weekly["facts"] if row["kind"] == "event"], projects)

    def test_stale_marker_or_manual_edit_cannot_group_events(self) -> None:
        projects, identity, _ = self.project_fragment(self.dir_it)
        pid = projects[0]
        _, links = state_store.get_domain(self.root, "project", pid, "linkedFacts")
        broken = {identity: {**links[identity], "digest": "0" * 64}}
        state_store.write_domain(self.root, "project", pid, "linkedFacts", broken)
        self.assertEqual(self.period(self.day)["total"], 2)
        state_store.write_domain(self.root, "project", pid, "linkedFacts", links)
        self.assertEqual(self.period(self.day)["total"], 1)
        path = self.root / read_updates(self.root, pid)["path"]
        path.write_text(path.read_text().replace(self.texts[0], "Ручной итог."))
        page = self.period(self.day)
        self.assertEqual(page["total"], 2)
        manual, = [e for e in page["groups"][0]["events"] if e["manual"]]
        self.assertNotIn("factId", manual)
        self.assertEqual(manual["text"], "Ручной итог.")

    def test_restricted_original_cannot_disclose_the_quote_or_linked_effects(self) -> None:
        _, identity, digest = self.project_fragment(self.dir_it)
        private = {"visibility": "personal", "sourceId": digest, "line": 2, "quote": "Выбран новый срок"}
        with patch.object(People, "fact_cards", return_value=[(None, {}, [private])]):
            for compact in (True, False):
                page = self.period(self.day, compact=compact)
                self.assertEqual(page["total"], 2)
                for text in (*self.texts, identity, private["quote"]):
                    self.assertNotIn(text, str(page))
                self.assertTrue(all(not row["sources"][0]["available"] for row in page["groups"][0]["events"]))
