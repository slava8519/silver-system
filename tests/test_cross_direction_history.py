"""Only current project context may carry an Inbox event to a KR in another direction."""

from __future__ import annotations

import json

from second_brain.core import state_store, storage
from second_brain.inbox.api import Routing
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.planning.api import Cycles, GanttGroups

if __package__:
    from .mcp_server_fixture import MCPServerFixture
    from .state_test_helpers import delete_state
else:
    from mcp_server_fixture import MCPServerFixture
    from state_test_helpers import delete_state


class ContextResultTests(MCPServerFixture):
    day = "2026-12-03"
    text = "Согласовали пробную партию."
    extra = "Решили сверить объём."

    def setUp(self):
        super().setUp()
        server = SecondBrainMCPServer(self.root)
        self.addCleanup(server.close)
        self.call = self._call_helper(server)
        self.groups = GanttGroups(self.root)
        self.okr = self.groups.okr
        self.planning = self.groups.planning
        self.it, self.home, self.scent = [
            storage.read_record(storage.create(self.root, "direction", title))["id"]
            for title in ("ИТ-проекты", "Личная жизнь", "Парфюмерия")
        ]
        self.project = storage.read_record(storage.create(self.root, "project", "Тираж", direction=self.it))["id"]
        self.plan = self.planning.create_plan("Квартал")["id"]
        self.goal = self.okr.create_objective("Проверить тираж", direction=self.scent, plan_id=self.plan)["id"]
        self.kr = self.okr.create("Оценка образца", objective_id=self.goal)["id"]
        self.other = self.okr.create("Оценка затрат", objective_id=self.goal)["id"]
        self.free = self.okr.create("Выпуск вне плана", direction=self.home, objective="Дом")["id"]
        self.link(self.kr)
        self.link(self.free)
        self.target = dict(kind="key_result", id=self.kr, summary="Тираж согласован • Дальше: проверить образец.")

    def link(self, kr, present=True):
        return self.okr.context_project(kr, self.project, present=present, revision=self.okr.show(kr)["revision"])

    def incoming(self, targets=(), *, project=True):
        text = f"{self.day}. {self.text}"
        item = self.call("inbox_manage", dict(action="capture_text", title="Совещание", text=text + "\n" + self.extra))
        origin = self.project if project else self.it
        row = self.call("project_updates", dict(action="read", id=origin))
        event = dict(kind="project_event" if project else "direction_event", line=1, quote=text,
                     text=self.text, date=self.day, direction=self.it, targets=list(targets),
                     expected_revision=row["revision"], rule_revision=None)
        if project:
            event["project"] = self.project
        return dict(action="apply", path=item["path"], revision=item["revision"],
                    actions=[event, dict(kind="context", line=2, quote=self.extra)])

    def original(self, targets=(), *, project=True):
        payload = self.incoming(targets, project=project)
        result = self.call("inbox_manage", payload)
        self.assertEqual(result["triage"], [])
        self.assertEqual(result, self.call("inbox_manage", payload))
        return result

    def fact(self, result, *targets):
        return dict(kind="fact", event_id=result["applied"][0]["eventId"], source_id=result["source"]["id"],
                    targets=list(targets or [self.target]), reason="Сверен контекст проекта.")

    def preview(self, *actions):
        return self.call("inbox_read", dict(action="history_preview", actions=list(actions)))

    def view(self, kr):
        return self.call("plan_read", dict(action="task_show", kind="key_result", id=kr,
                                           **({} if kr == self.free else {"plan_id": self.plan})))

    def corroborate(self, receipt, *, project=True, personal=False):
        item = self.call("inbox_manage", dict(action="capture_text", title="Сверка", text="Тираж подтверждён."))
        origin = self.project if project else self.it
        rev = self.call("project_updates", dict(action="read", id=origin))["revision"]
        targets = [self.target]
        if not project:
            targets.append(dict(kind="project", id=self.project))
        line = dict(kind="context", line=1, quote="Тираж подтверждён.", targets=targets,
                    direction=self.it, rule_revision=None, expected_revision=rev,
                    same_as=dict(source_id=receipt["source"]["id"], event_id=receipt["applied"][0]["eventId"]))
        if personal:
            line["visibility"] = "personal"
        args = dict(action="apply", path=item["path"], revision=item["revision"], actions=[line])
        return self.call("inbox_manage", args, expect_error=personal)

    def test_explicit_context_only_on_mcp_intake_and_corroboration(self):
        old = self.okr.board(self.plan)
        receipt = self.original([self.target, dict(kind="key_result", id=self.free)])
        self.assertLess(len(json.dumps(receipt["sync"], ensure_ascii=False).encode()), 4000)
        items = {t["id"]: t for t in receipt["sync"]["items"][0]["items"]}
        self.assertEqual(set(items), {self.project, self.kr, self.free})
        for kr, direction in ((self.kr, self.scent), (self.free, self.home)):
            self.assertEqual(items[kr]["contextProjectId"], self.project)
            self.assertEqual(items[kr]["targetDirectionId"], direction)
            self.assertEqual(items[kr]["history"], "added")
            event, = self.view(kr)["latest"]
            self.assertEqual((event["text"], event["date"]), (self.text, self.day))
            self.assertEqual(event["sources"][0]["id"], receipt["source"]["id"])
        self.assertEqual(self.view(self.kr)["brief"]["text"], self.target["summary"])
        entry = self.view(self.kr)["latest"][0]
        updated = self.corroborate(receipt)
        self.assertEqual(updated["sync"]["needsReview"], 0, updated)
        event, = self.view(self.kr)["latest"]
        self.assertEqual(entry["id"], event["id"])
        self.assertEqual([s["id"] for s in event["sources"]], [receipt["source"]["id"], updated["source"]["id"]])
        self.assertEqual(len(self.view(self.free)["latest"][0]["sources"]), 1)
        self.assertEqual(self.view(self.other)["latestTotal"], 0)
        self.assertEqual(self.groups.detail(self.plan, "objective", self.goal)["latestTotal"], 0)
        self.assertEqual(self.groups.detail(self.plan, "plan", self.plan)["latestTotal"], 0)
        self.assertEqual(self.okr.board(self.plan)["items"], old["items"])

    def test_recovery_mcp_replay_and_undo_preserve_manual_summary(self):
        detail = self.view(self.kr)
        self.groups.edit(self.plan, "key_result", self.kr, dict(field="brief", text="Решение владельца.",
                                                                actor="manual", revision=detail["revision"]))
        old = self.view(self.kr)
        receipt = self.original()
        fact = self.fact(receipt)
        preview = self.preview(fact)
        self.assertTrue(preview["applicable"], preview)
        self.assertEqual(self.view(self.kr), old)
        call = dict(action="history_apply", actions=[fact], revision=preview["revision"], request_id="context-1")
        saved = self.call("inbox_manage", call)
        self.assertEqual(self.call("inbox_manage", call), saved)
        item = next(t for t in saved["items"][0]["items"] if t["id"] == self.kr)
        self.assertEqual((item["history"], item["summary"]), ("added", "manual_preserved"))
        current = self.view(self.kr)
        self.assertEqual(current["brief"], old["brief"])
        self.assertEqual(current["latestTotal"], 1)
        self.assertFalse(self.preview(fact)["changed"])
        self.call("inbox_manage", dict(action="history_undo", request_id="context-1", revision=saved["revision"]))
        self.assertEqual(self.view(self.kr), old)

    def test_chunk_and_private_corroboration(self):
        source = self.incoming()
        window = self.call("inbox_read", dict(action="prepare_chunk", path=source["path"]))
        line = dict(kind="project_event", target=self.project, line=1, anchor="Согласовали пробную",
                    text=self.text, date=self.day, targets=[self.target])
        receipt = self.call("inbox_manage", dict(action="apply_chunk", chunk_id=window["chunkId"],
                                                  default_context=True, actions=[line]))
        self.assertEqual(receipt["sync"]["needsReview"], 0, receipt)
        current = self.view(self.kr)
        self.assertEqual(current["latestTotal"], 1)
        self.assertEqual(current["brief"]["text"], self.target["summary"])
        self.assertIn("общую строку", self.corroborate(receipt, personal=True))
        self.assertEqual(self.view(self.kr), current)

    def test_project_after_receipt_route_is_the_only_valid_context(self):
        old = storage.find_record(self.root, self.project)
        prior = old.read_bytes()
        receipt = self.original()
        moved = storage.read_record(storage.create(self.root, "project", "Второй тираж", direction=self.it))
        source = dict(path=receipt["source"]["path"], line=1, quote=f"{self.day}. {self.text}")
        entry = self.call("project_updates", dict(action="write", id=moved["id"], revision=moved["revision"],
                                                  field="event", date=self.day, text=self.text, sources=[source]))
        # Model a pre-existing reassignment in the fixture, as in test_receipt_routes.
        old.write_bytes(prior)
        delete_state(self.root, "project", self.project)
        fact = self.fact(receipt)
        route = dict(kind="route", card_id=moved["id"], entry_id=entry["events"][0]["entryId"],
                     source_id=fact["source_id"], event_id=fact["event_id"], reason="Уточнение проекта.")
        preview = self.preview(route)
        self.assertTrue(preview["applicable"], preview)
        self.call("inbox_manage", dict(action="history_apply", revision=preview["revision"],
                                       actions=[route], request_id="moved"))
        self.assertFalse(self.preview(fact)["applicable"])
        self.okr.context_project(self.kr, moved["id"], present=True, revision=self.okr.show(self.kr)["revision"])
        preview = self.preview(fact)
        self.assertTrue(preview["applicable"], preview)
        row = next(t for t in preview["items"][0]["items"] if t["id"] == self.kr)
        self.assertEqual(row["contextProjectId"], moved["id"])

    def test_only_direct_context_and_current_plan_are_valid(self):
        receipt = self.original()
        unrelated = self.planning.create_task("Проба", direction=self.scent)
        for target in [dict(kind="key_result", id=self.other), dict(self.target, plan_id="wrong"),
                       dict(kind="task", id=unrelated["id"]), dict(kind="direction", id=self.scent),
                       dict(kind="objective", id=self.goal), dict(kind="plan", id=self.plan),
                       dict(self.target, revision="stale"), dict(self.target, contextProjectId=self.project)]:
            with self.subTest(target=target):
                proposal = self.preview(self.fact(receipt, target))
                self.assertFalse(proposal["applicable"], proposal)
        self.assertEqual(self.view(self.kr)["latestTotal"], 0)
        self.assertEqual(self.view(self.other)["latestTotal"], 0)

    def test_context_does_not_authorize_an_unanchored_or_direction_fact(self):
        fake = dict(kind="project", id=self.project)
        receipt = self.original([self.target, fake], project=False)
        self.assertEqual(receipt["sync"]["needsReview"], 1)
        replay = self.corroborate(receipt, project=False)
        self.assertEqual(replay["sync"]["needsReview"], 1, replay)
        context = dict(kind="context", line=2, quote=self.extra, source_id=receipt["source"]["id"],
                       direction=self.it, targets=[fake, self.target], reason="Из общего контекста.")
        self.assertFalse(self.preview(context)["applicable"])
        self.assertFalse(self.preview(self.fact(receipt, self.target))["applicable"])
        self.assertEqual(self.view(self.kr)["latestTotal"], 0)

    def test_both_routing_rules_protect_history_and_summaries(self):
        receipt = self.original()
        action = self.fact(receipt)
        routing = Routing(self.root)
        for area, field in ((self.scent, "direction_fields"), (self.it, "project_fields")):
            with self.subTest(area=area):
                rule = routing.set_rule(area, "Не записывать.", **{field: []})
                self.assertFalse(self.preview(action)["applicable"])
                rule = routing.set_rule(area, "Только история.", expected_revision=rule["revision"], **{field: ["event"]})
                preview = self.preview(action)
                self.assertTrue(preview["applicable"], preview)
                row = next(t for t in preview["items"][0]["items"] if t["id"] == self.kr)
                self.assertEqual((row["history"], row["summary"]), ("added", "not_permitted"))
                routing.set_rule(area, "Обе записи.", expected_revision=rule["revision"], **{field: ["event", "summary"]})
        self.assertEqual(self.view(self.kr)["latestTotal"], 0)

    def test_removal_or_closed_plan_does_not_create_new_history(self):
        fact = self.fact(self.original())
        before = self.preview(fact)
        self.link(self.kr, present=False)
        self.assertFalse(self.preview(fact)["applicable"])
        self.call("inbox_manage", dict(action="history_apply", revision=before["revision"],
                                       actions=[fact], request_id="revoked"), expect_error=True)
        self.link(self.kr)
        cycles = Cycles(self.root)
        cycles.close(self.plan, cycles.preview(self.plan)["revision"])
        frozen = self.okr.board(self.plan)
        preview = self.preview(fact)
        self.assertFalse(preview["changed"])
        self.assertEqual(next(t for t in preview["items"][0]["items"] if t["id"] == self.kr)["history"], "closed")
        self.assertEqual(self.okr.board(self.plan), frozen)

    def test_missing_context_section_cannot_rely_on_stale_sidecar(self):
        fact = self.fact(self.original())
        kr = self.okr.show(self.kr)
        path = self.root / kr["path"]
        text = path.read_text(encoding="utf-8")
        self.assertIn("## Контекстные проекты", text)
        path.write_text(text.replace("## Контекстные проекты", "## Прежние связи"), encoding="utf-8")
        self.assertFalse(self.preview(fact)["applicable"])

    def test_registered_project_in_earlier_gantt_context_requires_real_link(self):
        fact = self.fact(self.original())
        path = self.root / self.okr.show(self.kr)["path"]
        old = path.read_text(encoding="utf-8").replace("## Контекстные проекты", "## Контекст Ганта")
        path.write_text(old, encoding="utf-8")
        self.assertTrue(self.preview(fact)["applicable"])
        path.write_text(old.replace("Projects/", "Projects/missing/"), encoding="utf-8")
        self.assertFalse(self.preview(fact)["applicable"])
        path.write_text(old + "\n## Контекстные проекты\n\n", encoding="utf-8")
        self.assertFalse(self.preview(fact)["applicable"])
        path.write_text(old, encoding="utf-8")
        state_store.write_domain(self.root, "key_result", self.kr, "contextProjects", [])
        self.assertFalse(self.preview(fact)["applicable"])
